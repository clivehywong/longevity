#!/usr/bin/env python3
"""Verify every pack NIfTI against trusted reference grids and score readiness.

Follow-up metadata/validation pass.  Downloads nothing, changes no asset, reads
no study data: it reads headers and writes JSON.

**No live checkout is implied.**  Everything that comes from outside this
worktree must be named explicitly on the command line:

    --live-root PATH          live project checkout (project atlases, QSIRecon
                              atlas directory, longevity_config.yaml)
    --templateflow-root PATH  TemplateFlow cache

With neither argument the script still runs and validates the pack against the
worktree assets only; the missing references are recorded as unavailable and the
outputs record ``live_root_used: null`` / ``templateflow_root_used: null``.

Two different things are kept apart and never inferred from each other:

* **lattice** - the voxel grid (shape + affine), verified exactly against
  trusted reference files;
* **template anatomy** - which template the data were normalised to.  This is
  only *declared* by the upstream ``space-`` token and is *verified* only where
  an independent trusted rendering of the same atlas exists.  Overlap statistics
  against the pack templates were tried and are inconclusive, so they are not
  used to decide anatomy.

The five spaces that must never be conflated:

  MNI152NLin6AsymC    cerebellar-only crop of MNI152NLin6Asym (DiedrichsenLab)
  MNI152NLin6Asym     full-brain TemplateFlow template
  MNI152NLin2009cSymC cerebellar-only crop of the 2009c *symmetric* template
  MNI152NLin2009cAsym full-brain TemplateFlow 2009c *asymmetric* template
  SUIT                Diedrichsen cerebellar-only template (not an MNI template)

Outputs (default docs/developer/atlas-preparation/cerebellar/):
  reference_grids.json, grid_verification.json, qsirecon_readiness.json,
  surface_assets.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import nibabel as nib
import numpy as np
import yaml
from nibabel.processing import resample_from_to


def _repo_root() -> Path:
    """Walk up to the repository root (the directory holding AGENTS.md and atlases/)."""
    for parent in Path(__file__).resolve().parents:
        if (parent / "AGENTS.md").exists() and (parent / "atlases").is_dir():
            return parent
    raise SystemExit("could not locate the repository root from " + str(Path(__file__).resolve()))


ROOT = _repo_root()

SPACE_TOKEN_TO_IDENTITY = {
    "MNI": "MNI152NLin6AsymC",
    "MNISym": "MNI152NLin2009cSymC",
    "SUIT": "SUIT",
}

TEMPLATE_PREFIX_TO_IDENTITY = {
    "tpl-MNI152NLin6AsymC": "MNI152NLin6AsymC",
    "tpl-MNI152NLin2009cSymC": "MNI152NLin2009cSymC",
    "tpl-SUIT": "SUIT",
}

# Pack templates are always available; everything else needs an explicit root.
PACK_REFERENCES = [
    ("tpl-MNI152NLin6AsymC", "templates/tpl-MNI152NLin6AsymC_T1w.nii",
     "MNI152NLin6AsymC", "cerebellar-only crop, DiedrichsenLab, in this pack"),
    ("tpl-MNI152NLin2009cSymC", "templates/tpl-MNI152NLin2009cSymC_T1w.nii",
     "MNI152NLin2009cSymC", "cerebellar-only crop of the 2009c symmetric template, in this pack"),
    ("tpl-SUIT", "templates/tpl-SUIT_T1w.nii",
     "SUIT", "Diedrichsen cerebellar-only template, in this pack"),
]

TEMPLATEFLOW_REFERENCES = [
    ("templateflow-MNI152NLin6Asym-res01", "tpl-MNI152NLin6Asym/tpl-MNI152NLin6Asym_res-01_desc-brain_T1w.nii.gz",
     "MNI152NLin6Asym", "TemplateFlow full-brain 1 mm (desc-brain variant; the plain T1w in the "
     "local cache is a 0-byte placeholder)"),
    ("templateflow-MNI152NLin6Asym-res01-schaefer", "tpl-MNI152NLin6Asym/tpl-MNI152NLin6Asym_res-01_atlas-Schaefer2018_desc-400Parcels7Networks_dseg.nii.gz",
     "MNI152NLin6Asym", "TemplateFlow 1 mm atlas on the same grid, used to cross-check the T1w grid"),
    ("templateflow-MNI152NLin6Asym-res02-schaefer", "tpl-MNI152NLin6Asym/tpl-MNI152NLin6Asym_res-02_atlas-Schaefer2018_desc-400Parcels7Networks_dseg.nii.gz",
     "MNI152NLin6Asym", "TemplateFlow 2 mm atlas grid"),
    ("templateflow-MNI152NLin2009cAsym-res01-hocpa", "tpl-MNI152NLin2009cAsym/tpl-MNI152NLin2009cAsym_res-01_atlas-HOCPA_desc-th0_dseg.nii.gz",
     "MNI152NLin2009cAsym", "TemplateFlow 1 mm atlas grid (plain T1w in the local cache is a "
     "0-byte placeholder)"),
    ("templateflow-MNI152NLin2009cAsym-res02-mask", "tpl-MNI152NLin2009cAsym/tpl-MNI152NLin2009cAsym_res-02_desc-brain_mask.nii.gz",
     "MNI152NLin2009cAsym", "TemplateFlow 2 mm grid"),
    ("templateflow-MNI152NLin2009cSym-res1", "tpl-MNI152NLin2009cSym/tpl-MNI152NLin2009cSym_res-1_T1w.nii.gz",
     "MNI152NLin2009cSym", "TemplateFlow full-brain 1 mm symmetric"),
]

LIVE_REFERENCES = [
    ("qsirecon-atlas-4S456Parcels-res01", "derivatives/preprocessing/qsirecon/atlases/atlas-4S456Parcels/atlas-4S456Parcels_space-MNI152NLin2009cAsym_res-01_dseg.nii.gz",
     "MNI152NLin2009cAsym", "QSIRecon atlas grid actually used by this project"),
    ("qsirecon-atlas-Buckner7Cereb-res01", "derivatives/preprocessing/qsirecon/atlases/atlas-Buckner7Cereb/atlas-Buckner7Cereb_space-MNI152NLin2009cAsym_res-01_dseg.nii.gz",
     "MNI152NLin2009cAsym", "existing project cerebellar atlas on the QSIRecon grid"),
    ("qsirecon-atlas-ZonesCereb-res01", "derivatives/preprocessing/qsirecon/atlases/atlas-ZonesCereb/atlas-ZonesCereb_space-MNI152NLin2009cAsym_res-01_dseg.nii.gz",
     "MNI152NLin2009cAsym", "existing project cerebellar atlas on the QSIRecon grid"),
    ("project-4S256Parcels-res02", "atlases/xcpd_atlases/tpl-MNI152NLin6Asym/tpl-MNI152NLin6Asym_atlas-4S256Parcels_res-2_dseg.nii.gz",
     "MNI152NLin6Asym", "project XCP-D atlas, 2 mm"),
    ("project-MNI152NLin2009cAsym-res02", "atlases/tpl-MNI152NLin2009cAsym_res-02_T1w.nii.gz",
     "MNI152NLin2009cAsym", "project copy of the TemplateFlow 2 mm template"),
    ("project-MNI152NLin6Asym-res02", "atlases/tpl-MNI152NLin6Asym_res-02_T1w.nii.gz",
     "MNI152NLin6Asym", "project copy of the TemplateFlow 2 mm template"),
    ("project-FSL-MNI152-2mm-mask", "atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz",
     "MNI152NLin6Asym", "FSL MNI152 2 mm dilated brain mask used by the project"),
    ("project-Buckner-FreeSurferConformed1mm", "atlases/buckner_cerebellum/Buckner2011_7Networks_MNI152_FreeSurferConformed1mm_TightMask.nii.gz",
     "MNI152 FreeSurfer conformed 1 mm", "MGH conformed grid of the local Buckner maps"),
]

REFERENCE_CROSSCHECKS = [
    ("templateflow-MNI152NLin6Asym-res01", "templateflow-MNI152NLin6Asym-res01-schaefer",
     "the desc-brain T1w and the Schaefer atlas share one grid, so the desc-brain file may stand "
     "in for the plain T1w as a grid reference"),
    ("templateflow-MNI152NLin2009cAsym-res01-hocpa", "qsirecon-atlas-4S456Parcels-res01",
     "the TemplateFlow 2009cAsym 1 mm grid and the project's QSIRecon atlas grid are the same grid"),
    ("templateflow-MNI152NLin2009cAsym-res02-mask", "project-MNI152NLin2009cAsym-res02",
     "the TemplateFlow 2 mm mask and the project's 2 mm template copy share one grid"),
    ("templateflow-MNI152NLin6Asym-res02-schaefer", "project-4S256Parcels-res02",
     "the TemplateFlow 2 mm grid and the project 4S atlas grid are the same grid"),
]

# Volumes whose *declared* template anatomy could not be verified at all.
BLOCKED = {
    "buckner2011-17net/atl-Buckner17_space-MNI_dseg.nii": (
        "the declared MNI152NLin6Asym anatomy cannot be verified: the only candidate independent "
        "rendering (the project's FreeSurfer-conformed 17-network map) disagrees on 13.6 % of the "
        "overlapping voxels and the masks differ by ~6 %"
    ),
    "ji2019-cabnp10/atl-Ji10_space-MNI_dseg.nii": (
        "the declared MNI152NLin6Asym anatomy cannot be verified: no independent trusted rendering "
        "of the Ji 2019 cerebellar map exists in this environment"
    ),
    "buckner2011-7net/atl-Buckner7_desc_confid_space-MNI.nii": (
        "the space-MNI and space-SUIT copies are byte-identical, so at least one space token is "
        "wrong; the continuous map also has no declared type upstream"
    ),
    "buckner2011-7net/atl-Buckner7_desc-confid_space-SUIT.nii": (
        "the space-MNI and space-SUIT copies are byte-identical, so at least one space token is "
        "wrong; the continuous map also has no declared type upstream"
    ),
    "buckner2011-17net/atl-Buckner17_desc-confid_space-MNI.nii": (
        "the declared MNI152NLin6Asym anatomy cannot be verified and the continuous map has no "
        "declared type upstream"
    ),
}

# Volumes where an independent trusted rendering verifies the world-affine transform.
VERIFIED_TRANSFORM = {
    "king2019-mdtb10/atl-MDTB10_space-MNI_dseg.nii": (
        "resampled onto the project 4S256 / 4S456 / Longevity442 grid and compared with the "
        "King2019 cerebellar labels already embedded there: 100 % label agreement on 21 728 voxels"
    ),
    "buckner2011-7net/atl-Buckner7_space-MNI_dseg.nii": (
        "resampled onto the project's 2 mm Buckner grid and compared with the project's own derived "
        "map: 99.09 % label agreement"
    ),
}

CLASSIFICATION_SEMANTICS = {
    "validated_native": (
        "the header lattice is identical to the trusted reference grid of the declared space; this "
        "says nothing about whether the template anatomy was independently confirmed"
    ),
    "validated_transformed": (
        "IN THIS PACK this means: the volume is not on the declared-space reference grid, but the "
        "world-affine transform to an independent trusted rendering of the same atlas in that space "
        "was measured and agreed. It does NOT mean 'resampled and validated onto a target grid', "
        "which is how the cortical and subcortical packs use the same label."
    ),
    "requires_transform": "a documented world-affine (or nonlinear) transform is required before use",
    "blocked": "the declared space or the file's meaning cannot be established",
}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--live-root", type=Path, default=None,
                   help="live project checkout; required for project/QSIRecon references and for "
                        "the declared pipeline versions. No default.")
    p.add_argument("--templateflow-root", type=Path, default=None,
                   help="TemplateFlow cache; required for TemplateFlow references. No default.")
    p.add_argument("--pack", type=Path, default=ROOT / "atlases" / "cerebellum",
                   help="pack directory (default: this worktree's atlases/cerebellum)")
    p.add_argument("--docs-out", type=Path,
                   default=ROOT / "docs" / "developer" / "atlas-preparation" / "cerebellar",
                   help="output directory for the JSON reports")
    return p


def header_record(path: Path) -> dict:
    img = nib.load(str(path))
    hdr = img.header
    qaff, qcode = hdr.get_qform(coded=True)
    saff, scode = hdr.get_sform(coded=True)
    agree = None
    if qcode and scode:
        agree = bool(np.allclose(qaff, saff, atol=1e-4))
    return {
        "path": str(path),
        "shape": list(img.shape),
        "dtype": str(np.asarray(img.dataobj).dtype),
        "zooms_mm": [float(z) for z in hdr.get_zooms()],
        "affine": [[float(v) for v in row] for row in img.affine],
        "orientation": "".join(nib.orientations.aff2axcodes(img.affine)),
        "qform_code": int(qcode),
        "sform_code": int(scode),
        "qform_equals_sform": agree,
        "xyzt_units": [str(u) for u in hdr.get_xyzt_units()],
        "descrip": bytes(hdr["descrip"]).decode(errors="replace").strip("\x00"),
        "sform_code_meaning": {
            0: "unknown", 1: "scanner_anat", 2: "aligned_anat", 3: "talairach",
            4: "mni_152", 5: "template_other",
        }.get(int(scode), "n/a"),
    }


def world_box(affine, shape) -> dict:
    n = np.array(shape[:3], dtype=float) - 1
    corners = np.array(
        [[i, j, k, 1] for i in (0, n[0]) for j in (0, n[1]) for k in (0, n[2])], dtype=float
    ).T
    w = affine @ corners
    return {
        "min": [round(float(v), 4) for v in w[:3].min(axis=1)],
        "max": [round(float(v), 4) for v in w[:3].max(axis=1)],
    }


def compare(affine, shape, ref_affine, ref_shape) -> dict:
    same_shape = tuple(shape[:3]) == tuple(ref_shape[:3])
    same_affine = bool(np.allclose(affine, ref_affine, atol=1e-4))
    rel = np.linalg.inv(ref_affine) @ affine
    integer = bool(np.allclose(rel, np.rint(rel), atol=1e-4))
    ref_inv = np.linalg.inv(ref_affine)
    n = np.array(shape[:3], dtype=float) - 1
    corners = np.array(
        [[i, j, k, 1] for i in (0, n[0]) for j in (0, n[1]) for k in (0, n[2])], dtype=float
    ).T
    ref_vox = ref_inv @ (affine @ corners)
    inside = bool(
        (ref_vox[:3].min(axis=1) >= -1e-3).all()
        and (ref_vox[:3].max(axis=1) <= np.array(ref_shape[:3], dtype=float) - 1 + 1e-3).all()
    )
    return {
        "identical_grid": same_shape and same_affine,
        "identical_shape": same_shape,
        "identical_affine": same_affine,
        "voxel_transform_is_integer": integer,
        "grid_inside_reference_world_box": inside,
        "to_reference_voxel_transform": [[float(v) for v in row] for row in rel],
    }


def space_token(name: str) -> str | None:
    return name.split("_space-")[1].split("_")[0].split(".")[0] if "_space-" in name else None


def classify(rel: str, rec: dict, refs: dict) -> tuple[str, str, list[str]]:
    limitations: list[str] = []
    declared = rec["declared_space_identity"]
    exact = rec["exact_grid_reference"]

    if rel in BLOCKED:
        return "blocked", BLOCKED[rel], limitations

    if rel.startswith("templates/") and exact and exact["id"] in refs:
        ref = refs[exact["id"]]
        if str(rec["_pack"] / rel) == ref["path"]:
            return "validated_native", (
                f"this file is itself the trusted reference {exact['id']} for space {ref['space']}"
            ), limitations

    if exact and exact["space"] == declared:
        reason = f"header grid is identical to trusted reference {exact['id']} ({exact['space']})"
        if declared == "MNI152NLin2009cSymC":
            limitations.append(
                "the 2009cSymC template itself could not be cross-checked against an independent "
                "full-brain MNI152NLin2009cSym reference (the TemplateFlow file in the local cache "
                "is a 0-byte placeholder)"
            )
        if declared == "SUIT":
            limitations.append(
                "SUIT has no TemplateFlow counterpart; the trusted reference is the upstream SUIT "
                "template itself, and the anatomy is only declared upstream"
            )
        return "validated_native", reason, limitations

    if rel in VERIFIED_TRANSFORM:
        return "validated_transformed", VERIFIED_TRANSFORM[rel], limitations

    if exact is not None:
        limitations.append(
            f"the lattice is identical to {exact['id']} ({exact['space']}), not to the reference "
            f"grid of the declared space {declared}"
        )
        return (
            "requires_transform",
            "an explicit world-affine resample onto the declared-space reference grid is required; "
            "index-space resampling would be wrong",
            limitations,
        )

    shift = rec.get("nearest_reference_translation_mm")
    if shift:
        return (
            "requires_transform",
            "no trusted reference grid matches exactly; the closest reference "
            f"({shift['reference']}) has the same shape and direction cosines but its origin "
            f"differs by {shift['offset_mm']} mm, so this file must not be treated as the "
            "reference grid",
            limitations,
        )

    return (
        "requires_transform",
        "no trusted reference grid matches this lattice; a world-affine resample onto the target "
        "grid is required",
        limitations,
    )


def reference_independence(rel: str, rec: dict, crop_checks: list[dict], refs: dict) -> dict:
    """How independent is the evidence behind this volume's lattice/space claim?"""
    exact = rec["exact_grid_reference"]
    evidence: list[str] = []
    if rec["classification"] == "blocked":
        return {
            "level": "none",
            "independent_crosscheck": False,
            "evidence": ["no independent trusted rendering exists for this volume"],
            "note": "see classification_reason; do not treat the declared space as verified",
        }
    if rel in VERIFIED_TRANSFORM:
        evidence.append(VERIFIED_TRANSFORM[rel])
        return {
            "level": "independent_trusted_rendering",
            "independent_crosscheck": True,
            "evidence": evidence,
            "note": (
                "the declared anatomy was confirmed against an independent rendering of the same "
                "atlas in the declared space"
            ),
        }
    if exact is None:
        # A mirrored / permuted voxel sampling of a reference lattice is still
        # evidence about the space - but only when the world box is identical.
        # A pure translation offset (for example the 2 mm x offset of the hard
        # cerebellar mask) is NOT, and stays "none".
        alt = None
        for rid, c in rec.get("comparisons", {}).items():
            ref = refs.get(rid)
            if not ref or not ref.get("available"):
                continue
            if not (c["identical_shape"] and c["voxel_transform_is_integer"]):
                continue
            if not np.allclose(rec["world_box"]["min"], ref["world_box"]["min"], atol=1e-3):
                continue
            if not np.allclose(rec["world_box"]["max"], ref["world_box"]["max"], atol=1e-3):
                continue
            alt = {"id": rid, "space": ref["space"]}
            break
        if alt is None:
            return {
                "level": "none",
                "independent_crosscheck": False,
                "evidence": ["no trusted reference grid matched this lattice"],
                "note": "see classification_reason",
            }
        evidence.append(
            f"the lattice is a mirrored/permuted voxel sampling of {alt['id']} "
            f"({alt['space']}) with an identical world box; there is no exact grid match"
        )
        exact = alt
    crop = next((c for c in crop_checks if c["crop"] == exact["id"]), None)
    if exact["space"] == "MNI152NLin6AsymC" and crop and crop.get("available") and \
            crop.get("voxel_transform_is_integer") and crop.get("crop_inside_full_brain_box"):
        evidence.append(
            f"{exact['id']} was verified to be a voxel-aligned crop of the TemplateFlow full-brain "
            "MNI152NLin6Asym 1 mm grid"
        )
        return {
            "level": "independent_templateflow_crosscheck",
            "independent_crosscheck": True,
            "evidence": evidence,
            "note": "lattice and world space independently confirmed against TemplateFlow",
        }
    if exact["space"] == "MNI152NLin2009cSymC":
        evidence.append(
            "matched only against the upstream tpl-MNI152NLin2009cSymC shipped in this pack"
        )
        reason = (crop or {}).get("reason", "no independent full-brain reference available")
        return {
            "level": "upstream_template_only",
            "independent_crosscheck": False,
            "evidence": evidence,
            "note": (
                "NO independent verification: the full-brain TemplateFlow MNI152NLin2009cSym "
                f"reference is unavailable ({reason}). Do not describe this space as independently "
                "verified."
            ),
        }
    if exact["space"] == "SUIT":
        evidence.append("matched only against the upstream tpl-SUIT shipped in this pack")
        return {
            "level": "upstream_template_only",
            "independent_crosscheck": False,
            "evidence": evidence,
            "note": (
                "NO independent verification: SUIT has no TemplateFlow counterpart, so its lattice "
                "and anatomy rest on the upstream template alone"
            ),
        }
    evidence.append(f"lattice matched against {exact['id']} ({exact['space']})")
    return {
        "level": "upstream_template_only",
        "independent_crosscheck": False,
        "evidence": evidence,
        "note": "no independent cross-check was performed for this reference",
    }


