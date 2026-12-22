#!/usr/bin/env python3
"""CAL-VOXEL harness: preregister, generate, run and aggregate.

Every calibration run goes through the **shipped** CLI
``script/group_custom_voxel_stats.py`` -- the same compile -> engine ->
effective mask -> FSL ``smoothest`` -> R pTFCE chain the application uses --
so the study measures the shipped path and never a private reimplementation.

**Synthetic only.**  Nothing here reads real subject data, real maps, real
derivatives, an active configuration, an atlas pack, the HPC or any
credential.  Every output carries the ``NOT CALIBRATED`` stamp the pipeline
itself writes, and this harness additionally stamps every record it produces.

Subcommands
-----------
``prepare``     crop the declared subvolume, write the immutable preregistration
``verify``      recompute and check the preregistration hash
``run-one``     one estimator on one seed (generating the dataset if needed)
``run-all``     the whole declared plan, with a bounded worker pool
``aggregate``   per-seed records -> evidence + verdicts

No path is defaulted anywhere: the mask source, the external tool config and
the work directory are explicit inputs.
"""

from __future__ import annotations

import argparse
import concurrent.futures as futures
import datetime as _dt
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import cal_voxel_design as design  # noqa: E402
import cal_voxel_generate as generate  # noqa: E402

CLI = REPO_ROOT / "script" / "group_custom_voxel_stats.py"

CALIBRATION_STATUS = "NOT CALIBRATED"


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _sha256_file(path: str | os.PathLike[str]) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _log(message: str) -> None:
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


# ---------------------------------------------------------------------------
# geometry / preregistration
# ---------------------------------------------------------------------------


def prepare_geometry(mask_source: Path, work: Path) -> dict[str, Any]:
    """Crop the declared subvolume out of the project dilated MNI mask."""
    import nibabel as nib

    image = nib.load(str(mask_source))
    data = np.asanyarray(image.dataobj) > 0.5
    origin = design.select_box(data)
    size = design.BOX_SIZE
    cropped = data[
        origin[0] : origin[0] + size,
        origin[1] : origin[1] + size,
        origin[2] : origin[2] + size,
    ].copy()
    affine = design.cropped_affine(np.asarray(image.affine, dtype=np.float64), origin)

    mask_dir = work / "mask"
    mask_dir.mkdir(parents=True, exist_ok=True)
    mask_path = mask_dir / "analysis_mask_subvolume.nii.gz"
    nib.save(nib.Nifti1Image(cropped.astype(np.uint8), affine), str(mask_path))

    centre_voxel = np.array(list(design.BLOB_CENTRE_VOXEL) + [1.0], dtype=np.float64)
    centre_mni = (affine @ centre_voxel)[:3]

    return {
        "mask_path": str(mask_path),
        "mask": cropped,
        "affine": affine,
        "origin": origin,
        "in_mask_voxels": int(np.count_nonzero(cropped)),
        "whole_mask_in_mask_voxels": int(np.count_nonzero(data)),
        "blob_centre_mni_mm": tuple(float(value) for value in centre_mni),
    }


def preregistration_paths(repo_root: Path) -> tuple[Path, Path]:
    return (
        repo_root / design.PREREGISTRATION_RELATIVE_PATH,
        repo_root / design.PREREGISTRATION_HASH_RELATIVE_PATH,
    )


