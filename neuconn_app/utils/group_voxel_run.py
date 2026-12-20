"""File I/O, validation and run layout for the custom voxelwise group model.

This module is the **I/O half** of Stage 2.  It

* loads exactly the maps named in the compiled analysis table (never a glob,
  never a directory scan) and validates grid / shape / affine / finiteness;
* builds the pure numerical inputs for
  :mod:`neuconn_app.utils.group_voxel_model_engine`;
* writes the run directory (``model_spec.json``, ``compiled_model.json``,
  ``analysis_rows.tsv``, ``design.tsv``, ``contrasts.tsv``, ``validation.json``
  and per-contrast NIfTI outputs).

It performs **no** fitting of its own and never calls ``randomise``.

Run layout
----------
::

    <run_dir>/
        model_spec.json          the ModelSpec payload
        compiled_model.json      the full CompiledModel payload
        analysis_rows.tsv        the exact analysis table
        design.tsv               the named fixed-effect design
        contrasts.tsv            the named contrasts and their weight vectors
        validation.json          errors / warnings / diagnostics / hashes
        status.json              run status (atomic)
        model_outputs/<contrast>/
            effect.nii.gz        contrast effect (beta)
            se.nii.gz            standard error of the contrast
            statistic.nii.gz     t (OLS / ANCOVA / pooled) or the retained
                                 raw asymptotic Wald ratio (MixedLM)
            zstat.nii.gz         the Z map consumed by pTFCE / FDR; for
                                 MixedLM this is the wald_ratio_df_corrected
                                 Z, never the retained asymptotic one
            valid_mask.nii.gz    1 where the voxel was fitted successfully
            failure_mask.nii.gz  1 where the voxel was excluded
            df.nii.gz            per-voxel residual df (OLS / ANCOVA only)
            converged_mask.nii.gz  1 where the MixedLM converged (MixedLM only)
            z_asymptotic.nii.gz  retained wald_ratio_asymptotic (MixedLM only)
            contrast_df.nii.gz   the per-contrast df used for the corrected Z
            optimizer_method.nii.gz  per-voxel optimizer code (MixedLM only)
            contrast_metadata.json
        ptfce_outputs/<contrast>-<direction>/   written by the pTFCE adapter

``randomise_outputs`` and ``lmm_outputs`` directory names are reserved: a
custom model run must never be written into the legacy permutation / LMM
output trees.

Run reuse and containment
-------------------------
``write_run_outputs`` refuses an existing, non-empty run directory by default.
Replacing a run requires an explicit ``overwrite=True`` **and** an explicitly
supplied ``allowed_root``; the run directory must resolve inside that root.
With ``overwrite=True`` only this module's own artifacts (and only files whose
names are known) are removed, so a re-run with fewer contrasts can never leave
a stale ``model_outputs/<contrast>`` directory behind and an unrelated file in
the run directory makes the replacement fail loudly instead of deleting it.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import numpy as np

from .group_model_spec import CompiledModel, validate_safe_name
from .group_voxel_model_engine import (
    BaselineColumn,
    ContrastSpec,
    MixedLMPolicy,
    VoxelEngineError,
    VoxelFitResult,
    run_estimator,
)
from .group_voxel_research_gate import CALIBRATION_STATUS, calibration_stamp

__all__ = [
    "RUN_LAYOUT_VERSION",
    "RESERVED_RUN_DIR_NAMES",
    "KNOWN_RUN_FILES",
    "KNOWN_CONTRAST_FILES",
    "MODEL_OUTPUTS_DIR",
    "PTFCE_OUTPUTS_DIR",
    "VoxelRunError",
    "VoxelInputs",
    "require_contained",
    "atomic_write_text",
    "atomic_write_json",
    "atomic_save_nifti",
    "volume_from_masked",
    "build_contrast_specs",
    "build_baseline_columns",
    "load_voxel_inputs",
    "run_voxel_model",
    "write_run_outputs",
]

#: Version of the on-disk run layout.
RUN_LAYOUT_VERSION = "group-voxel-run/1"

#: Directory names a custom model run must never write into.
RESERVED_RUN_DIR_NAMES = ("randomise_outputs", "lmm_outputs", "randomise_logs")

#: Top-level files this module owns inside a run directory.
KNOWN_RUN_FILES = (
    "model_spec.json",
    "compiled_model.json",
    "analysis_rows.tsv",
    "design.tsv",
    "contrasts.tsv",
    "validation.json",
    "status.json",
    # written by the Stage 3 pipeline after the inference step
    "execution_summary.json",
)

#: Files this module owns inside ``model_outputs/<contrast>/``.
KNOWN_CONTRAST_FILES = (
    "effect.nii.gz",
    "se.nii.gz",
    "statistic.nii.gz",
    "zstat.nii.gz",
    "valid_mask.nii.gz",
    "failure_mask.nii.gz",
    "df.nii.gz",
    "converged_mask.nii.gz",
    "contrast_metadata.json",
    # Stage 4: retained asymptotic normal Z, per-contrast df map and the
    # per-voxel optimizer method code (MixedLM only).
    "z_asymptotic.nii.gz",
    "contrast_df.nii.gz",
    "optimizer_method.nii.gz",
    # written by the Stage 3 inference step (FDR / pTFCE effective mask)
    "p.nii.gz",
    "q.nii.gz",
    "fdr_significant_mask.nii.gz",
    "ptfce_effective_mask.nii.gz",
    "inference_metadata.json",
)

#: Name of the per-contrast model output directory.
MODEL_OUTPUTS_DIR = "model_outputs"

#: Name of the pTFCE output directory (written by the pTFCE adapter).
PTFCE_OUTPUTS_DIR = "ptfce_outputs"

#: Files the pTFCE adapter owns inside ``ptfce_outputs/<contrast>-<direction>/``.
KNOWN_PTFCE_FILES = (
    "zstat_input.nii.gz",
    "smoothest.txt",
    "smoothest.json",
    "rscript.log",
    "summary.tsv",
    "enhanced_z.nii.gz",
    "enhanced_p.nii.gz",
    "enhanced_z_fwer_p.nii.gz",
    "significant_mask.nii.gz",
    "metadata.json",
    "status.json",
)


class VoxelRunError(ValueError):
    """Raised for an input / layout problem that makes a run impossible."""


@dataclass(frozen=True)
class VoxelInputs:
    """In-memory, validated voxelwise inputs aligned to the analysis rows."""

    response: np.ndarray
    baseline: np.ndarray | None
    mask: np.ndarray
    affine: np.ndarray
    shape: tuple[int, int, int]
    row_map_ids: tuple[str, ...]
    baseline_map_ids: tuple[str, ...] | None
    input_hashes: dict[str, str]
    nonfinite_policy: str

    @property
    def n_voxels(self) -> int:
        return int(self.response.shape[1])

    @property
    def n_rows(self) -> int:
        return int(self.response.shape[0])


# ---------------------------------------------------------------------------
# Compiled model -> engine structures
# ---------------------------------------------------------------------------


def build_contrast_specs(compiled: CompiledModel) -> tuple[ContrastSpec, ...]:
    """Convert every compiled contrast (in declaration order).

    Every contrast name is re-validated as a safe single path component here,
    so a name that somehow bypassed the Stage 1 check still cannot become a
    directory name outside the run directory.
    """
    if not compiled.contrasts:
        raise VoxelRunError("the compiled model declares no contrast")
    for contrast in compiled.contrasts:
        try:
            validate_safe_name(contrast.name, "contrast.name")
        except ValueError as exc:
            raise VoxelRunError(str(exc)) from exc
    return tuple(
        ContrastSpec(
            name=contrast.name,
            vector=np.asarray(contrast.vector, dtype=float),
            kind=contrast.kind,
            interpretation=contrast.interpretation,
            cells=tuple(
                (tuple(cell.levels), float(cell.weight)) for cell in contrast.cells
            ),
            covariate_weights=tuple(
                (name, float(weight)) for name, weight in contrast.covariate_weights
            ),
        )
        for contrast in compiled.contrasts
    )


def build_baseline_columns(compiled: CompiledModel) -> tuple[BaselineColumn, ...]:
    """Describe the design columns a voxelwise ANCOVA must rebuild per voxel."""
    variable = compiled.baseline_variable
    if variable is None:
        return ()
    table = compiled.analysis_table
    columns: list[BaselineColumn] = []
    for entry in compiled.baseline_column_specs():
        index = int(entry["index"])
        if entry["kind"] == "continuous":
            factor = np.ones(len(table), dtype=float)
        elif entry["kind"] == "interaction":
            factor = np.ones(len(table), dtype=float)
            for kind, name, level in entry["components"]:
                if name == variable:
                    continue
                if kind != "treatment":  # pragma: no cover - schema forbids it
                    raise VoxelRunError(
                        f"baseline interaction column {entry['name']!r} has an "
                        f"unsupported non-baseline component {kind!r}"
                    )
                values = np.asarray(
                    [str(value) == level for value in table[name]], dtype=float
                )
                factor = factor * values
        else:  # pragma: no cover - guarded by the compiler
            raise VoxelRunError(
                f"baseline variable appears in an unsupported column kind "
                f"{entry['kind']!r}"
            )
        columns.append(BaselineColumn(index=index, name=entry["name"], static_factor=factor))
    if not columns:
        raise VoxelRunError(
            "the compiled model declares a baseline covariate but no design column "
            "depends on it"
        )
    return tuple(columns)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_nifti(path: Path) -> tuple[np.ndarray, np.ndarray]:
    try:
        import nibabel as nib
    except ImportError as exc:  # pragma: no cover - nibabel is a hard dependency
        raise VoxelRunError("nibabel is required to load NIfTI maps") from exc
    if not path.exists():
        raise VoxelRunError(f"map not found: {path}")
    image = nib.load(str(path))
    data = np.asanyarray(image.dataobj, dtype=np.float64)
    if data.ndim != 3:
        raise VoxelRunError(f"{path} is {data.ndim}-D; a 3-D map is required")
    return data, np.asarray(image.affine, dtype=float)


def load_voxel_inputs(
    compiled: CompiledModel,
    map_paths: Mapping[str, str | os.PathLike[str]],
    mask_path: str | os.PathLike[str],
    *,
    nonfinite_policy: str = "error",
) -> VoxelInputs:
    """Load exactly the maps named by the compiled analysis table.

    ``nonfinite_policy``
        ``"error"`` (default) refuses a run whose in-mask values are not all
        finite; ``"mask"`` lets the engine mask those voxels instead.  Nothing
        is ever imputed or zero-substituted.
    """
    if nonfinite_policy not in ("error", "mask"):
        raise VoxelRunError(
            f"nonfinite_policy must be 'error' or 'mask'; got {nonfinite_policy!r}"
        )
    if compiled.errors:
        raise VoxelRunError(
            "the compiled model has errors; fix them before loading any map"
        )

    table = compiled.analysis_table
    if len(table) == 0:
        raise VoxelRunError("the compiled analysis table is empty")
    ident = compiled.spec.identifiers

    # -- no duplicate subjects / volumes ---------------------------------
    subject_column = ident.subject
    if compiled.response_unit == "session":
        duplicated = table.duplicated(subset=[subject_column, ident.session])
    else:
        duplicated = table.duplicated(subset=[subject_column])
    if bool(duplicated.any()):
        raise VoxelRunError(
            "duplicate subject/session row(s) in the compiled analysis table"
        )

    mask_file = Path(mask_path)
    mask_data, mask_affine = _load_nifti(mask_file)
    if not np.all(np.isfinite(mask_data)):
        raise VoxelRunError(f"mask {mask_file} contains non-finite values")
    mask = mask_data > 0.5
    if not mask.any():
        raise VoxelRunError(f"mask {mask_file} is empty; a non-empty mask is mandatory")
    shape = tuple(int(size) for size in mask.shape)  # type: ignore[assignment]

    required: list[tuple[int, str, str]] = []  # (row position, role, map_id)
    for position, row in enumerate(table.to_dict(orient="records")):
        if compiled.response_unit == "session":
            required.append((position, "response", str(row[ident.map_id])))
        else:
            required.append((position, "pre", str(row["map_id_pre"])))
            required.append((position, "post", str(row["map_id_post"])))
        if compiled.spec.baseline is not None:
            required.append((position, "baseline", str(row["baseline_map_id"])))

    # A map may be referenced twice by the SAME row (the ANCOVA baseline is by
    # construction the pre-session map of that subject), but never by two
    # different rows: a map id must identify exactly one volume.
    rows_using: dict[str, set[int]] = {}
    for position, _role, map_id in required:
        rows_using.setdefault(map_id, set()).add(position)
    shared = {
        map_id: sorted(positions)
        for map_id, positions in rows_using.items()
        if len(positions) > 1
    }
    if shared:
        raise VoxelRunError(
            f"map id(s) {sorted(shared)[:10]} are used by more than one analysis "
            "row; a map must identify exactly one volume"
        )
    missing = sorted(set(rows_using) - set(map_paths))
    if missing:
        raise VoxelRunError(f"map id(s) not supplied: {missing[:10]}")

    volumes: dict[str, np.ndarray] = {}
    input_hashes: dict[str, str] = {"mask": _sha256_file(mask_file)}
    for map_id in sorted(rows_using):
        path = Path(map_paths[map_id])
        data, affine = _load_nifti(path)
        if data.shape != mask.shape:
            raise VoxelRunError(
                f"map {map_id!r} has shape {data.shape} but the mask has {mask.shape}"
            )
        if not np.allclose(affine, mask_affine, rtol=0.0, atol=1e-6):
            raise VoxelRunError(
                f"map {map_id!r} affine does not match the mask grid"
            )
        volumes[map_id] = data
        input_hashes[map_id] = _sha256_file(path)

    def masked(values: np.ndarray) -> np.ndarray:
        # C-order boolean indexing.  ``_volume_from_masked`` restores with the
        # same convention, so the extract / restore round trip is exact.
        return np.asarray(values, dtype=np.float64)[mask]

    n_rows = len(table)
    response = np.empty((n_rows, int(mask.sum())), dtype=np.float64)
    baseline = (
        np.empty((n_rows, int(mask.sum())), dtype=np.float64)
        if compiled.spec.baseline is not None
        else None
    )
    row_map_ids: list[str] = []
    baseline_map_ids: list[str] = []

    for position, row in enumerate(table.to_dict(orient="records")):
        if compiled.response_unit == "session":
            map_id = str(row[ident.map_id])
            row_map_ids.append(map_id)
            response[position] = masked(volumes[map_id])
        else:
            pre_id = str(row["map_id_pre"])
            post_id = str(row["map_id_post"])
            row_map_ids.append(f"{pre_id}|{post_id}")
            pre = masked(volumes[pre_id])
            post = masked(volumes[post_id])
            if compiled.response_unit == "delta":
                response[position] = post - pre
            elif compiled.response_unit == "subject_mean":
                # deliberate, documented implementation of the subject_mean unit
                response[position] = (post + pre) / 2.0
            else:  # pragma: no cover - guarded by the compiler
                raise VoxelRunError(
                    f"unsupported response unit {compiled.response_unit!r}"
                )
        if baseline is not None:
            baseline_id = str(row["baseline_map_id"])
            baseline_map_ids.append(baseline_id)
            baseline[position] = masked(volumes[baseline_id])

    finite = np.all(np.isfinite(response), axis=0)
    if baseline is not None:
        finite &= np.all(np.isfinite(baseline), axis=0)
    if not finite.all() and nonfinite_policy == "error":
        bad = int(np.count_nonzero(~finite))
        raise VoxelRunError(
            f"{bad} in-mask voxel(s) are non-finite in the response / baseline maps; "
            "refusing to run (use nonfinite_policy='mask' to let the engine mask them)"
        )

    return VoxelInputs(
        response=response,
        baseline=baseline,
        mask=mask,
        affine=mask_affine,
        shape=shape,  # type: ignore[arg-type]
        row_map_ids=tuple(row_map_ids),
        baseline_map_ids=tuple(baseline_map_ids) or None,
        input_hashes=input_hashes,
        nonfinite_policy=nonfinite_policy,
    )


# ---------------------------------------------------------------------------
# Fitting
# ---------------------------------------------------------------------------


def run_voxel_model(
    compiled: CompiledModel,
    inputs: VoxelInputs,
    *,
    policy: MixedLMPolicy | None = None,
) -> VoxelFitResult:
    """Run the compiled estimator on validated inputs."""
    contrasts = build_contrast_specs(compiled)
    estimator = compiled.estimator
    table = compiled.analysis_table
    group_variable = compiled.spec.grouping.variable

    try:
        if estimator == "pooled_delta_t":
            return run_estimator(
                estimator,
                contrasts=contrasts,
                response=inputs.response,
                group_values=[str(value) for value in table[group_variable]],
                grouping_levels=tuple(compiled.spec.grouping.levels),
                group_variable=group_variable,
            )
        if estimator == "ancova":
            if inputs.baseline is None:
                raise VoxelRunError("the compiled ANCOVA has no baseline values loaded")
            return run_estimator(
                estimator,
                contrasts=contrasts,
                response=inputs.response,
                design=np.asarray(compiled.design_matrix, dtype=float),
                baseline_values=inputs.baseline,
                baseline_columns=build_baseline_columns(compiled),
                baseline_standardization=compiled.spec.baseline.standardization
                if compiled.spec.baseline is not None
                else "center",
            )
        if estimator == "mixedlm":
            return run_estimator(
                estimator,
                contrasts=contrasts,
                response=inputs.response,
                design=np.asarray(compiled.design_matrix, dtype=float),
                column_names=compiled.design_columns,
                groups=[str(value) for value in table[compiled.spec.identifiers.subject]],
                policy=policy,
                # the EXPERIMENTAL group labels, so the metadata reports real
                # per-group subject counts instead of {subject: 1}
                group_values=[str(value) for value in table[group_variable]],
                grouping_levels=tuple(compiled.spec.grouping.levels),
                group_variable=group_variable,
                # Stage 4: the between-within df rule needs the compiled column
                # structure (interaction classification) and the per-row session
                # labels (complete-subject rule).
                design_column_specs=tuple(compiled.design_column_specs),
                session_values=[str(value) for value in table[compiled.spec.identifiers.session]],
                declared_sessions=tuple(compiled.spec.identifiers.session_pair),
            )
        if estimator == "ols":
            return run_estimator(
                estimator,
                contrasts=contrasts,
                response=inputs.response,
                design=np.asarray(compiled.design_matrix, dtype=float),
            )
    except VoxelEngineError as exc:
        raise VoxelRunError(str(exc)) from exc
    raise VoxelRunError(f"unsupported estimator {estimator!r}")


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _atomic_write_tsv(path: Path, frame: Any) -> None:
    """Write a DataFrame as TSV atomically (temp file + ``os.replace``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    frame.to_csv(tmp, sep="\t", index=False)
    os.replace(tmp, path)


def _atomic_write_json(path: Path, payload: Any) -> None:
    _atomic_write_text(path, json.dumps(payload, indent=1, sort_keys=True, default=str))


def _temp_nifti_path(path: Path) -> Path:
    """A sibling temp path that still ends in ``.nii.gz`` for nibabel."""
    name = path.name
    if name.endswith(".nii.gz"):
        return path.with_name(f".{name[: -len('.nii.gz')]}.part.nii.gz")
    return path.with_name(f".{path.stem}.part{path.suffix}")


def _atomic_save_nifti(path: Path, data: np.ndarray, affine: np.ndarray) -> None:
    import nibabel as nib

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _temp_nifti_path(path)
    nib.save(nib.Nifti1Image(data, affine), str(tmp))
    os.replace(tmp, path)


def _volume_from_masked(values: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Restore masked values onto the full grid (C-order, matches ``data[mask]``)."""
    volume = np.zeros(mask.shape, dtype=np.float32)
    volume[mask] = np.asarray(values, dtype=np.float32)
    return volume


# Public aliases used by the Stage 3 pipeline / FDR writer.  They keep the
# exact extract / restore round-trip convention of this module.
atomic_write_text = _atomic_write_text
atomic_write_json = _atomic_write_json
atomic_save_nifti = _atomic_save_nifti
volume_from_masked = _volume_from_masked


def _reject_reserved_path(run_path: Path) -> None:
    """Refuse a run directory whose ANY path component is a legacy output dir.

    Checking only the basename would still allow a nested legacy path such as
    ``.../randomise_outputs/custom_run``.
    """
    offending = [
        part for part in run_path.parts if part in RESERVED_RUN_DIR_NAMES
    ]
    if offending:
        raise VoxelRunError(
            f"path component(s) {sorted(set(offending))} are reserved legacy output "
            f"directories; a custom model run must not be written into "
            f"{RESERVED_RUN_DIR_NAMES} at any depth (got {run_path})"
        )


def require_contained(target: str | os.PathLike[str], allowed_root: str | os.PathLike[str], *, label: str) -> Path:
    """Resolve ``target`` and refuse anything outside ``allowed_root``.

    The allowed root must be supplied explicitly by the caller: there is no
    default derivatives root and no implicit project root.  Containment is
    checked on the **resolved** paths, so ``..`` segments and symlinks cannot
    escape the root.
    """
    if allowed_root is None or str(allowed_root).strip() == "":
        raise VoxelRunError(
            f"{label}: an explicit allowed derivatives root is required"
        )
    root = Path(str(allowed_root)).expanduser()
    target_path = Path(str(target)).expanduser()
    if target_path.is_symlink():
        raise VoxelRunError(
            f"{label}: {target_path} is a symlink; refusing to write through it"
        )
    try:
        root_resolved = root.resolve()
    except OSError as exc:  # pragma: no cover - defensive
        raise VoxelRunError(f"{label}: cannot resolve allowed root {root}: {exc}") from exc
    try:
        target_resolved = target_path.resolve()
    except OSError as exc:  # pragma: no cover - defensive
        raise VoxelRunError(f"{label}: cannot resolve {target_path}: {exc}") from exc
    if target_resolved == root_resolved:
        raise VoxelRunError(
            f"{label}: {target_resolved} is the allowed root itself; a dedicated "
            "sub-directory is required"
        )
    if root_resolved not in target_resolved.parents:
        raise VoxelRunError(
            f"{label}: {target_resolved} is outside the allowed derivatives root "
            f"{root_resolved}"
        )
    return target_resolved


def _remove_known_files(directory: Path, known: tuple[str, ...], *, label: str) -> None:
    """Delete only the named artifacts; refuse anything else in ``directory``."""
    for entry in sorted(directory.iterdir()):
        if entry.is_symlink():
            raise VoxelRunError(
                f"{label}: {entry} is a symlink; refusing to replace the run"
            )
        if entry.is_dir():
            raise VoxelRunError(
                f"{label}: unexpected sub-directory {entry.name!r}; refusing to "
                "delete content this module does not own"
            )
        if entry.name not in known:
            raise VoxelRunError(
                f"{label}: unexpected file {entry.name!r}; refusing to delete "
                "unrelated content"
            )
        entry.unlink()


def _clean_artifact_tree(parent: Path, known: tuple[str, ...], *, label: str) -> None:
    """Remove every known artifact directory below ``parent``."""
    for entry in sorted(parent.iterdir()):
        if entry.is_symlink():
            raise VoxelRunError(
                f"{label}: {entry} is a symlink; refusing to replace the run"
            )
        if not entry.is_dir():
            raise VoxelRunError(
                f"{label}: unexpected file {entry.name!r} in {parent.name!r}; "
                "refusing to delete unrelated content"
            )
        try:
            validate_safe_name(entry.name, f"{label}.{entry.name}")
        except ValueError as exc:
            raise VoxelRunError(str(exc)) from exc
        _remove_known_files(entry, known, label=f"{label}/{entry.name}")
        try:
            entry.rmdir()
        except OSError as exc:  # pragma: no cover - defensive
            raise VoxelRunError(
                f"{label}: could not remove {entry}: {exc}"
            ) from exc


def _replace_existing_run(run_path: Path) -> None:
    """Remove this module's own artifacts from an existing run directory.

    Anything that is not a known artifact of this module (or of the pTFCE
    adapter) makes the replacement fail loudly; unrelated content is never
    deleted.
    """
    for entry in sorted(run_path.iterdir()):
        if entry.is_symlink():
            raise VoxelRunError(
                f"run directory contains a symlink {entry}; refusing to replace it"
            )
        if entry.is_dir():
            if entry.name == MODEL_OUTPUTS_DIR:
                _clean_artifact_tree(
                    entry, KNOWN_CONTRAST_FILES, label=MODEL_OUTPUTS_DIR
                )
                entry.rmdir()
            elif entry.name == PTFCE_OUTPUTS_DIR:
                _clean_artifact_tree(
                    entry, KNOWN_PTFCE_FILES, label=PTFCE_OUTPUTS_DIR
                )
                entry.rmdir()
            else:
                raise VoxelRunError(
                    f"run directory contains an unexpected sub-directory "
                    f"{entry.name!r}; refusing to delete unrelated content"
                )
            continue
        if entry.name not in KNOWN_RUN_FILES:
            raise VoxelRunError(
                f"run directory contains an unexpected file {entry.name!r}; "
                "refusing to delete unrelated content"
            )
        entry.unlink()


def write_run_outputs(
    run_dir: str | os.PathLike[str],
    compiled: CompiledModel,
    inputs: VoxelInputs,
    result: VoxelFitResult,
    *,
    allowed_root: str | os.PathLike[str],
    overwrite: bool = False,
    extra_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Write the full run directory.  Returns the ``validation.json`` payload.

    ``allowed_root`` is **required**: the resolved run directory must be
    contained in it.  An existing non-empty run directory is refused unless
    ``overwrite=True``; with ``overwrite=True`` only this module's own known
    artifacts are removed, so a re-run with fewer contrasts leaves no stale
    ``model_outputs/<contrast>`` directory and an unrelated file aborts the
    replacement instead of being deleted.
    """
    if not isinstance(overwrite, bool):
        raise VoxelRunError("overwrite must be a boolean")
    run_path = require_contained(run_dir, allowed_root, label="run directory")
    _reject_reserved_path(run_path)

    # Validate every contrast name as a safe single path component BEFORE any
    # directory is created or any file is written, so a traversal attempt
    # cannot escape the run directory.
    for contrast in result.contrasts:
        try:
            validate_safe_name(contrast.name, "contrast.name")
        except ValueError as exc:
            raise VoxelRunError(str(exc)) from exc
    for contrast in compiled.contrasts:
        try:
            validate_safe_name(contrast.name, "contrast.name")
        except ValueError as exc:
            raise VoxelRunError(str(exc)) from exc

    if run_path.exists():
        if not run_path.is_dir():
            raise VoxelRunError(f"run path {run_path} exists and is not a directory")
        existing = sorted(run_path.iterdir())
        if existing:
            if not overwrite:
                raise VoxelRunError(
                    f"run directory {run_path} already exists and is not empty; "
                    "pass overwrite=True to replace it (only this module's own "
                    "known artifacts are ever removed)"
                )
            _replace_existing_run(run_path)

    run_path.mkdir(parents=True, exist_ok=True)

    _atomic_write_json(run_path / "model_spec.json", compiled.spec.to_dict())
    _atomic_write_json(run_path / "compiled_model.json", compiled.to_dict())
    _atomic_write_tsv(run_path / "analysis_rows.tsv", compiled.analysis_table)
    _atomic_write_tsv(run_path / "design.tsv", compiled.design_table)

    contrast_rows = []
    for contrast in compiled.contrasts:
        row: dict[str, Any] = {
            "name": contrast.name,
            "kind": contrast.kind,
            "estimable": contrast.estimable,
            "interpretation": contrast.interpretation,
        }
        for column, weight in zip(contrast.column_names, contrast.weights):
            row[f"weight::{column}"] = weight
        contrast_rows.append(row)
    import pandas as pd

    _atomic_write_tsv(run_path / "contrasts.tsv", pd.DataFrame(contrast_rows))

    written: list[str] = []
    for contrast_result in result.contrasts:
        out_dir = run_path / "model_outputs" / contrast_result.name
        out_dir.mkdir(parents=True, exist_ok=True)
        _atomic_save_nifti(
            out_dir / "effect.nii.gz",
            _volume_from_masked(contrast_result.effect, inputs.mask),
            inputs.affine,
        )
        _atomic_save_nifti(
            out_dir / "se.nii.gz",
            _volume_from_masked(contrast_result.se, inputs.mask),
            inputs.affine,
        )
        _atomic_save_nifti(
            out_dir / "statistic.nii.gz",
            _volume_from_masked(contrast_result.statistic, inputs.mask),
            inputs.affine,
        )
        _atomic_save_nifti(
            out_dir / "zstat.nii.gz",
            _volume_from_masked(contrast_result.z, inputs.mask),
            inputs.affine,
        )
        _atomic_save_nifti(
            out_dir / "valid_mask.nii.gz",
            _volume_from_masked(contrast_result.valid.astype(np.uint8), inputs.mask),
            inputs.affine,
        )
        _atomic_save_nifti(
            out_dir / "failure_mask.nii.gz",
            _volume_from_masked((~contrast_result.valid).astype(np.uint8), inputs.mask),
            inputs.affine,
        )
        if result.df_per_voxel is not None:
            _atomic_save_nifti(
                out_dir / "df.nii.gz",
                _volume_from_masked(result.df_per_voxel.astype(np.float32), inputs.mask),
                inputs.affine,
            )
        if result.converged_mask is not None:
            _atomic_save_nifti(
                out_dir / "converged_mask.nii.gz",
                _volume_from_masked(
                    result.converged_mask.astype(np.uint8), inputs.mask
                ),
                inputs.affine,
            )
        if contrast_result.z_asymptotic is not None:
            _atomic_save_nifti(
                out_dir / "z_asymptotic.nii.gz",
                _volume_from_masked(contrast_result.z_asymptotic, inputs.mask),
                inputs.affine,
            )
        if contrast_result.df is not None:
            _atomic_save_nifti(
                out_dir / "contrast_df.nii.gz",
                _volume_from_masked(
                    np.full(
                        contrast_result.valid.size,
                        float(contrast_result.df),
                        dtype=np.float32,
                    ),
                    inputs.mask,
                ),
                inputs.affine,
            )
        if result.optimizer_method_per_voxel is not None:
            _atomic_save_nifti(
                out_dir / "optimizer_method.nii.gz",
                _volume_from_masked(
                    result.optimizer_method_per_voxel.astype(np.float32), inputs.mask
                ),
                inputs.affine,
            )
        _atomic_write_json(
            out_dir / "contrast_metadata.json",
            {
                **contrast_result.to_metadata(),
                "estimator": result.estimator,
                "residual_df": result.residual_df,
                "engine_version": result.metadata.get("engine_version"),
                "ptfce_compatible": bool(
                    compiled.inference_plan.get("ptfce_compatible", False)
                ),
                "ptfce_path": compiled.inference_plan.get("ptfce_path"),
                "calibration": calibration_stamp(
                    result.estimator,
                    str(compiled.spec.inference),
                    acknowledged=bool(
                        (extra_metadata or {}).get("research_acknowledged", False)
                    ),
                ),
                "z_map_statistic": (
                    contrast_result.z_map_statistic
                    or contrast_result.statistic_name
                ),
                "z_map_file": "zstat.nii.gz",
                "optimizer_method_codes": result.metadata.get("optimizer_method_codes"),
            },
        )
        written.append(str(out_dir.relative_to(run_path)))

    n_valid = int(np.count_nonzero(result.valid_mask))
    n_invalid = int(np.count_nonzero(result.failure_mask))
    n_voxels = int(result.n_voxels)
    validation = {
        "run_layout_version": RUN_LAYOUT_VERSION,
        "engine_version": result.metadata.get("engine_version"),
        "estimator": result.estimator,
        "response_unit": compiled.response_unit,
        "hashes": dict(compiled.hashes),
        "input_hashes": dict(inputs.input_hashes),
        "row_map_ids": list(inputs.row_map_ids),
        "baseline_map_ids": (
            list(inputs.baseline_map_ids) if inputs.baseline_map_ids else None
        ),
        "mask_shape": list(inputs.shape),
        "n_rows": inputs.n_rows,
        "n_voxels": n_voxels,
        "n_valid_voxels": n_valid,
        "n_excluded_voxels": n_invalid,
        "exclusion_fraction": (
            float(n_invalid) / float(n_voxels) if n_voxels else 0.0
        ),
        "nonfinite_policy": inputs.nonfinite_policy,
        "compile_errors": [d.to_dict() for d in compiled.errors],
        "compile_warnings": [d.to_dict() for d in compiled.warnings],
        "diagnostics": dict(compiled.diagnostics),
        "cohort_counts": dict(compiled.cohort_counts),
        "inference_plan": dict(compiled.inference_plan),
        "residual_df_policy": dict(compiled.residual_df_policy),
        "engine_metadata": dict(result.metadata),
        "failure_counts": result.failure_counts(),
        "model_output_dirs": written,
        "calibration_status": CALIBRATION_STATUS,
        "calibration": calibration_stamp(
            result.estimator,
            str(compiled.spec.inference),
            acknowledged=bool((extra_metadata or {}).get("research_acknowledged", False)),
        ),
        "extra": dict(extra_metadata or {}),
    }
    _atomic_write_json(run_path / "validation.json", validation)
    _atomic_write_json(
        run_path / "status.json",
        {
            "status": "ok",
            "run_layout_version": RUN_LAYOUT_VERSION,
            "engine_version": result.metadata.get("engine_version"),
            "model_hash": compiled.hashes.get("model_hash"),
            "calibration_status": CALIBRATION_STATUS,
            "n_valid": n_valid,
            "n_invalid": n_invalid,
        },
    )
    return validation