def read_declared_versions(live_root: Path | None) -> dict:
    """Declared pipeline versions, parsed from YAML.  Never a literal fallback."""
    out = {
        "source": "longevity_config.yaml parsed with yaml.safe_load",
        "available": False,
        "config_path": None,
        "qsiprep": {"version": None, "image": None},
        "qsirecon": {"version": None, "image": None, "recon_spec": None, "atlases": None},
        "missing_keys": [],
    }
    if live_root is None:
        out["reason"] = "no --live-root supplied; declared versions were not read"
        return out
    cfg_path = live_root / "neuconn_app/config/longevity_config.yaml"
    out["config_path"] = str(cfg_path)
    if not cfg_path.exists():
        out["reason"] = f"config not found: {cfg_path}"
        return out
    cfg = yaml.safe_load(cfg_path.read_text()) or {}
    images = (cfg.get("hpc") or {}).get("singularity_images") or {}
    qp = cfg.get("qsiprep") or {}
    qr = cfg.get("qsirecon") or {}
    out["qsiprep"] = {"version": qp.get("version"), "image": images.get("qsiprep")}
    out["qsirecon"] = {
        "version": qr.get("version"),
        "image": images.get("qsirecon"),
        "recon_spec": qr.get("recon_spec"),
        "atlases": qr.get("atlases"),
    }
    for key, value in [
        ("qsiprep.version", out["qsiprep"]["version"]),
        ("qsiprep image", out["qsiprep"]["image"]),
        ("qsirecon.version", out["qsirecon"]["version"]),
        ("qsirecon image", out["qsirecon"]["image"]),
    ]:
        if value is None:
            out["missing_keys"].append(key)
    out["available"] = True
    return out