def write_preregistration(
    *,
    repo_root: Path,
    geometry: dict[str, Any],
    mask_sha256: str,
    tool_config: dict[str, Any],
    versions: dict[str, Any],
) -> Path:
    """Write the immutable preregistration and its hash; refuse to overwrite."""
    path, hash_path = preregistration_paths(repo_root)
    if path.exists() or hash_path.exists():
        raise SystemExit(
            "REFUSED: a preregistration already exists "
            f"({path.name} / {hash_path.name}). It is immutable; nothing was "
            "written. Delete it only under an explicit, recorded decision."
        )

    criteria_source = repo_root / design.CRITERIA_SOURCE_RELATIVE_PATH
    recorded = _read_json(criteria_source)["pre_registration"]
    for key, value in design.CRITERIA.items():
        if key == "n_seeds_per_estimator":
            if int(recorded[key]) != int(value):
                raise SystemExit(
                    f"REFUSED: criteria constant {key}={value} does not match the "
                    f"recorded Stage 4 value {recorded[key]}"
                )
            continue
        if recorded[key] != value:
            raise SystemExit(
                f"REFUSED: criteria constant {key}={value!r} does not match the "
                f"recorded Stage 4 value {recorded[key]!r}"
            )

    code_files = [
        "neuconn_app/utils/group_model_spec.py",
        "neuconn_app/utils/group_voxel_model_engine.py",
        "neuconn_app/utils/group_voxel_pipeline.py",
        "neuconn_app/utils/group_voxel_run.py",
        "neuconn_app/utils/group_ptfce_adapter.py",
        "neuconn_app/utils/group_voxel_research_gate.py",
        "neuconn_app/utils/group_voxel_fdr.py",
        "script/group_custom_voxel_stats.py",
        "script/run_ptfce_map.R",
        "script/cal_voxel_design.py",
        "script/cal_voxel_generate.py",
        "script/cal_voxel_harness.py",
    ]
    code_hashes = {
        name: _sha256_file(repo_root / name)
        for name in code_files
        if (repo_root / name).exists()
    }

    payload = design.build_preregistration(
        geometry=design.GeometryRecord(
            origin=tuple(int(value) for value in geometry["origin"]),
            size=design.BOX_SIZE,
            in_mask_voxels=int(geometry["in_mask_voxels"]),
            whole_mask_in_mask_voxels=int(geometry["whole_mask_in_mask_voxels"]),
            affine=tuple(tuple(float(v) for v in row) for row in geometry["affine"]),
            blob_centre_mni_mm=tuple(float(v) for v in geometry["blob_centre_mni_mm"]),
        ),
        mask_sha256=mask_sha256,
        criteria_source_sha256=_sha256_file(criteria_source),
        code_hashes=code_hashes,
        tool_config=tool_config,
        versions=versions,
        created_utc=_dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    text = design.canonical_json(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    digest = design.preregistration_sha256(payload)
    hash_path.write_text(f"{digest}  {path.name}\n", encoding="utf-8")
    os.chmod(path, 0o444)
    os.chmod(hash_path, 0o444)
    return path


def verify_preregistration(repo_root: Path) -> dict[str, Any]:
    """Recompute the preregistration hash and refuse any drift."""
    path, hash_path = preregistration_paths(repo_root)
    if not path.exists() or not hash_path.exists():
        raise SystemExit("REFUSED: no preregistration artefact; run `prepare` first.")
    payload = _read_json(path)
    expected = hash_path.read_text(encoding="utf-8").split()[0]
    actual = design.preregistration_sha256(payload)
    if expected != actual:
        raise SystemExit(
            "REFUSED: the preregistration no longer matches its recorded hash "
            f"({expected} != {actual}). The study must not run against a "
            "modified preregistration."
        )
    return payload


# ---------------------------------------------------------------------------
# integrity gate: current sources vs the frozen preregistration
# ---------------------------------------------------------------------------

#: Dated, explicitly authorised deviation records.  The preregistration itself
#: is never edited; a drift between the current sources and the hashes frozen
#: in it is only tolerated when a record here covers it.
DEVIATIONS_RELATIVE_PATH = "docs/developer/cal-voxel-deviations.json"


def deviations_path(repo_root: Path) -> Path:
    return repo_root / DEVIATIONS_RELATIVE_PATH


def load_deviations(repo_root: Path) -> list[dict[str, Any]]:
    """Load the deviation records; an absent file means "no deviations"."""
    path = deviations_path(repo_root)
    if not path.exists():
        return []
    payload = _read_json(path)
    records = payload.get("deviations") if isinstance(payload, dict) else None
    if not isinstance(records, list):
        raise SystemExit(
            f"REFUSED: {path.name} must carry a `deviations` list; got "
            f"{type(records).__name__}."
        )
    return [record for record in records if isinstance(record, dict)]


def covered_files(records: Iterable[dict[str, Any]]) -> set[str]:
    """Paths covered by a record that is both reviewed and authorised."""
    covered: set[str] = set()
    for record in records:
        if record.get("reviewed") is not True:
            continue
        authorisation = record.get("authorisation")
        if not isinstance(authorisation, str) or not authorisation.strip():
            continue
        for name in record.get("files", ()) or ():
            if isinstance(name, str) and name.strip():
                covered.add(name.strip())
    return covered


def deviation_pin_report(
    repo_root: Path, records: Iterable[dict[str, Any]]
) -> dict[str, Any]:
    """Check that every covered file still matches its **approved** hash.

    A deviation record that only names a file would let that file drift
    indefinitely.  Each record must therefore pin the content hash it
    authorised; a covered file whose current hash differs from the pin is
    refused, and a covered file with no pin at all is refused too.
    """
    pinned: dict[str, str] = {}
    unpinned: list[str] = []
    drifted: list[str] = []
    for record in records:
        if record.get("reviewed") is not True:
            continue
        authorisation = record.get("authorisation")
        if not isinstance(authorisation, str) or not authorisation.strip():
            continue
        approved = record.get("approved_file_hashes")
        files = [
            name.strip()
            for name in (record.get("files", ()) or ())
            if isinstance(name, str) and name.strip()
        ]
        for name in files:
            path = repo_root / name
            if not isinstance(approved, dict) or name not in approved or not path.exists():
                unpinned.append(name)
                continue
            current = _sha256_file(path)
            if current != approved[name]:
                drifted.append(name)
            else:
                pinned[name] = current
    return {
        "pinned": pinned,
        "unpinned": sorted(set(unpinned)),
        "drifted_beyond_approval": sorted(set(drifted)),
    }


#: The **complete** set of machine-comparable design constants, bound to the
#: frozen preregistration field each one must equal.  This is deliberately not
#: an ad-hoc subset: geometry, planted effect, cohort and generator constants
#: are all compared.  Free-text statements in the preregistration (the box
#: rule, ``planted_in``, the limitation sentences) are not machine-comparable
#: and are therefore not bound; the constants that generate them are.
DESIGN_CONSTANT_FROZEN_PATHS: dict[str, tuple[str, str]] = {
    # geometry
    "geometry.box_size_voxels": ("geometry", "box_size_voxels"),
    "geometry.box_fill_band": ("geometry", "box_fill_band"),
    "geometry.voxel_size_mm": ("geometry", "voxel_size_mm"),
    "geometry.blob_centre_voxel_cropped": ("geometry", "blob_centre_voxel_cropped"),
    "geometry.mask_basename": ("geometry", "mask_basename"),
    "geometry.mask_provenance": ("geometry", "mask_provenance"),
    # planted effect
    "planted_effect.sigma_voxels": ("planted_effect", "sigma_voxels"),
    "planted_effect.amplitude": ("planted_effect", "amplitude"),
    "planted_effect.centre_voxel_cropped": ("planted_effect", "centre_voxel_cropped"),
    # cohort
    "cohort.n_subjects": ("cohort", "n_subjects"),
    "cohort.n_per_group": ("cohort", "n_per_group"),
    "cohort.groups": ("cohort", "groups"),
    "cohort.reference_group": ("cohort", "reference_group"),
    "cohort.sessions": ("cohort", "sessions"),
    "cohort.age_mean": ("cohort", "age_mean"),
    "cohort.age_sd": ("cohort", "age_sd"),
    "cohort.single_wave_subjects": ("cohort", "single_wave_subjects"),
    "cohort.missing_age_subjects": ("cohort", "missing_age_subjects"),
    "cohort.nonfinite_voxels": ("cohort", "nonfinite_voxels"),
    "cohort.constant_voxels": ("cohort", "constant_voxels"),
    # generator
    "generator.subject_sd": ("generator", "subject_sd"),
    "generator.subject_fwhm_mm": ("generator", "subject_fwhm_mm"),
    "generator.session_sd": ("generator", "session_sd"),
    "generator.session_fwhm_mm": ("generator", "session_fwhm_mm"),
    "generator.white_sd": ("generator", "white_sd"),
    "generator.age_pattern_seed": ("generator", "age_pattern_seed"),
    "generator.age_effect_per_sd": ("generator", "age_effect_per_sd"),
    "generator.padding_voxels": ("generator", "padding_voxels"),
}

DESIGN_CONSTANT_GETTERS: dict[str, Any] = {
    "geometry.box_size_voxels": lambda: design.BOX_SIZE,
    "geometry.box_fill_band": lambda: [design.BOX_FILL_MIN, design.BOX_FILL_MAX],
    "geometry.voxel_size_mm": lambda: design.VOXEL_SIZE_MM,
    "geometry.blob_centre_voxel_cropped": lambda: list(design.BLOB_CENTRE_VOXEL),
    "geometry.mask_basename": lambda: design.MASK_BASENAME,
    "geometry.mask_provenance": lambda: design.MASK_PROVENANCE,
    "planted_effect.sigma_voxels": lambda: design.BLOB_SIGMA_VOXELS,
    "planted_effect.amplitude": lambda: design.BLOB_AMPLITUDE,
    "planted_effect.centre_voxel_cropped": lambda: list(design.BLOB_CENTRE_VOXEL),
    "cohort.n_subjects": lambda: design.N_SUBJECTS,
    "cohort.n_per_group": lambda: design.N_PER_GROUP,
    "cohort.groups": lambda: list(design.GROUPS),
    "cohort.reference_group": lambda: design.REFERENCE_GROUP,
    "cohort.sessions": lambda: list(design.SESSIONS),
    "cohort.age_mean": lambda: design.AGE_MEAN,
    "cohort.age_sd": lambda: design.AGE_SD,
    "cohort.single_wave_subjects": lambda: design.N_SINGLE_WAVE_SUBJECTS,
    "cohort.missing_age_subjects": lambda: design.N_MISSING_AGE_SUBJECTS,
    "cohort.nonfinite_voxels": lambda: design.N_NONFINITE_VOXELS,
    "cohort.constant_voxels": lambda: design.N_CONSTANT_VOXELS,
    "generator.subject_sd": lambda: design.SUBJECT_SD,
    "generator.subject_fwhm_mm": lambda: design.SUBJECT_FWHM_MM,
    "generator.session_sd": lambda: design.SESSION_SD,
    "generator.session_fwhm_mm": lambda: design.SESSION_FWHM_MM,
    "generator.white_sd": lambda: design.WHITE_SD,
    "generator.age_pattern_seed": lambda: design.AGE_PATTERN_SEED,
    "generator.age_effect_per_sd": lambda: design.AGE_EFFECT_PER_SD,
    "generator.padding_voxels": lambda: design.GENERATOR_PAD_VOXELS,
}


def _normalise_constant(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return [_normalise_constant(item) for item in value]
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    return str(value)


def design_constant_drift(payload: Mapping[str, Any]) -> list[str]:
    """Every bound design constant that differs from the frozen value."""
    drift: list[str] = []
    for label in sorted(DESIGN_CONSTANT_FROZEN_PATHS):
        section, field = DESIGN_CONSTANT_FROZEN_PATHS[label]
        try:
            frozen_value = payload[section][field]
        except (KeyError, TypeError):
            drift.append(label)
            continue
        live_value = DESIGN_CONSTANT_GETTERS[label]()
        if _normalise_constant(live_value) != _normalise_constant(frozen_value):
            drift.append(label)
    return drift



def frozen_criteria(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The acceptance thresholds **as frozen in the preregistration**.

    Verdicts must never be computed from the live ``design.CRITERIA`` mapping:
    the frozen preregistration is the authority.
    """
    criteria = payload["criteria"]
    low, high = criteria["C3"]["range"]
    return {
        "C1_any_direction_max_hits": int(criteria["C1"]["max_hits"]),
        "C2_per_direction_max_hits": int(criteria["C2"]["max_hits"]),
        "C3_range": [float(low), float(high)],
        "C4_centroid_tolerance_voxels": float(
            criteria["C4"]["centroid_tolerance_voxels"]
        ),
        "n_seeds_per_estimator": int(criteria["n_seeds_per_estimator"]),
    }


def integrity_report(repo_root: Path) -> dict[str, Any]:
    """Compare the current sources / criteria / seeds / specs to the frozen
    preregistration and report every difference."""
    payload = verify_preregistration(repo_root)
    records = load_deviations(repo_root)
    covered = covered_files(records)

    recorded = dict(payload.get("code_hashes", {}))
    code_drift: list[str] = []
    executed: dict[str, str] = {}
    for name, frozen_hash in sorted(recorded.items()):
        candidate = repo_root / name
        if not candidate.exists():
            code_drift.append(name)
            continue
        digest = _sha256_file(candidate)
        executed[name] = digest
        if digest != frozen_hash:
            code_drift.append(name)

    frozen = frozen_criteria(payload)
    criteria_drift: list[str] = []
    for key, frozen_value in frozen.items():
        live_value = design.CRITERIA.get(key)
        if key == "C3_range":
            if [float(v) for v in (live_value or [])] != [float(v) for v in frozen_value]:
                criteria_drift.append(key)
        elif live_value != frozen_value:
            criteria_drift.append(key)

    seeds = payload["seeds"]
    seed_drift: list[str] = []
    null = seeds["null"]
    live_null = design.null_seeds()
    if (
        int(null["first"]) != int(live_null[0])
        or int(null["last"]) != int(live_null[-1])
        or int(null["n"]) != len(live_null)
        or null["sha256_of_seed_list"] != design.seed_list_sha256(live_null)
    ):
        seed_drift.append("null")
    if int(seeds["effect"]["seed"]) != int(design.EFFECT_SEED):
        seed_drift.append("effect")
    if list(seeds["supplementary_effect_context_only"]) != list(
        design.SUPPLEMENTARY_EFFECT_SEEDS
    ):
        seed_drift.append("supplementary_effect_context_only")
    if list(seeds["pilot_generator_check_only"]) != list(design.PILOT_SEEDS):
        seed_drift.append("pilot_generator_check_only")

    spec_drift: list[str] = []
    frozen_specs = dict(payload["estimators"]["spec_sha256"])
    live_specs = design._spec_hashes()  # the function that produced the frozen hashes
    for name in sorted(set(frozen_specs) | set(live_specs)):
        if frozen_specs.get(name) != live_specs.get(name):
            spec_drift.append(name)
    if list(payload["estimators"]["order"]) != list(design.ESTIMATORS):
        spec_drift.append("estimator_order")
    if dict(payload["estimators"]["primary_contrast"]) != dict(design.PRIMARY_CONTRAST):
        spec_drift.append("primary_contrast")

    uncovered = sorted(name for name in code_drift if name not in covered)
    pins = deviation_pin_report(repo_root, records)
    constants_drift = design_constant_drift(payload)

    return {
        "preregistration_sha256": design.preregistration_sha256(payload),
        "code_hashes_recorded": recorded,
        "code_hashes_executed": executed,
        "code_drift": sorted(code_drift),
        "code_drift_uncovered": uncovered,
        "criteria_drift": sorted(criteria_drift),
        "design_constant_drift": constants_drift,
        "seed_drift": sorted(seed_drift),
        "spec_drift": sorted(spec_drift),
        "covered_by_deviation_record": sorted(covered),
        "deviation_pins": pins,
        "deviation_records": [record.get("id") for record in records],
        "frozen_criteria": frozen,
    }


def verify_integrity(repo_root: Path) -> dict[str, Any]:
    """Refuse the study when anything drifted without an authorised record.

    Criteria, seeds, estimator specs and every bound design constant must match
    the frozen preregistration exactly -- there is no deviation mechanism for
    those, because changing one of them would silently redefine what the
    retained results mean.  Code-hash drift is tolerated only when a reviewed,
    authorised deviation record names the file **and** pins the content hash it
    approved, so a covered file cannot drift indefinitely.
    """
    report = integrity_report(repo_root)
    problems: list[str] = []
    if report["criteria_drift"]:
        problems.append(
            "criteria differ from the frozen preregistration: "
            f"{report['criteria_drift']}"
        )
    if report["design_constant_drift"]:
        problems.append(
            "design constants (geometry / planted effect / cohort / generator) "
            "differ from the frozen preregistration: "
            f"{report['design_constant_drift']}"
        )
    if report["seed_drift"]:
        problems.append(f"seed sets differ from the frozen preregistration: {report['seed_drift']}")
    if report["spec_drift"]:
        problems.append(
            "estimator specs differ from the frozen preregistration: "
            f"{report['spec_drift']}"
        )
    if report["code_drift_uncovered"]:
        problems.append(
            "code changed since the preregistration was frozen and no reviewed, "
            f"authorised deviation record covers it: {report['code_drift_uncovered']} "
            f"(add a record to {DEVIATIONS_RELATIVE_PATH})"
        )
    pins = report["deviation_pins"]
    if pins["unpinned"]:
        problems.append(
            "a covered file has no approved content hash pinned by its deviation "
            f"record: {pins['unpinned']} (add `approved_file_hashes` to the record)"
        )
    if pins["drifted_beyond_approval"]:
        problems.append(
            "a covered file drifted beyond the content hash its deviation record "
            f"approved: {pins['drifted_beyond_approval']} (a new reviewed record is "
            "required; a covered file must not drift indefinitely)"
        )
    if problems:
        raise SystemExit(
            "REFUSED: preregistration integrity check failed.\n  - "
            + "\n  - ".join(problems)
        )
    return report



# ---------------------------------------------------------------------------
# one run
# ---------------------------------------------------------------------------


def _spec_path(work: Path, estimator: str) -> Path:
    path = work / "specs" / f"{estimator}.json"
    if not path.exists():
        _write_json(path, design.ESTIMATOR_SPECS[estimator])
    return path


def _dataset_dir(work: Path, seed: int, effect: bool) -> Path:
    suffix = "effect" if effect else "null"
    return work / "data" / f"{suffix}-seed-{seed}"


def ensure_dataset(work: Path, seed: int, effect: bool, geometry: dict[str, Any]) -> Path:
    directory = _dataset_dir(work, seed, effect)
    if (directory / "dataset.json").exists():
        return directory
    generate.generate_dataset(
        seed,
        mask=geometry["mask"],
        affine=geometry["affine"],
        out_dir=directory,
        effect=effect,
    )
    return directory


def _load_geometry(work: Path) -> dict[str, Any]:
    import nibabel as nib

    mask_path = work / "mask" / "analysis_mask_subvolume.nii.gz"
    image = nib.load(str(mask_path))
    return {
        "mask_path": str(mask_path),
        "mask": np.asanyarray(image.dataobj) > 0.5,
        "affine": np.asarray(image.affine, dtype=np.float64),
    }


def verify_dataset(work: Path, seed: int, effect: bool) -> dict[str, Any]:
    """Reconstruct one sampled seed and compare it bit-for-bit with the
    retained dataset.

    This is what makes a sampled seed of the retained study auditable: the
    current generator is re-run into a **temporary** directory and every map is
    compared against the retained map.  Nothing inside ``work`` is written or
    modified.
    """
    import tempfile

    import nibabel as nib

    retained = _dataset_dir(work, seed, effect)
    if not (retained / "dataset.json").exists():
        raise SystemExit(
            f"REFUSED: no retained dataset at {retained}; nothing to verify."
        )
    geometry = _load_geometry(work)

    with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
        rebuilt = generate.generate_dataset(
            seed,
            mask=geometry["mask"],
            affine=geometry["affine"],
            out_dir=Path(tmp) / "rebuilt",
            effect=effect,
        )
        retained_maps = sorted((retained / "maps").glob("*.nii.gz"))
        rebuilt_maps = sorted((Path(tmp) / "rebuilt" / "maps").glob("*.nii.gz"))
        if [p.name for p in retained_maps] != [p.name for p in rebuilt_maps]:
            raise SystemExit(
                "REFUSED: the reconstructed dataset does not have the same map "
                "file set as the retained dataset."
            )
        identical = 0
        differing: list[str] = []
        for left, right in zip(retained_maps, rebuilt_maps):
            a = np.asanyarray(nib.load(str(left)).dataobj)
            b = np.asanyarray(nib.load(str(right)).dataobj)
            if np.array_equal(a, b, equal_nan=True):
                identical += 1
            else:
                differing.append(left.name)
        participants_retained = (retained / "participants.tsv").read_text(encoding="utf-8")
        participants_rebuilt = (
            Path(tmp) / "rebuilt" / "participants.tsv"
        ).read_text(encoding="utf-8")
        return {
            "seed": int(seed),
            "effect": bool(effect),
            "retained_dataset": str(retained),
            "n_maps": len(retained_maps),
            "n_bit_identical": identical,
            "differing_maps": differing,
            "participants_table_identical": participants_retained == participants_rebuilt,
            "reconstructed_paths": rebuilt.as_dict()["n_maps"],
            "note": (
                "Reconstruction into a temporary directory; nothing under the "
                "work directory was written or modified."
            ),
        }


def _voxel_metrics(contrast_dir: Path, mask: np.ndarray, blob_centre: Sequence[int]):
    import nibabel as nib

    z = np.asanyarray(nib.load(str(contrast_dir / "zstat.nii.gz")).dataobj, dtype=np.float64)
    effect = np.asanyarray(
        nib.load(str(contrast_dir / "effect.nii.gz")).dataobj, dtype=np.float64
    )
    valid = np.asanyarray(
        nib.load(str(contrast_dir / "valid_mask.nii.gz")).dataobj
    ) > 0.5
    valid &= mask
    n_valid = int(np.count_nonzero(valid))
    if n_valid == 0:
        return {"n_valid": 0}
    z_valid = z[valid]
    effect_valid = effect[valid]
    abs_z = np.abs(z_valid)
    peak_index = int(np.argmax(np.abs(effect_valid)))
    coords = np.argwhere(valid)
    peak_voxel = [int(value) for value in coords[peak_index]]
    peak_value = float(effect_valid[peak_index])
    distance = float(
        np.linalg.norm(
            np.array(peak_voxel, dtype=np.float64)
            - np.array(blob_centre, dtype=np.float64)
        )
    )
    df_value = None
    for candidate in ("contrast_df.nii.gz", "df.nii.gz"):
        df_path = contrast_dir / candidate
        if not df_path.exists():
            continue
        df_map = np.asanyarray(nib.load(str(df_path)).dataobj, dtype=np.float64)
        df_values = df_map[valid]
        finite = df_values[np.isfinite(df_values)]
        if finite.size:
            df_value = float(np.median(finite))
            break
    return {
        "n_valid": n_valid,
        "n_invalid": int(np.count_nonzero(mask) - n_valid),
        "fraction_abs_z_gt_196": float(np.mean(abs_z > 1.96)),
        "max_abs_z": float(np.max(abs_z)),
        "peak_effect_voxel": peak_voxel,
        "peak_effect_value": peak_value,
        "peak_effect_sign": 1 if peak_value > 0 else (-1 if peak_value < 0 else 0),
        "peak_distance_to_blob_centre": distance,
        "contrast_df": df_value,
    }


def _centroid_of_significant(sig_path: Path, mask: np.ndarray):
    import nibabel as nib

    sig = np.asanyarray(nib.load(str(sig_path)).dataobj) > 0.5
    sig &= mask
    coords = np.argwhere(sig)
    if coords.size == 0:
        return None, 0
    return [float(value) for value in coords.mean(axis=0)], int(coords.shape[0])


def run_one(
    *,
    work: Path,
    estimator: str,
    seed: int,
    effect: bool,
    tool_config_path: Path,
    repo_root: Path,
    geometry: dict[str, Any],
    timeout_seconds: float,
) -> dict[str, Any]:
    """Generate (if needed), run the shipped CLI once and collect the record."""
    started = time.time()
    dataset = ensure_dataset(work, seed, effect, geometry)
    run_dir = work / "derivatives" / f"{estimator}-seed-{seed}"
    allowed_root = work / "derivatives"
    allowed_root.mkdir(parents=True, exist_ok=True)
    spec_path = _spec_path(work, estimator)

    argv = [
        sys.executable,
        str(CLI),
        "--spec", str(spec_path),
        "--map-manifest", str(dataset / "map_manifest.tsv"),
        "--participants", str(dataset / "participants.tsv"),
        "--mask", str(geometry["mask_path"]),
        "--output", str(run_dir),
        "--allowed-derivatives-root", str(allowed_root),
        "--external-tool-config", str(tool_config_path),
        "--nonfinite-policy", "mask",
        "--ptfce-directions", "positive,negative",
        "--overwrite",
    ]
    if estimator in design.RESEARCH_ACKNOWLEDGED_ESTIMATORS:
        argv.append("--research-acknowledgement")

    log_dir = work / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{estimator}-seed-{seed}.log"
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            cwd=str(repo_root),
            timeout=timeout_seconds,
        )
        stdout, stderr, returncode = completed.stdout, completed.stderr, completed.returncode
    except subprocess.TimeoutExpired as exc:  # pragma: no cover - defensive
        stdout = (exc.stdout or b"").decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = (exc.stderr or b"").decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        returncode = 124
    log_path.write_text(
        f"$ {' '.join(argv)}\n--- exit {returncode} ---\n"
        f"--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}\n",
        encoding="utf-8",
    )

    record: dict[str, Any] = {
        "estimator": estimator,
        "seed": int(seed),
        "effect": bool(effect),
        "run_dir": str(run_dir),
        "log": str(log_path),
        "returncode": returncode,
        "wall_seconds": round(time.time() - started, 3),
        "calibration_status": CALIBRATION_STATUS,
        "real_cohort_inference_enabled": False,
    }
    if returncode != 0:
        record["failed"] = True
        record["stderr_tail"] = stderr[-2000:]
        _write_record(work, record)
        return record

    record["failed"] = False
    validation = _read_json(run_dir / "validation.json")
    summary = _read_json(run_dir / "execution_summary.json")
    contrast = design.PRIMARY_CONTRAST[estimator]
    contrast_dir = run_dir / "model_outputs" / contrast
    record["engine_metadata"] = {
        key: validation.get("engine_metadata", {}).get(key)
        for key in (
            "engine_version",
            "optimizer_attempts",
            "optimizer_successes",
            "optimizer_failures",
            "optimizer_method_used",
            "chain_policy",
            "single_method_diagnostic",
            "t_to_z_applied",
            "df_report",
            "small_df_contrasts",
        )
    }
    record["n_voxels"] = validation.get("n_voxels")
    record["exclusion_fraction"] = validation.get("exclusion_fraction")
    record["failure_counts"] = validation.get("failure_counts")
    record["cohort_counts"] = validation.get("cohort_counts")
    record["hashes"] = validation.get("hashes")
    record["inference_plan"] = validation.get("inference_plan")
    record["calibration"] = validation.get("calibration")
    record["stopped"] = bool(summary.get("stopped"))
    record["voxel_metrics"] = _voxel_metrics(
        contrast_dir, geometry["mask"], design.BLOB_CENTRE_VOXEL
    )

    ptfce: dict[str, Any] = {}
    if design.ESTIMATOR_SPECS[estimator]["inference"] == "ptfce":
        for direction in ("positive", "negative"):
            out_dir = run_dir / "ptfce_outputs" / f"{contrast}-{direction}"
            metadata_path = out_dir / "metadata.json"
            if not metadata_path.exists():
                ptfce[direction] = {"available": False}
                continue
            metadata = _read_json(metadata_path)
            centroid, count = _centroid_of_significant(
                out_dir / "significant_mask.nii.gz", geometry["mask"]
            )
            distance = None
            if centroid is not None:
                distance = float(
                    np.linalg.norm(
                        np.array(centroid, dtype=np.float64)
                        - np.array(design.BLOB_CENTRE_VOXEL, dtype=np.float64)
                    )
                )
            ptfce[direction] = {
                "available": True,
                "n_significant": int(metadata.get("n_significant", count)),
                "threshold_fwer_Z": metadata.get("threshold_fwer_Z"),
                "resel_count": metadata.get("resel_count"),
                "resels": metadata.get("resels"),
                "smoothest": metadata.get("smoothest"),
                "resel_guard": metadata.get("resel_guard"),
                "max_enhanced_z": metadata.get("max_enhanced_z"),
                "significant_centroid": centroid,
                "centroid_distance_to_blob_centre": distance,
                "ptfce_version": metadata.get("pinned_ptfce_version"),
                "package_versions": metadata.get("package_versions"),
                "timing": metadata.get("timing"),
                "calibration": metadata.get("calibration"),
            }
    record["ptfce"] = ptfce
    structural = design.ESTIMATOR_SPECS[estimator]["inference"] != "ptfce"
    if structural:
        record["any_direction_hit"] = None
        record["positive_hit"] = None
        record["negative_hit"] = None
        record["c1_c2_evaluable"] = False
        record["c1_c2_status"] = "not_evaluable_structural"
        record["c1_c2_not_evaluable_reason"] = design.OLS_C1_C2_NOT_EVALUABLE_REASON
    elif record.get("stopped"):
        record["any_direction_hit"] = None
        record["positive_hit"] = None
        record["negative_hit"] = None
        record["c1_c2_evaluable"] = False
        record["c1_c2_status"] = "inference_refused_by_failure_policy"
        record["c1_c2_not_evaluable_reason"] = (
            "the failure-fraction policy refused the multiple-comparison step, "
            "so the run produced no FWER significance"
        )
    elif not ptfce or not all(
        ptfce.get(direction, {}).get("available") for direction in ("positive", "negative")
    ):
        record["any_direction_hit"] = None
        record["positive_hit"] = None
        record["negative_hit"] = None
        record["c1_c2_evaluable"] = False
        record["c1_c2_status"] = "inference_missing"
        record["c1_c2_not_evaluable_reason"] = (
            "the pTFCE step did not produce both one-sided directions"
        )
    else:
        record["any_direction_hit"] = bool(
            any(
                ptfce.get(direction, {}).get("n_significant", 0) > 0
                for direction in ("positive", "negative")
            )
        )
        record["positive_hit"] = bool(ptfce["positive"]["n_significant"] > 0)
        record["negative_hit"] = bool(ptfce["negative"]["n_significant"] > 0)
        record["c1_c2_evaluable"] = True
        record["c1_c2_status"] = "evaluable"

    _write_record(work, record)
    return record


def _write_record(work: Path, record: dict[str, Any]) -> None:
    path = work / "records" / record["estimator"] / f"seed-{record['seed']}.json"
    _write_json(path, record)


# ---------------------------------------------------------------------------
# plan / driver
# ---------------------------------------------------------------------------


def declared_jobs(estimators: Sequence[str], seeds: Sequence[int], effect: bool):
    for estimator in estimators:
        for seed in seeds:
            yield {"estimator": estimator, "seed": int(seed), "effect": effect}


def run_all(
    *,
    work: Path,
    tool_config_path: Path,
    repo_root: Path,
    estimators: Sequence[str],
    seeds: Sequence[int],
    effect: bool,
    workers: int,
    timeout_seconds: float,
) -> None:
    geometry = _load_geometry(work)
    jobs = list(declared_jobs(estimators, seeds, effect))
    _log(f"running {len(jobs)} job(s) with {workers} worker(s)")

    # Datasets are shared between estimators, so build them up front and
    # serially: a worker must never race another worker on the same seed.
    for seed in seeds:
        ensure_dataset(work, int(seed), effect, geometry)
    _log("datasets ready")

    def _job(item: dict[str, Any]) -> dict[str, Any]:
        return run_one(
            work=work,
            estimator=item["estimator"],
            seed=item["seed"],
            effect=item["effect"],
            tool_config_path=tool_config_path,
            repo_root=repo_root,
            geometry=geometry,
            timeout_seconds=timeout_seconds,
        )

    if workers <= 1:
        for index, item in enumerate(jobs, start=1):
            record = _job(item)
            _log(
                f"[{index}/{len(jobs)}] {item['estimator']} seed {item['seed']} "
                f"rc={record['returncode']} any_hit={record.get('any_direction_hit')} "
                f"{record['wall_seconds']}s"
            )
        return

    with futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for index, record in enumerate(pool.map(_job, jobs), start=1):
            _log(
                f"[{index}/{len(jobs)}] {record['estimator']} seed {record['seed']} "
                f"rc={record['returncode']} any_hit={record.get('any_direction_hit')} "
                f"{record['wall_seconds']}s"
            )


# ---------------------------------------------------------------------------
# aggregation
# ---------------------------------------------------------------------------


def _wilson(hits: int, n: int, z: float = 1.959963984540054) -> list[float]:
    if n == 0:
        return [0.0, 1.0]
    p = hits / n
    denominator = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half = (z / denominator) * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [float(max(0.0, centre - half)), float(min(1.0, centre + half))]


def _clopper_pearson(hits: int, n: int, alpha: float = 0.05) -> list[float]:
    from scipy import stats

    if n == 0:
        return [0.0, 1.0]
    lower = 0.0 if hits == 0 else float(stats.beta.ppf(alpha / 2, hits, n - hits + 1))
    upper = 1.0 if hits == n else float(stats.beta.ppf(1 - alpha / 2, hits + 1, n - hits))
    return [lower, upper]


def _load_records(work: Path, estimator: str) -> list[dict[str, Any]]:
    directory = work / "records" / estimator
    if not directory.exists():
        return []
    records = []
    for path in sorted(directory.glob("seed-*.json")):
        records.append(_read_json(path))
    return records


def aggregate(work: Path, repo_root: Path, output: Path | None = None) -> dict[str, Any]:
    """Build the evidence payload and the per-estimator verdicts.

    Every threshold is read from the **frozen preregistration**, never from the
    live ``design.CRITERIA`` mapping.  ``output`` defaults to the retained
    evidence path; the closeout re-aggregation writes elsewhere so the
    retained evidence file is never overwritten.
    """
    verify_integrity(repo_root)
    preregistration = verify_preregistration(repo_root)
    thresholds = frozen_criteria(preregistration)
    null_seeds = set(design.null_seeds())

    payload: dict[str, Any] = {
        "study_id": design.STUDY_ID,
        "repo_head": design.REPO_HEAD,
        "preregistration_sha256": design.preregistration_sha256(preregistration),
        "calibration_status": CALIBRATION_STATUS,
        "real_cohort_inference_enabled": False,
        "geometry": preregistration["geometry"],
        "criteria": preregistration["criteria"],
        "nulls": {},
        "effects": {},
        "verdicts": {},
    }

    for estimator in design.ESTIMATORS:
        records = _load_records(work, estimator)
        null_records = [
            record
            for record in records
            if not record["effect"] and record["seed"] in null_seeds
        ]
        evaluable = [
            record for record in null_records if record.get("c1_c2_evaluable")
        ]
        entry: dict[str, Any] = {
            "n_records": len(null_records),
            "n_evaluable": len(evaluable),
            "n_failed_runs": sum(1 for r in null_records if r.get("failed")),
            "failed_seeds": [r["seed"] for r in null_records if r.get("failed")],
            "c1_c2_evaluable": bool(evaluable),
            "c1_c2_status_counts": {
                status: sum(1 for r in null_records if r.get("c1_c2_status") == status)
                for status in (
                    "evaluable",
                    "not_evaluable_structural",
                    "inference_refused_by_failure_policy",
                    "inference_missing",
                )
            },
            "non_evaluable_seeds": [
                r["seed"]
                for r in null_records
                if not r.get("failed") and not r.get("c1_c2_evaluable")
            ],
            "declared_n_seeds": thresholds["n_seeds_per_estimator"],
            "criteria_applicable_as_stated": len(evaluable)
            == thresholds["n_seeds_per_estimator"],
        }
        if not evaluable:
            entry["c1_c2_not_evaluable_reason"] = (
                design.OLS_C1_C2_NOT_EVALUABLE_REASON
            )
        fractions = [
            r["voxel_metrics"].get("fraction_abs_z_gt_196")
            for r in null_records
            if not r.get("failed") and r.get("voxel_metrics", {}).get("n_valid")
        ]
        fractions = [value for value in fractions if value is not None]
        if fractions:
            entry["mean_fraction_abs_z_gt_196"] = float(np.mean(fractions))
        exclusion = [
            r["exclusion_fraction"]
            for r in null_records
            if not r.get("failed") and r.get("exclusion_fraction") is not None
        ]
        if exclusion:
            entry["exclusion_fraction_mean"] = float(np.mean(exclusion))
            entry["exclusion_fraction_max"] = float(np.max(exclusion))
        resels = [
            r["ptfce"]["positive"]["resel_count"]
            for r in evaluable
            if r.get("ptfce", {}).get("positive", {}).get("available")
        ]
        if resels:
            entry["resel_count_mean"] = float(np.mean(resels))
            entry["resel_count_min"] = float(np.min(resels))
            entry["resel_count_max"] = float(np.max(resels))
        dfs = sorted(
            {
                r["voxel_metrics"].get("contrast_df")
                for r in null_records
                if not r.get("failed") and r.get("voxel_metrics", {}).get("contrast_df")
                is not None
            }
        )
        entry["contrast_df_values"] = dfs
        if evaluable:
            n = len(evaluable)
            any_hits = sum(1 for r in evaluable if r.get("any_direction_hit"))
            positive = sum(1 for r in evaluable if r.get("positive_hit"))
            negative = sum(1 for r in evaluable if r.get("negative_hit"))
            entry.update(
                {
                    "hits_any_direction": any_hits,
                    "hits_per_direction": {"positive": positive, "negative": negative},
                    "rate_any_direction": any_hits / n,
                    "mc_se_any_direction": float(np.sqrt((any_hits / n) * (1 - any_hits / n) / n)),
                    "wilson_95_any_direction": _wilson(any_hits, n),
                    "clopper_pearson_95_any_direction": _clopper_pearson(any_hits, n),
                    "wilson_95_per_direction": {
                        "positive": _wilson(positive, n),
                        "negative": _wilson(negative, n),
                    },
                    "clopper_pearson_95_per_direction": {
                        "positive": _clopper_pearson(positive, n),
                        "negative": _clopper_pearson(negative, n),
                    },
                }
            )
        payload["nulls"][estimator] = entry

        effect_records = [
            record
            for record in records
            if record["effect"] and record["seed"] == design.EFFECT_SEED
        ]
        if effect_records:
            record = effect_records[0]
            metrics = record.get("voxel_metrics", {})
            positive = record.get("ptfce", {}).get("positive", {})
            payload["effects"][estimator] = {
                "seed": record["seed"],
                "contrast": design.PRIMARY_CONTRAST[estimator],
                "available": not record.get("failed"),
                "peak_effect_voxel": metrics.get("peak_effect_voxel"),
                "peak_effect_value": metrics.get("peak_effect_value"),
                "peak_effect_sign": metrics.get("peak_effect_sign"),
                "peak_distance_to_blob_centre": metrics.get(
                    "peak_distance_to_blob_centre"
                ),
                "sign_correct": metrics.get("peak_effect_sign") == 1,
                "location_correct": metrics.get("peak_distance_to_blob_centre") == 0.0,
                "max_abs_z": metrics.get("max_abs_z"),
                "positive_n_significant": positive.get("n_significant"),
                "positive_threshold_fwer_Z": positive.get("threshold_fwer_Z"),
                "positive_significant_centroid": positive.get("significant_centroid"),
                "centroid_distance_to_blob_centre": positive.get(
                    "centroid_distance_to_blob_centre"
                ),
                "c4_evaluable": bool(record.get("ptfce")),
            }

        supplementary = [
            record
            for record in records
            if record["effect"] and record["seed"] in design.SUPPLEMENTARY_EFFECT_SEEDS
        ]
        if supplementary:
            payload.setdefault("supplementary_effect_context_only", {})[estimator] = [
                {
                    "seed": record["seed"],
                    "peak_effect_voxel": record.get("voxel_metrics", {}).get(
                        "peak_effect_voxel"
                    ),
                    "max_abs_z": record.get("voxel_metrics", {}).get("max_abs_z"),
                    "positive_n_significant": record.get("ptfce", {})
                    .get("positive", {})
                    .get("n_significant"),
                    "positive_threshold_fwer_Z": record.get("ptfce", {})
                    .get("positive", {})
                    .get("threshold_fwer_Z"),
                    "location_correct": record.get("voxel_metrics", {}).get(
                        "peak_distance_to_blob_centre"
                    )
                    == 0.0,
                }
                for record in sorted(supplementary, key=lambda item: item["seed"])
            ]

    # -- verdicts --------------------------------------------------------
    for estimator in design.ESTIMATORS:
        entry = payload["nulls"][estimator]
        verdict: dict[str, Any] = {"evaluated": True}
        if entry["c1_c2_evaluable"]:
            any_hits = entry["hits_any_direction"]
            positive = entry["hits_per_direction"]["positive"]
            negative = entry["hits_per_direction"]["negative"]
            verdict["C1_any_direction"] = {
                "value": any_hits,
                "threshold": thresholds["C1_any_direction_max_hits"],
                "pass": any_hits <= thresholds["C1_any_direction_max_hits"],
                "n_runs": entry["n_evaluable"],
                "criteria_applicable_as_stated": entry["criteria_applicable_as_stated"],
            }
            verdict["C2_per_direction"] = {
                "positive": positive,
                "negative": negative,
                "threshold": thresholds["C2_per_direction_max_hits"],
                "pass": max(positive, negative)
                <= thresholds["C2_per_direction_max_hits"],
                "n_runs": entry["n_evaluable"],
                "criteria_applicable_as_stated": entry["criteria_applicable_as_stated"],
            }
        else:
            verdict["C1_any_direction"] = {
                "pass": None,
                "not_evaluable_reason": design.OLS_C1_C2_NOT_EVALUABLE_REASON,
            }
            verdict["C2_per_direction"] = {
                "pass": None,
                "not_evaluable_reason": design.OLS_C1_C2_NOT_EVALUABLE_REASON,
            }
        if estimator == "pooled_delta_t":
            value = entry.get("mean_fraction_abs_z_gt_196")
            low, high = thresholds["C3_range"]
            verdict["C3_pooled_null_abs_z_gt_196"] = {
                "value": value,
                "range": [low, high],
                "pass": None if value is None else bool(low <= value <= high),
            }
        else:
            verdict["C3_pooled_null_abs_z_gt_196"] = {
                "pass": None,
                "not_applicable": "C3 is pooled-only",
                "observed_value": entry.get("mean_fraction_abs_z_gt_196"),
            }
        effect = payload["effects"].get(estimator)
        if effect is None:
            verdict["C4_planted_effect_recovery"] = {"pass": None, "missing": True}
        elif not effect["c4_evaluable"]:
            verdict["C4_planted_effect_recovery"] = {
                "pass": None,
                "not_evaluable_reason": (
                    "the estimator cannot produce an FWER-significant cluster, so "
                    "the centroid clause of C4 cannot be evaluated"
                ),
                "sign_correct": effect["sign_correct"],
                "location_correct": effect["location_correct"],
            }
        else:
            tolerance = thresholds["C4_centroid_tolerance_voxels"]
            distance = effect["centroid_distance_to_blob_centre"]
            cluster_ok = distance is not None and distance <= tolerance
            verdict["C4_planted_effect_recovery"] = {
                "sign_correct": effect["sign_correct"],
                "location_correct": effect["location_correct"],
                "centroid_distance_to_blob_centre": distance,
                "centroid_tolerance_voxels": tolerance,
                "cluster_within_tolerance": bool(cluster_ok),
                "pass": bool(
                    effect["sign_correct"] and effect["location_correct"] and cluster_ok
                ),
            }
        passes = [
            verdict[key]["pass"]
            for key in (
                "C1_any_direction",
                "C2_per_direction",
                "C3_pooled_null_abs_z_gt_196",
                "C4_planted_effect_recovery",
            )
        ]
        verdict["all_pass"] = (
            None if any(value is None for value in passes) else bool(all(passes))
        )
        verdict["any_fail"] = any(value is False for value in passes)
        payload["verdicts"][estimator] = verdict

    executed_code_hashes = {}
    for name in sorted(preregistration.get("code_hashes", {})):
        candidate = repo_root / name
        if candidate.exists():
            executed_code_hashes[name] = _sha256_file(candidate)
    drift = sorted(
        name
        for name in preregistration.get("code_hashes", {})
        if executed_code_hashes.get(name) != preregistration["code_hashes"][name]
    )
    payload["code_hashes"] = {
        "recorded_at_preregistration": preregistration.get("code_hashes", {}),
        "executed": executed_code_hashes,
        "changed_after_preregistration": drift,
        "note": (
            "A file listed in `changed_after_preregistration` differs from the "
            "hash frozen in the preregistration. The preregistration itself is "
            "unchanged and still verifies against its recorded hash; the drift "
            "is reported rather than hidden."
        ),
    }

    payload["statements"] = {
        "calibration": (
            "Every output of this study is NOT CALIBRATED. Passing or failing a "
            "criterion here does not clear the stamp and does not enable a real "
            "cohort run."
        ),
        "whole_brain": (
            "The geometry is a bounded subvolume of the project dilated 2 mm MNI "
            "mask. No whole-brain calibration is claimed."
        ),
        "real_cohort": (
            "No real subject data, real map or real derivative was read, and no "
            "real-cohort inference is enabled."
        ),
        "smoothness": (
            "The residual smoothness regime is synthetic and declared; no claim "
            "is made that it represents the real cohort's residual smoothness."
        ),
        "criteria": (
            "Criteria C1/C2/C3/C4 are copied unchanged from the Stage 4 "
            "pre-registration and were fixed before any map or result existed."
        ),
    }

    out = output if output is not None else work / "evidence" / "cal-voxel-evidence.json"
    _write_json(out, payload)
    _log(f"evidence written: {out}")
    return payload


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="CAL-VOXEL calibration harness")
    sub = parser.add_subparsers(dest="command", required=True)

    prepare = sub.add_parser("prepare")
    prepare.add_argument("--mask-source", required=True)
    prepare.add_argument("--external-tool-config", required=True)
    prepare.add_argument("--work", required=True)

    sub.add_parser("verify").add_argument("--repo-root", default=str(REPO_ROOT))

    integrity = sub.add_parser("verify-integrity")
    integrity.add_argument("--repo-root", default=str(REPO_ROOT))

    verify_dataset = sub.add_parser("verify-dataset")
    verify_dataset.add_argument("--work", required=True)
    verify_dataset.add_argument("--seed", required=True, type=int)
    verify_dataset.add_argument("--effect", action="store_true")

    run = sub.add_parser("run-one")
    run.add_argument("--work", required=True)
    run.add_argument("--external-tool-config", required=True)
    run.add_argument("--estimator", required=True, choices=list(design.ESTIMATORS))
    run.add_argument("--seed", required=True, type=int)
    run.add_argument("--effect", action="store_true")
    run.add_argument("--timeout-seconds", type=float, default=3600.0)

    run_all_parser = sub.add_parser("run-all")
    run_all_parser.add_argument("--work", required=True)
    run_all_parser.add_argument("--external-tool-config", required=True)
    run_all_parser.add_argument(
        "--estimators", default=",".join(design.ESTIMATORS)
    )
    run_all_parser.add_argument("--seed-first", type=int, default=design.NULL_SEED_FIRST)
    run_all_parser.add_argument("--seed-count", type=int, default=design.NULL_SEED_COUNT)
    run_all_parser.add_argument("--seeds", default=None)
    run_all_parser.add_argument("--effect", action="store_true")
    run_all_parser.add_argument("--workers", type=int, default=1)
    run_all_parser.add_argument("--timeout-seconds", type=float, default=3600.0)

    aggregate_parser = sub.add_parser("aggregate")
    aggregate_parser.add_argument("--work", required=True)
    aggregate_parser.add_argument("--repo-root", default=str(REPO_ROOT))
    aggregate_parser.add_argument(
        "--output",
        default=None,
        help=(
            "Write the evidence payload here instead of the retained "
            "work/evidence/cal-voxel-evidence.json path."
        ),
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "prepare":
        # An existing preregistration is immutable: prepare must refuse when the
        # current sources no longer match it without an authorised deviation.
        if preregistration_paths(REPO_ROOT)[0].exists():
            verify_integrity(REPO_ROOT)
        work = Path(args.work).expanduser().resolve()
        work.mkdir(parents=True, exist_ok=True)
        mask_source = Path(args.mask_source).expanduser().resolve()
        tool_config = _read_json(Path(args.external_tool_config).expanduser().resolve())
        geometry = prepare_geometry(mask_source, work)
        _log(
            f"cropped mask: origin={geometry['origin']} "
            f"in_mask={geometry['in_mask_voxels']}"
        )
        import nibabel  # noqa: F401
        import scipy

        versions = {
            "python": sys.version.split()[0],
            "numpy": np.__version__,
            "scipy": scipy.__version__,
            "nibabel": nibabel.__version__,
            "engine_version": "group-voxel-engine/2",
            "pipeline_version": "group-voxel-pipeline/2",
            "ptfce_adapter_version": "group-ptfce-adapter/2",
            "research_gate_version": "group-voxel-research-gate/2",
            "pinned_ptfce_version": "0.2.2.1",
        }
        path = write_preregistration(
            repo_root=REPO_ROOT,
            geometry=geometry,
            mask_sha256=_sha256_file(mask_source),
            tool_config=tool_config,
            versions=versions,
        )
        _log(f"preregistration written: {path}")
        return 0

    if args.command == "verify":
        payload = verify_preregistration(Path(args.repo_root))
        print(
            json.dumps(
                {
                    "verified": True,
                    "sha256": design.preregistration_sha256(payload),
                    "study_id": payload["study_id"],
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0

    if args.command == "verify-integrity":
        report = verify_integrity(Path(args.repo_root))
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    if args.command == "verify-dataset":
        work = Path(args.work).expanduser().resolve()
        print(json.dumps(verify_dataset(work, args.seed, args.effect), indent=2, sort_keys=True))
        return 0

    if args.command == "run-one":
        verify_integrity(REPO_ROOT)
        work = Path(args.work).expanduser().resolve()
        geometry = _load_geometry(work)
        record = run_one(
            work=work,
            estimator=args.estimator,
            seed=args.seed,
            effect=args.effect,
            tool_config_path=Path(args.external_tool_config).expanduser().resolve(),
            repo_root=REPO_ROOT,
            geometry=geometry,
            timeout_seconds=args.timeout_seconds,
        )
        print(json.dumps(record, indent=2, sort_keys=True))
        return 0 if not record.get("failed") else 1

    if args.command == "run-all":
        verify_integrity(REPO_ROOT)
        work = Path(args.work).expanduser().resolve()
        estimators = [item.strip() for item in args.estimators.split(",") if item.strip()]
        if args.seeds:
            seeds = [int(item) for item in args.seeds.split(",") if item.strip()]
        else:
            seeds = list(range(args.seed_first, args.seed_first + args.seed_count))
        run_all(
            work=work,
            tool_config_path=Path(args.external_tool_config).expanduser().resolve(),
            repo_root=REPO_ROOT,
            estimators=estimators,
            seeds=seeds,
            effect=args.effect,
            workers=max(1, int(args.workers)),
            timeout_seconds=args.timeout_seconds,
        )
        return 0

    if args.command == "aggregate":
        output = (
            Path(args.output).expanduser().resolve() if args.output else None
        )
        payload = aggregate(
            Path(args.work).expanduser().resolve(), Path(args.repo_root), output
        )
        print(json.dumps(payload["verdicts"], indent=2, sort_keys=True))
        return 0

    raise SystemExit(f"unknown command {args.command!r}")


if __name__ == "__main__":
    raise SystemExit(main())