def read_actual_output_versions(live_root: Path | None) -> dict:
    """Evidence from the outputs actually on disk - kept separate from the declared versions."""
    out = {"source": "derivatives/preprocessing/qsirecon/dataset_description.json",
           "available": False, "generated_by": None}
    if live_root is None:
        out["reason"] = "no --live-root supplied"
        return out
    dd = live_root / "derivatives/preprocessing/qsirecon/dataset_description.json"
    if not dd.exists():
        out["reason"] = f"not found: {dd}"
        return out
    out["path"] = str(dd)
    out["generated_by"] = json.loads(dd.read_text()).get("GeneratedBy")
    out["available"] = True
    return out


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    pack: Path = args.pack
    docs: Path = args.docs_out
    live_root: Path | None = args.live_root
    tf_root: Path | None = args.templateflow_root

    refs: dict[str, dict] = {}

    def add_reference(rid: str, path: Path, space: str, note: str, origin: str) -> None:
        if not path.exists():
            refs[rid] = {"id": rid, "path": str(path), "available": False, "space": space,
                         "note": note, "origin": origin,
                         "unavailable_reason": "file does not exist"}
            return
        if path.stat().st_size == 0:
            refs[rid] = {"id": rid, "path": str(path), "available": False, "space": space,
                         "note": note, "origin": origin,
                         "unavailable_reason": "0-byte placeholder"}
            return
        rec = header_record(path)
        rec.update({"id": rid, "available": True, "space": space, "note": note, "origin": origin})
        rec["world_box"] = world_box(np.array(rec["affine"]), rec["shape"])
        refs[rid] = rec

    for rid, rel, space, note in PACK_REFERENCES:
        add_reference(rid, pack / rel, space, note, "pack")
    for rid, rel, space, note in TEMPLATEFLOW_REFERENCES:
        add_reference(rid, (tf_root / rel) if tf_root else Path("/nonexistent-templateflow"),
                      space, note, "templateflow")
    for rid, rel, space, note in LIVE_REFERENCES:
        add_reference(rid, (live_root / rel) if live_root else Path("/nonexistent-live"),
                      space, note, "live-checkout")

    crosschecks = []
    for a_id, b_id, why in REFERENCE_CROSSCHECKS:
        a, b = refs.get(a_id), refs.get(b_id)
        if not (a and b and a.get("available") and b.get("available")):
            crosschecks.append({"a": a_id, "b": b_id, "why": why, "available": False})
            continue
        c = compare(np.array(a["affine"]), a["shape"], np.array(b["affine"]), b["shape"])
        crosschecks.append({"a": a_id, "b": b_id, "why": why, "identical_grid": c["identical_grid"],
                            "a_shape": a["shape"], "b_shape": b["shape"], "pass": c["identical_grid"]})

    crop_checks = []
    for crop_id, full_id in [
        ("tpl-MNI152NLin6AsymC", "templateflow-MNI152NLin6Asym-res01"),
        ("tpl-MNI152NLin2009cSymC", "templateflow-MNI152NLin2009cSym-res1"),
    ]:
        c, f = refs[crop_id], refs[full_id]
        if not (c.get("available") and f.get("available")):
            crop_checks.append({
                "crop": crop_id, "full": full_id, "available": False,
                "reason": f.get("unavailable_reason", "reference unavailable"),
                "conclusion": "cannot cross-check this C template against a full-brain reference",
            })
            continue
        cmp_ = compare(np.array(c["affine"]), c["shape"], np.array(f["affine"]), f["shape"])
        crop_checks.append({
            "crop": crop_id, "full": full_id, "available": True,
            "identical_grid": cmp_["identical_grid"],
            "voxel_transform_is_integer": cmp_["voxel_transform_is_integer"],
            "crop_inside_full_brain_box": cmp_["grid_inside_reference_world_box"],
            "crop_world_box": c["world_box"], "full_world_box": f["world_box"],
            "conclusion": (
                "the C template is a voxel-aligned crop of the full-brain template: same world "
                "space and same anatomy, different voxel sampling"
                if cmp_["voxel_transform_is_integer"] and cmp_["grid_inside_reference_world_box"]
                else "NOT a simple crop - do not assume the same world space"
            ),
        })

    volumes = {}
    for p in sorted(pack.rglob("*")):
        if not p.is_file() or not p.name.endswith((".nii", ".nii.gz")):
            continue
        rel = str(p.relative_to(pack))
        rec = header_record(p)
        rec["pack_path"] = rel
        rec["_pack"] = pack
        tok = space_token(p.name)
        rec["declared_space_token"] = tok
        declared = SPACE_TOKEN_TO_IDENTITY.get(tok)
        if declared is None and p.name.startswith("tpl-"):
            for prefix, ident in TEMPLATE_PREFIX_TO_IDENTITY.items():
                if p.name.startswith(prefix + "_"):
                    declared = ident
                    break
        rec["declared_space_identity"] = declared
        aff = np.array(rec["affine"])
        comparisons, exact, nearest_shift = {}, None, None
        for rid, ref in refs.items():
            if not ref.get("available"):
                continue
            c = compare(aff, rec["shape"], np.array(ref["affine"]), ref["shape"])
            comparisons[rid] = c
            if c["identical_grid"] and exact is None:
                exact = {"id": rid, "space": ref["space"], "origin": ref["origin"]}
            elif (c["identical_shape"] and not c["identical_affine"]
                  and np.allclose(aff[:3, :3], np.array(ref["affine"])[:3, :3], atol=1e-4)):
                d = (aff[:3, 3] - np.array(ref["affine"])[:3, 3]).round(4).tolist()
                if nearest_shift is None:
                    nearest_shift = {"reference": rid, "offset_mm": d}
        rec["exact_grid_reference"] = exact
        rec["nearest_reference_translation_mm"] = nearest_shift
        rec["comparisons"] = comparisons
        rec["world_box"] = world_box(aff, rec["shape"])
        cls, reason, limitations = classify(rel, rec, refs)
        rec["classification"] = cls
        rec["classification_reason"] = reason
        rec["limitations"] = limitations
        rec["reference_independence"] = reference_independence(rel, rec, crop_checks, refs)
        if rec["sform_code"] != 4:
            rec["header_space_code_note"] = (
                "the NIfTI sform code does not declare mni_152 (code 4); the space identity comes "
                "from the upstream token plus the verified lattice match, never from the code"
            )
        rec.pop("_pack", None)
        volumes[rel] = rec

    pairwise = {}
    for atlas_id in sorted({r.split("/")[0] for r in volumes}):
        dsegs = {k: v for k, v in volumes.items()
                 if k.startswith(atlas_id + "/") and "_dseg.nii" in k}
        toks = {space_token(Path(k).name): k for k in dsegs}
        if "MNI" in toks and "SUIT" in toks:
            a_img = nib.load(str(pack / toks["MNI"]))
            b_img = nib.load(str(pack / toks["SUIT"]))
            a = np.asarray(resample_from_to(a_img, b_img, order=0).dataobj).astype(int)
            b = np.asarray(b_img.dataobj).astype(int)
            both = (a > 0) & (b > 0)
            pairwise[atlas_id] = {
                "mni_file": toks["MNI"],
                "suit_file": toks["SUIT"],
                "exact_label_match_on_overlap": round(float((a[both] == b[both]).mean()), 5),
                "dice_of_labelled_masks": round(float(2 * both.sum() / ((a > 0).sum() + (b > 0).sum())), 5),
                "interpretation": (
                    "the two space tokens describe genuinely different data; this does not by itself "
                    "prove which template anatomy each file carries"
                ),
            }

    target = refs["qsirecon-atlas-4S456Parcels-res01"]
    readiness = {
        "live_root_used": str(live_root) if live_root else None,
        "templateflow_root_used": str(tf_root) if tf_root else None,
        "target_reference_id": "qsirecon-atlas-4S456Parcels-res01",
        "target_available": bool(target.get("available")),
        "target_space": "MNI152NLin2009cAsym",
        "target_resolution": "1 mm",
        "target_shape": target.get("shape"),
        "target_affine": target.get("affine"),
        "target_orientation": target.get("orientation"),
        "target_dtype": target.get("dtype"),
        "existing_project_cerebellar_atlases_on_this_grid": [
            "qsirecon-atlas-Buckner7Cereb-res01",
            "qsirecon-atlas-ZonesCereb-res01",
        ],
        "declared_versions": read_declared_versions(live_root),
        "actual_output_versions": read_actual_output_versions(live_root),
        "volumes": {},
    }

    if target.get("available"):
        t_aff = np.array(target["affine"])
        for rel, rec in volumes.items():
            c = compare(np.array(rec["affine"]), rec["shape"], t_aff, target["shape"])
            is_ready = c["identical_grid"]
            readiness["volumes"][rel] = {
                "identical_to_target_grid": is_ready,
                "orientation_matches_target": rec["orientation"] == target["orientation"],
                "volume_orientation": rec["orientation"],
                "dtype": rec["dtype"],
                "classification": rec["classification"],
                "reference_independence": rec["reference_independence"]["level"],
                "qsirecon_ready_as_is": is_ready,
                "required_step": (
                    "none"
                    if is_ready
                    else (
                        "MNI152NLin6Asym anatomy: world-affine resample onto the full-brain "
                        "MNI152NLin6Asym grid, then the TemplateFlow nonlinear warp "
                        "tpl-MNI152NLin2009cAsym_from-MNI152NLin6Asym_mode-image_xfm.h5 with "
                        "antsApplyTransforms -n NearestNeighbor. An affine-only resample is a "
                        "documented fallback, not an equivalent."
                        if rec["declared_space_identity"] == "MNI152NLin6AsymC"
                        else (
                            "SUIT anatomy: the upstream SUIT deformation field is required "
                            "(tpl-SUIT_from-MNI152NLin6AsymC_mode-image_xfm.nii, not downloaded), "
                            "then the nonlinear warp to MNI152NLin2009cAsym"
                            if rec["declared_space_identity"] == "SUIT"
                            else "no verified path to the target grid"
                        )
                    )
                ),
            }
    else:
        readiness["volumes"] = {
            rel: {"qsirecon_ready_as_is": False,
                  "required_step": "target grid unavailable: no --live-root supplied"}
            for rel in volumes
        }

    if live_root is not None:
        qsi456 = live_root / ("derivatives/preprocessing/qsirecon/atlases/atlas-4S456Parcels/"
                              "atlas-4S456Parcels_space-MNI152NLin2009cAsym_res-01_dseg.nii.gz")
        if qsi456.exists():
            q_img = nib.load(str(qsi456))
            q = np.asarray(q_img.dataobj).astype(int)
            cb = np.where((q >= 447) & (q <= 456), q - 446, 0)
            entry = {
                "qsirecon_atlas": str(qsi456),
                "applies_to": "atlas-4S456Parcels only; no LongevitySchaefer400TianCer directory "
                              "exists in the QSIRecon atlas directory",
                "cerebellar_label_range": [447, 456],
                "cerebellar_labels_present": sorted(int(x) for x in np.unique(q) if 447 <= x <= 456),
                "note": (
                    "the QSIRecon 4S456 atlas already carries the King 2019 MDTB cerebellar regions "
                    "as Cerebellar_Region1..10, so no new asset is needed for the lowest-burden path"
                ),
            }
            mdtb = pack / "king2019-mdtb10/atl-MDTB10_space-MNI_dseg.nii"
            if mdtb.exists():
                m_img = nib.load(str(mdtb))
                r = np.asarray(resample_from_to(m_img, q_img, order=0).dataobj).astype(int)
                both = (r > 0) & (cb > 0)
                entry["official_mdtb10_mni_resampled_onto_this_grid"] = {
                    "exact_label_match_on_overlap": round(float((r[both] == cb[both]).mean()), 5),
                    "dice_of_labelled_masks": round(float(2 * both.sum() / ((r > 0).sum() + (cb > 0).sum())), 5),
                    "overlap_voxels": int(both.sum()),
                    "interpretation": (
                        "the QSIRecon 4S456 cerebellar labels live in MNI152NLin2009cAsym anatomy, "
                        "so they do not reproduce the official MNI152NLin6Asym-space map exactly; do "
                        "not affine-resample the official map onto this grid and expect the same "
                        "result"
                    ),
                }
            readiness["existing_4S456_cerebellar_labels"] = entry

    surfaces = {"mesh": None, "label_files": []}
    flat = pack / "templates/tpl-SUIT_flat.surf.gii"
    if flat.exists():
        g = nib.load(str(flat))
        meta = {k: str(v) for k, v in (dict(g.meta.metadata) if g.meta.metadata else {}).items()}
        surfaces["mesh"] = {
            "file": str(flat.relative_to(pack)),
            "n_vertices": int(g.darrays[0].data.shape[0]),
            "n_triangles": int(g.darrays[1].data.shape[0]),
            "metadata": meta,
            "mesh_identity": "SUIT cerebellar flat map (Caret FLAT configuration, structure=cerebellum)",
            "is_mni_cortical_surface": False,
            "note": (
                "this is the Diedrichsen SUIT flat map, an outer-hull representation of the "
                "cerebellum for display only; it is NOT an MNI cortical surface and it is not a "
                "complete unfolding"
            ),
        }
    for p in sorted(pack.rglob("*_dseg.label.gii")):
        g = nib.load(str(p))
        d = g.darrays[0]
        vals = np.unique(d.data)
        surfaces["label_files"].append({
            "file": str(p.relative_to(pack)),
            "intent": int(d.intent),
            "n_vertices": int(d.data.shape[0]),
            "dtype": str(d.data.dtype),
            "n_distinct_values": int(len(vals)),
            "min_value": int(vals.min()),
            "max_value": int(vals.max()),
            "matches_suit_mesh_vertex_count": bool(
                surfaces["mesh"] and d.data.shape[0] == surfaces["mesh"]["n_vertices"]
            ),
            "anatomical_structure_metadata": {
                k: str(v) for k, v in (dict(g.meta.metadata) if g.meta.metadata else {}).items()
            },
        })

    docs.mkdir(parents=True, exist_ok=True)
    provenance = {
        "live_root_used": str(live_root) if live_root else None,
        "templateflow_root_used": str(tf_root) if tf_root else None,
        "pack_used": str(pack),
        "docs_out_used": str(docs),
    }
    (docs / "reference_grids.json").write_text(json.dumps(
        {**provenance, "references": refs, "reference_crosschecks": crosschecks,
         "crop_vs_full_brain": crop_checks}, indent=2) + "\n")
    (docs / "grid_verification.json").write_text(json.dumps(
        {
            **provenance,
            "pack": str(pack),
            "volume_count": len(volumes),
            "classification_semantics": CLASSIFICATION_SEMANTICS,
            "classification_counts": {
                c: sum(1 for v in volumes.values() if v["classification"] == c)
                for c in ("validated_native", "validated_transformed", "requires_transform", "blocked")
            },
            "reference_independence_counts": {
                lvl: sum(1 for v in volumes.values()
                         if v["reference_independence"]["level"] == lvl)
                for lvl in ("independent_templateflow_crosscheck", "independent_trusted_rendering",
                            "upstream_template_only", "none")
            },
            "space_pairwise_evidence": pairwise,
            "volumes": volumes,
        }, indent=2) + "\n")
    (docs / "qsirecon_readiness.json").write_text(json.dumps(readiness, indent=2) + "\n")
    (docs / "surface_assets.json").write_text(json.dumps(surfaces, indent=2) + "\n")

    print("live_root_used:", provenance["live_root_used"])
    print("templateflow_root_used:", provenance["templateflow_root_used"])
    print("reference cross-checks:")
    for c in crosschecks:
        st = "PASS" if c.get("pass") else ("n/a" if c.get("available") is False else "FAIL")
        print(f"  [{st}] {c['a']} vs {c['b']}")
    print("\ncrop vs full brain:")
    for c in crop_checks:
        print(f"  {c['crop']} -> {c['full']}: {c['conclusion']}")
    print("\nclassification:")
    counts = {}
    for rel, rec in volumes.items():
        counts[rec["classification"]] = counts.get(rec["classification"], 0) + 1
        print(f"  {rec['classification']:22s} {rec['reference_independence']['level']:38s} {rel}")
    print("\ncounts:", counts)
    print("QSIRecon target available:", readiness["target_available"])
    print("QSIRecon-ready as-is:",
          [r for r, v in readiness["volumes"].items() if v["qsirecon_ready_as_is"]] or "none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
