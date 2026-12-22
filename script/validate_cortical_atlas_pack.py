#!/usr/bin/env python
"""Validate the cortical atlas selection pack, including template space.

Family-specific (cortical) validator for the staged atlas selection pack under
``atlases/cortical/<atlas-id>/``. It only reads staged files: it never touches
subject data, never activates an atlas and never writes outside the pack /
report paths.

Every NIfTI in the pack is classified into exactly one of:

``validated_native``
    Measured geometry matches a trusted reference grid, the header is
    self-consistent, and the file is an upstream/official artefact or a byte
    copy of one. Usable as-is on that grid.
``validated_transformed``
    Measured geometry matches a trusted reference grid and the file is a
    project-derived artefact whose derivation from a ``validated_native`` file
    is proven voxel-exact (identity or axis flip).
``requires_transform``
    Measured geometry is proven, but it does not match the grid the file
    *declares* (BIDS template entity, file name token or sidecar). The file
    cannot be used as declared without a transform or a corrected declaration.
``blocked``
    Geometry cannot be proven: unreadable file, no usable sform/qform, or no
    trusted reference covers the measured grid.

Template assignment is **never** taken from a path, directory or BIDS entity.
A candidate is assigned a template only when its measured 3-D shape, voxel
size and world-space bounding box match a trusted reference image. Paths and
BIDS entities are recorded as *declarations* and are compared against the
measurement, which is how mismatches are detected.

Surface files (CIFTI dense label / dense scalar, FreeSurfer annotation) record
their mesh and density and are never described as MNI volumes.

Outputs
-------
* ``<atlas-id>/labels/labels.json`` and ``labels.tsv`` - machine-readable label
  inventory, with the provenance of every field.
* ``<atlas-id>/qc/*_ortho.png`` - small ortho overlays for the discrete
  volumetric atlases (unless ``--no-qc``).
* A JSON and a Markdown validation report, including the per-file space status.
* ``live-atlas-space-audit.{json,md}`` when ``--audit-live-atlases`` is given
  (read-only sweep of another atlas tree).

Usage
-----
    python script/validate_cortical_atlas_pack.py
    python script/validate_cortical_atlas_pack.py --atlas gordon-333 --no-qc
    python script/validate_cortical_atlas_pack.py \
        --audit-live-atlases "$LIVE_CHECKOUT/atlases"
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import warnings
from pathlib import Path

import nibabel as nib
import numpy as np
from nibabel.freesurfer import read_annot
from nibabel.processing import resample_from_to

warnings.filterwarnings("ignore")

REPO = Path(__file__).resolve().parents[1]
DEFAULT_PACK = REPO / "atlases" / "cortical"
DEFAULT_DOCS = REPO / "docs" / "developer" / "atlas-preparation" / "cortical"
SHARED = "_shared"
MASK_NAME = "MNI152_T1_2mm_brain_mask_dil.nii.gz"
BG_NAME = "tpl-MNI152NLin6Asym_res-02_T1w.nii.gz"
REFERENCE_REGISTRY = Path(SHARED) / "references" / "references.json"
QUARANTINE_DIR = "_quarantine"

FSLR32K_VERTICES = 32492
FSAVERAGE_VERTICES = 163842

STATUSES = ("validated_native", "validated_transformed", "requires_transform",
            "blocked")

# Surface extensions that must never be described as an MNI volume.
SURFACE_SUFFIXES = (".dlabel.nii", ".dscalar.nii", ".annot", ".label.gii",
                    ".surf.gii", ".shape.gii", ".func.gii")

# Declaration tokens -> canonical template id. This is a *name* mapping only;
# it is never used as proof of geometry.
DECLARED_TOKENS = {
    "MNI152NLin6Asym": "MNI152NLin6Asym",
    "MNI152NLin2009cAsym": "MNI152NLin2009cAsym",
    "MNI152NLin2009aAsym": "MNI152NLin2009aAsym",
    "MNI152NLin2009bAsym": "MNI152NLin2009bAsym",
    "MNI152NLin6Sym": "MNI152NLin6Sym",
    # CBIG / FSL name for the 6th-generation MNI152 template. Recorded with
    # its source; the mapping is a naming convention, not a measurement.
    "FSLMNI152": "MNI152NLin6Asym",
}
DECLARED_TOKEN_SOURCE = (
    "CBIG Schaefer2018_LocalGlobal README: the parcellations were projected "
    "to FSL MNI152 space; the project atlas README records FSLMNI152 as "
    "'aka NLin6Asym'.")

# --------------------------------------------------------------------------
# Family specification (cortical). Paths are relative to the pack root.
# --------------------------------------------------------------------------
ATLASES: dict[str, dict] = {
    "schaefer2018-200": {
        "title": "Schaefer 2018, 200 parcels",
        "kind": "cbig",
        "n_parcels": 200,
        "homotopic": False,
        "variants": {
            "7Networks": {
                "stem": "Schaefer2018_200Parcels_7Networks_order",
                "glossary": "Yeo2011_7networks_N1000.split_components.glossary.csv",
            },
            "17Networks": {
                "stem": "Schaefer2018_200Parcels_17Networks_order",
                "glossary": "Yeo2011_17networks_N1000.split_components.glossary.csv",
            },
        },
    },
    "schaefer2018-400": {
        "title": "Schaefer 2018, 400 parcels",
        "kind": "cbig",
        "n_parcels": 400,
        "homotopic": False,
        "variants": {
            "7Networks": {
                "stem": "Schaefer2018_400Parcels_7Networks_order",
                "glossary": "Yeo2011_7networks_N1000.split_components.glossary.csv",
            },
            "17Networks": {
                "stem": "Schaefer2018_400Parcels_17Networks_order",
                "glossary": "Yeo2011_17networks_N1000.split_components.glossary.csv",
            },
        },
    },
    "yan2023-homotopic-400": {
        "title": "Yan 2023 homotopic, 400 parcels",
        "kind": "cbig",
        "n_parcels": 400,
        "homotopic": True,
        "variants": {
            "yeo7": {
                "stem": "400Parcels_Yeo2011_7Networks",
                "glossary": "Yeo2011_7networks_N1000.split_components.glossary.csv",
            },
            "yeo17": {
                "stem": "400Parcels_Yeo2011_17Networks",
                "glossary": "Yeo2011_17networks_N1000.split_components.glossary.csv",
            },
            "kong17": {
                "stem": "400Parcels_Kong2022_17Networks",
                "glossary": None,
            },
        },
    },
    "glasser-hcpmmp1-360": {
        "title": "Glasser / HCP-MMP1, 360 cortical areas",
        "kind": "xcpd",
        "n_parcels": 360,
        "atlas_name": "Glasser",
        "homotopic": None,
        "variants": {},
    },
    "gordon-333": {
        "title": "Gordon 2016, 333 cortical parcels",
        "kind": "xcpd",
        "n_parcels": 333,
        "atlas_name": "Gordon",
        "homotopic": None,
        "variants": {},
    },
}


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------
class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []

    def check(self, atlas: str, name: str, status: str, detail: str,
              **extra) -> None:
        rec = {"atlas": atlas, "check": name, "status": status, "detail": detail}
        rec.update(extra)
        self.checks.append(rec)

    def ok(self, atlas, name, detail, **extra):
        self.check(atlas, name, "pass", detail, **extra)

    def warn(self, atlas, name, detail, **extra):
        self.check(atlas, name, "warn", detail, **extra)

    def fail(self, atlas, name, detail, **extra):
        self.check(atlas, name, "fail", detail, **extra)

    @property
    def n_fail(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "fail")

    @property
    def n_warn(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "warn")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_integer_valued(arr: np.ndarray) -> bool:
    if not np.issubdtype(arr.dtype, np.number):
        return False
    finite = arr[np.isfinite(arr)]
    return bool(np.all(np.equal(np.mod(finite, 1), 0)))


def is_surface(path: Path) -> bool:
    name = path.name
    return any(name.endswith(s) for s in SURFACE_SUFFIXES)


# --------------------------------------------------------------------------
# Geometry measurement, trusted references and space classification
# --------------------------------------------------------------------------
def world_bbox(affine: np.ndarray, shape) -> tuple[np.ndarray, np.ndarray]:
    corners = np.array([[i, j, k, 1.0]
                        for i in (0, shape[0] - 1)
                        for j in (0, shape[1] - 1)
                        for k in (0, shape[2] - 1)])
    w = corners @ affine.T
    return w[:, :3].min(0), w[:, :3].max(0)


def measure_geometry(path: Path) -> dict:
    """Measure a NIfTI's geometry from its header. Never reads the path name."""
    img = nib.load(path)
    hdr = img.header
    aff = np.asarray(img.affine, dtype=float)
    shape = tuple(int(x) for x in img.shape[:3])
    lo, hi = world_bbox(aff, shape)
    sform = np.asarray(img.get_sform(), dtype=float)
    qform = np.asarray(img.get_qform(), dtype=float)
    return {
        "ndim": len(img.shape),
        "shape": list(shape),
        "voxel_size_mm": [round(float(z), 6) for z in hdr.get_zooms()[:3]],
        "direction": "".join(nib.aff2axcodes(aff)),
        "affine": [[round(float(v), 6) for v in row] for row in aff],
        "sform_code": int(hdr["sform_code"]),
        "qform_code": int(hdr["qform_code"]),
        "sform_equals_qform": bool(np.allclose(sform, qform)),
        "determinant": round(float(np.linalg.det(aff[:3, :3])), 6),
        "is_oblique": bool(not np.allclose(
            np.abs(aff[:3, :3]) - np.diag(np.abs(np.diag(aff[:3, :3]))), 0,
            atol=1e-4)),
        "world_bbox_min": [round(float(v), 4) for v in lo],
        "world_bbox_max": [round(float(v), 4) for v in hi],
        "xyzt_units": list(hdr.get_xyzt_units()),
    }


def load_references(pack_root: Path) -> list[dict]:
    reg = pack_root / REFERENCE_REGISTRY
    if not reg.is_file():
        return []
    payload = json.loads(reg.read_text())
    refs = []
    for ref in payload.get("references", []):
        p = pack_root / ref["path"]
        if not p.is_file():
            refs.append({**ref, "present": False})
            continue
        measured = measure_geometry(p)
        entry = dict(ref)
        entry["present"] = True
        entry["measured_geometry"] = measured
        entry["sha256_matches_registry"] = (
            sha256(p) == ref.get("sha256"))
        refs.append(entry)
    return refs


def _grid_equal(geo: dict, ref_geo: dict, atol: float = 1e-3) -> bool:
    if tuple(geo["shape"]) != tuple(ref_geo["shape"]):
        return False
    if not np.allclose(geo["voxel_size_mm"], ref_geo["voxel_size_mm"],
                       atol=1e-4):
        return False
    if not np.allclose(geo["world_bbox_min"], ref_geo["world_bbox_min"],
                       atol=atol):
        return False
    if not np.allclose(geo["world_bbox_max"], ref_geo["world_bbox_max"],
                       atol=atol):
        return False
    return True


def storage_convention(direction: str) -> str:
    """Map an axis-code triple to the usual radiological / neurological name."""
    if direction == "LAS":
        return "radiological (LAS)"
    if direction == "RAS":
        return "neurological (RAS)"
    return f"other ({direction})"


def affine_relation(geo: dict, ref_geo: dict, atol: float = 1e-5):
    """How the candidate affine relates to a reference affine.

    Returns ``(relation, axis)``. ``identical`` means the same voxel-to-world
    mapping and therefore the same storage direction. ``axisN_flip`` means the
    candidate affine equals ``reference_affine @ flip_N``, i.e. the candidate
    voxel array is the reference voxel array reversed along axis N and the
    world-space placement is unchanged.
    """
    a = np.asarray(geo["affine"], dtype=float)
    r = np.asarray(ref_geo["affine"], dtype=float)
    if np.allclose(a, r, atol=atol):
        return "identical", None
    shape = ref_geo["shape"]
    for ax in range(3):
        flip = np.eye(4)
        flip[ax, ax] = -1.0
        flip[ax, 3] = float(shape[ax] - 1)
        if np.allclose(a, r @ flip, atol=atol):
            return f"axis{ax}_flip", ax
    return "unrecognised", None


def match_references(geo: dict, refs: list[dict]) -> list[dict]:
    out = []
    for ref in refs:
        if not ref.get("present"):
            continue
        if not _grid_equal(geo, ref["measured_geometry"]):
            continue
        relation, axis = affine_relation(geo, ref["measured_geometry"])
        entry = dict(ref)
        entry["affine_relation"] = relation
        entry["affine_relation_axis"] = axis
        out.append(entry)
    return out


def declared_template(path: Path) -> dict:
    """Parse a *declaration* from path tokens. Never used as proof."""
    text = "/".join(path.parts)
    for token, canonical in DECLARED_TOKENS.items():
        if token in text:
            specific = canonical != "MNI152"
            return {
                "declared_token": token,
                "declared_template": canonical,
                "declaration_specific": specific,
                "source": DECLARED_TOKEN_SOURCE if token == "FSLMNI152"
                else "path / BIDS template entity",
            }
    if "MNI152" in text:
        return {
            "declared_token": "MNI152",
            "declared_template": "MNI152 (unspecified)",
            "declaration_specific": False,
            "source": "path / BIDS template entity",
        }
    return {"declared_token": None, "declared_template": None,
            "declaration_specific": False, "source": None}


def declared_resolution(path: Path) -> dict:
    text = "/".join(path.parts)
    for token, mm in (("res-01", 1.0), ("_1mm", 1.0), ("res-02", 2.0),
                      ("_2mm", 2.0), ("_3mm", 3.0)):
        if token in text:
            return {"declared_token": token, "declared_voxel_mm": mm}
    return {"declared_token": None, "declared_voxel_mm": None}


def classify_nifti(path: Path, refs: list[dict], *,
                   derived_from: Path | None = None,
                   transform: str | None = None,
                   provenance: str = "upstream",
                   declared_override: dict | None = None) -> dict:
    """Classify one NIfTI into one of STATUSES, with evidence.

    ``declared_override`` lets a caller classify a *prepared* file against the
    declaration of the file it was copied from, which is how a quarantined
    rename is shown to fix a declaration defect.
    """
    decl = declared_override if declared_override is not None \
        else declared_template(path)
    decl_res = declared_resolution(path)
    try:
        geo = measure_geometry(path)
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "blocked",
            "reason": f"unreadable: {type(exc).__name__}: {exc}",
            "declaration": decl,
            "declared_resolution": decl_res,
        }

    matched = match_references(geo, refs)
    measured_templates = sorted({r["template"] for r in matched})
    measured_ids = sorted(r["id"] for r in matched)
    affine_relations = {r["id"]: r["affine_relation"] for r in matched}
    unrecognised = [k for k, v in affine_relations.items()
                    if v == "unrecognised"]
    canonical = set(DECLARED_TOKENS.values())
    preferred = [t for t in measured_templates if t in canonical]
    primary_template = (preferred[0] if preferred
                        else (measured_templates[0] if measured_templates
                              else None))

    header_issues = []
    if geo["sform_code"] == 0 and geo["qform_code"] == 0:
        header_issues.append("sform_code and qform_code are both 0 "
                             "(placement unknown)")
    elif geo["sform_code"] == 0:
        header_issues.append("sform_code is 0; placement relies on qform")
    elif geo["qform_code"] == 0:
        header_issues.append("qform_code is 0 (qform unknown); placement "
                             "relies on sform")
    if not geo["sform_equals_qform"]:
        header_issues.append("sform and qform affines disagree")
    if abs(geo["determinant"]) < 1e-8:
        header_issues.append("affine is degenerate")
    if geo["is_oblique"]:
        header_issues.append("affine is oblique")

    header_quality = "ok" if not header_issues else "weak"

    result = {
        "declaration": decl,
        "declared_resolution": decl_res,
        "geometry": geo,
        "header_quality": header_quality,
        "header_issues": header_issues,
        "matched_reference_ids": measured_ids,
        "affine_relations": affine_relations,
        "measured_templates": measured_templates,
        "measured_template": primary_template,
        "measured_template_aliases": measured_templates,
        "direction": geo["direction"],
        "storage_convention": storage_convention(geo["direction"]),
        "provenance": provenance,
    }

    if unrecognised:
        result["status"] = "blocked"
        result["reason"] = (
            "the affine does not equal the reference affine or a pure axis "
            f"flip of it for reference(s) {unrecognised}; placement cannot be "
            "proven")
        return result

    if geo["sform_code"] == 0 and geo["qform_code"] == 0:
        result["status"] = "blocked"
        result["reason"] = "no usable sform or qform; placement cannot be proven"
        return result

    if not matched:
        result["status"] = "blocked"
        result["reason"] = ("no trusted reference covers this measured grid "
                            "(shape/voxel/world bounding box)")
        return result

    # Declaration vs measurement.
    mismatches = []
    if decl["declaration_specific"] and decl["declared_template"]:
        if decl["declared_template"] not in measured_templates:
            mismatches.append(
                f"declared template {decl['declared_template']} but measured "
                f"{measured_templates}")
    if decl_res["declared_voxel_mm"] is not None:
        if not np.allclose(geo["voxel_size_mm"],
                           [decl_res["declared_voxel_mm"]] * 3, atol=1e-4):
            mismatches.append(
                f"declared voxel size {decl_res['declared_voxel_mm']} mm but "
                f"measured {geo['voxel_size_mm']}")
    result["declaration_mismatches"] = mismatches

    if mismatches:
        result["status"] = "requires_transform"
        result["reason"] = "; ".join(mismatches)
        result["usable_without_transform_as"] = measured_templates
        return result

    if provenance == "derived" and derived_from is not None:
        result["status"] = "validated_transformed"
        result["derived_from"] = str(derived_from)
        result["transform"] = transform
        result["reason"] = (f"proven derivation from {derived_from.name}: "
                            f"{transform}")
        return result

    result["status"] = "validated_native"
    result["reason"] = ("measured grid matches a trusted reference and the "
                        "declaration agrees")
    return result


# --------------------------------------------------------------------------
# Surface descriptors: mesh and density, never "MNI volume"
# --------------------------------------------------------------------------
def surface_descriptor(path: Path, kind: str) -> dict:
    """Record mesh / density for a surface file.

    A CIFTI dense file may be cortex-only (surface) or a grayordinate file that
    also carries volume structures. Both are recorded explicitly; neither is
    ever described as an MNI volume.
    """
    name = path.name
    if kind in ("cifti-dlabel", "cifti-dscalar"):
        img = nib.load(path)
        ax1 = img.header.get_axis(1)
        structures = []
        for sname, slc, bm in ax1.iter_structures():
            nvert = int(list(bm.nvertices.values())[0]) if bm.nvertices else None
            structures.append({
                "structure": sname,
                "mesh_vertices": nvert,
                "rows": int(len(np.arange(*slc.indices(len(ax1))))),
                "is_volume_structure": nvert is None,
            })
        mesh_vertices = sorted({s["mesh_vertices"] for s in structures
                                if s["mesh_vertices"]})
        volume_structures = [s["structure"] for s in structures
                             if s["is_volume_structure"]]
        if mesh_vertices == [FSLR32K_VERTICES]:
            mesh, density = "fsLR (fs_LR)", "32k"
        else:
            mesh = "unknown surface mesh"
            density = ",".join(str(v) for v in mesh_vertices) or "unknown"
        space = f"{mesh} {density}"
        if volume_structures:
            space += " + subcortical volume (grayordinate)"
        return {
            "space": space,
            "mesh": mesh,
            "density": density,
            "vertices_per_hemisphere": mesh_vertices[0] if mesh_vertices else None,
            "structures": structures,
            "has_volume_data": bool(volume_structures),
            "volume_structures": volume_structures,
            "n_volume_structures": len(volume_structures),
            "is_volume": False,
        }
    if kind == "freesurfer-annot":
        labels, _, _ = read_annot(str(path))
        nvert = int(labels.shape[0])
        if nvert == FSAVERAGE_VERTICES:
            mesh, density = "fsaverage", "164k"
        else:
            mesh, density = "freesurfer surface (non-fsaverage)", str(nvert)
        return {
            "space": f"{mesh} {density}",
            "mesh": mesh,
            "density": density,
            "vertices_per_hemisphere": nvert,
            "freesurfer_version": "5.3 (per upstream release README)",
            "has_volume_data": False,
            "volume_structures": [],
            "n_volume_structures": 0,
            "is_volume": False,
        }
    return {"space": "unknown surface", "mesh": "unknown", "density": "unknown",
            "has_volume_data": False, "volume_structures": [],
            "n_volume_structures": 0, "is_volume": False}


# --------------------------------------------------------------------------
# Per-format validators
# --------------------------------------------------------------------------
def validate_nifti(path: Path, expect_labels: int | None, mask_img,
                   atlas: str, rep: Report, role: str) -> dict:
    img = nib.load(path)
    data = np.asarray(img.dataobj)
    squeezed = data.squeeze() if data.ndim > 3 else data
    hdr = img.header
    uniq = np.unique(squeezed[np.isfinite(squeezed)]) if squeezed.size else np.array([])
    int_ok = is_integer_valued(squeezed.astype(np.float64))
    info = {
        "shape": list(data.shape),
        "squeezed_shape": list(squeezed.shape),
        "dtype": str(data.dtype),
        "n_unique_labels": int(uniq.size),
        "label_min": float(uniq.min()) if uniq.size else None,
        "label_max": float(uniq.max()) if uniq.size else None,
        "all_labels_integer": int_ok,
        "has_nan": bool(np.isnan(squeezed.astype(np.float64)).any()),
    }

    if not int_ok:
        rep.fail(atlas, f"nifti_integer_labels[{role}]",
                 f"{path.name} labels are not integer valued")
    else:
        rep.ok(atlas, f"nifti_integer_labels[{role}]",
               f"{path.name} labels are integer valued")

    if info["has_nan"]:
        rep.fail(atlas, f"nifti_nan[{role}]", f"{path.name} contains NaN")

    if expect_labels is not None:
        expected = set(range(0, expect_labels + 1))
        present = set(int(v) for v in uniq)
        missing = sorted(expected - present)
        extra = sorted(present - expected)
        info["expected_label_set"] = [0, expect_labels]
        info["missing_labels"] = missing[:20]
        info["unexpected_labels"] = extra[:20]
        if missing or extra:
            rep.fail(atlas, f"nifti_label_set[{role}]",
                     f"{path.name} label set differs from 0..{expect_labels}: "
                     f"missing={missing[:5]} unexpected={extra[:5]}")
        else:
            rep.ok(atlas, f"nifti_label_set[{role}]",
                   f"{path.name} contains exactly labels 0..{expect_labels}")

    if mask_img is not None and squeezed.ndim == 3:
        try:
            target = nib.Nifti1Image(
                np.zeros(squeezed.shape, dtype=np.uint8), img.affine)
            m = resample_from_to(mask_img, target, order=0)
            mdata = np.asarray(m.dataobj).astype(bool)
            labelled = squeezed > 0
            info["mask_coverage_of_labels"] = float(
                (labelled & mdata).sum() / max(int(labelled.sum()), 1)
            )
            info["labels_outside_mask_voxels"] = int((labelled & ~mdata).sum())
        except Exception as exc:  # noqa: BLE001
            info["mask_coverage_of_labels"] = None
            rep.warn(atlas, f"nifti_mask_coverage[{role}]",
                     f"could not compute mask coverage for {path.name}: {exc}")
    return info


def validate_dlabel(path: Path, expect_labels: int | None, atlas: str,
                    rep: Report, role: str) -> dict:
    img = nib.load(path)
    ax0 = img.header.get_axis(0)
    ax1 = img.header.get_axis(1)
    data = np.asarray(img.get_fdata()).squeeze()
    label_table = ax0.label[0] if len(ax0.label) else {}
    names = {int(k): v[0] for k, v in label_table.items()}
    structures = []
    n_rows_total = len(ax1)
    for name, slc, bm in ax1.iter_structures():
        stop = slc.stop if slc.stop is not None else n_rows_total
        nvert = int(list(bm.nvertices.values())[0]) if bm.nvertices else None
        structures.append({
            "structure": name,
            "rows": int(stop - slc.start),
            "mesh_vertices": nvert,
            "vertex_indices": int(np.asarray(bm.vertex).size),
        })
    used = sorted(int(v) for v in np.unique(data))
    info = {
        "axis0": type(ax0).__name__,
        "axis1": type(ax1).__name__,
        "n_rows": int(len(ax1)),
        "n_maps": int(len(ax0)),
        "data_shape": list(np.asarray(img.get_fdata()).shape),
        "label_table_size": len(label_table),
        "n_labels_used": len(used),
        "label_min_used": used[0] if used else None,
        "label_max_used": used[-1] if used else None,
        "structures": structures,
        "label_names_sample": {str(k): names[k] for k in sorted(names)[:3]},
        "has_zero_label": bool(0 in used),
    }
    if type(ax0).__name__ != "LabelAxis":
        rep.fail(atlas, f"cifti_axis[{role}]",
                 f"{path.name} axis 0 is {type(ax0).__name__}, expected LabelAxis")
    else:
        rep.ok(atlas, f"cifti_axis[{role}]",
               f"{path.name} axis 0 is LabelAxis with {len(label_table)} entries")

    cortex = [s for s in structures if "CORTEX" in s["structure"]]
    if not cortex:
        rep.fail(atlas, f"cifti_structures[{role}]",
                 f"{path.name} has no cortical brain models")
    else:
        bad = [s for s in cortex if s["mesh_vertices"] != FSLR32K_VERTICES]
        if bad:
            rep.fail(atlas, f"cifti_mesh[{role}]",
                     f"{path.name} cortical mesh is not fsLR32k: {bad}")
        else:
            rep.ok(atlas, f"cifti_mesh[{role}]",
                   f"{path.name} uses fsLR32k meshes "
                   f"({FSLR32K_VERTICES} vertices per hemisphere)")

    if expect_labels is not None:
        expected = set(range(0, expect_labels + 1))
        table_keys = set(names)
        if table_keys != expected:
            rep.fail(atlas, f"cifti_label_table[{role}]",
                     f"{path.name} label table keys differ from 0..{expect_labels}: "
                     f"missing={sorted(expected - table_keys)[:5]} "
                     f"unexpected={sorted(table_keys - expected)[:5]}")
        else:
            rep.ok(atlas, f"cifti_label_table[{role}]",
                   f"{path.name} label table covers exactly 0..{expect_labels}")
    return info


def validate_dscalar(path: Path, atlas: str, rep: Report, role: str) -> dict:
    img = nib.load(path)
    ax0 = img.header.get_axis(0)
    ax1 = img.header.get_axis(1)
    data = np.asarray(img.get_fdata())
    info = {
        "axis0": type(ax0).__name__,
        "axis1": type(ax1).__name__,
        "n_rows": int(len(ax1)),
        "n_maps": int(len(ax0)),
        "data_shape": list(data.shape),
        "value_min": float(np.nanmin(data)) if data.size else None,
        "value_max": float(np.nanmax(data)) if data.size else None,
    }
    if type(ax1).__name__ != "BrainModelAxis":
        rep.fail(atlas, f"dscalar_axis[{role}]",
                 f"{path.name} axis 1 is {type(ax1).__name__}, expected BrainModelAxis")
    else:
        rep.ok(atlas, f"dscalar_axis[{role}]",
               f"{path.name} axis 1 is BrainModelAxis with {len(ax1)} rows")
    return info


def validate_annot(path: Path, atlas: str, rep: Report, role: str) -> dict:
    labels, ctab, names = read_annot(str(path))
    decoded = [n.decode() if isinstance(n, bytes) else n for n in names]
    used = sorted(int(v) for v in np.unique(labels))
    info = {
        "n_vertices": int(labels.shape[0]),
        "n_names": len(decoded),
        "colour_table_shape": list(ctab.shape),
        "n_labels_used": len(used),
        "label_min": used[0] if used else None,
        "label_max": used[-1] if used else None,
        "names_sample": decoded[:3],
    }
    if labels.shape[0] != FSAVERAGE_VERTICES:
        rep.warn(atlas, f"annot_vertices[{role}]",
                 f"{path.name} has {labels.shape[0]} vertices, "
                 f"fsaverage (FreeSurfer 5.3) expects {FSAVERAGE_VERTICES}")
    else:
        rep.ok(atlas, f"annot_vertices[{role}]",
               f"{path.name} matches the fsaverage vertex count "
               f"({FSAVERAGE_VERTICES})")
    return info


def parse_freeview_lut(path: Path) -> list[dict]:
    """Parse a CBIG freeview lookup table: index, name, R, G, B, A."""
    out = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 6:
            continue
        try:
            idx = int(parts[0])
        except ValueError:
            continue
        out.append({
            "index": idx,
            "name": parts[1],
            "rgb": [int(parts[2]), int(parts[3]), int(parts[4])],
            "alpha": int(parts[5]),
        })
    return out


def parse_dlabel_names(path: Path) -> dict[int, str]:
    img = nib.load(path)
    ax0 = img.header.get_axis(0)
    table = ax0.label[0] if len(ax0.label) else {}
    return {int(k): v[0] for k, v in table.items()}


def parse_dlabel_hemispheres(path: Path) -> dict[str, np.ndarray]:
    """Return per-hemisphere vertex-indexed label arrays for a fsLR32k dlabel."""
    img = nib.load(path)
    data = np.asarray(img.get_fdata()).squeeze().astype(int)
    ax1 = img.header.get_axis(1)
    out: dict[str, np.ndarray] = {}
    for name, slc, bm in ax1.iter_structures():
        nvert = int(list(bm.nvertices.values())[0])
        arr = np.zeros(nvert, dtype=int)
        arr[np.asarray(bm.vertex)] = data[slc]
        out[name] = arr
    return out


CORTEX_STRUCTURES = ("CIFTI_STRUCTURE_CORTEX_LEFT",
                     "CIFTI_STRUCTURE_CORTEX_RIGHT")


def dlabel_vertex_sets(path: Path, name_by_key: dict[int, str] | None = None,
                      structures: tuple[str, ...] = CORTEX_STRUCTURES
                      ) -> dict[str, frozenset]:
    """Vertex-index set per parcel name, over the given brain structures.

    ``name_by_key`` overrides the CIFTI label-table names, which is how the
    XCP-D Gordon redistribution is compared using its TSV ``label`` column
    rather than its ``Parcel_N`` CIFTI label table.
    """
    img = nib.load(path)
    data = np.asarray(img.get_fdata()).squeeze().astype(int)
    ax1 = img.header.get_axis(1)
    table = img.header.get_axis(0).label[0]
    names = ({int(k): v[0] for k, v in table.items()}
             if name_by_key is None else name_by_key)
    out: dict[str, set] = {}
    for sname, slc, bm in ax1.iter_structures():
        if sname not in structures:
            continue
        verts = np.asarray(bm.vertex)
        seg = data[slc]
        for lab in np.unique(seg):
            if lab == 0:
                continue
            nm = names.get(int(lab))
            out.setdefault(nm, set()).update(verts[seg == lab].tolist())
    return {k: frozenset(v) for k, v in out.items()}


def dice(a: np.ndarray, b: np.ndarray) -> float:
    s = int(a.sum()) + int(b.sum())
    return 2.0 * int((a & b).sum()) / s if s else float("nan")


def parcel_geometry_signature(path: Path) -> list:
    """Canonical, order-independent description of parcel geometry.

    For every parcel the (hemisphere, sorted vertex indices) pair is returned
    and the list is sorted, so two label schemes that only rename or reorder
    the same parcels produce identical signatures. The label index itself is
    deliberately excluded, because the released orders differ.
    """
    img = nib.load(path)
    data = np.asarray(img.get_fdata()).squeeze().astype(int)
    ax1 = img.header.get_axis(1)
    sig = []
    for name, slc, bm in ax1.iter_structures():
        verts = np.asarray(bm.vertex)
        seg = data[slc]
        for lab in np.unique(seg):
            if lab == 0:
                continue
            sel = np.sort(verts[seg == lab])
            sig.append((name, sel.tobytes()))
    return sorted(sig)


# --------------------------------------------------------------------------
# QC overlay
# --------------------------------------------------------------------------
def render_ortho(pack_root: Path, roi: Path, out_png: Path, title: str,
                 atlas: str, rep: Report) -> bool:
    bg = pack_root / SHARED / BG_NAME
    if not bg.is_file():
        rep.warn(atlas, "qc_overlay", f"missing background {bg}; overlay skipped")
        return False
    try:
        from nilearn import plotting
    except Exception as exc:  # noqa: BLE001
        rep.warn(atlas, "qc_overlay", f"nilearn unavailable ({exc}); overlay skipped")
        return False
    out_png.parent.mkdir(parents=True, exist_ok=True)
    try:
        plotting.plot_roi(
            str(roi), bg_img=str(bg), display_mode="ortho", colorbar=False,
            cmap="nipy_spectral", alpha=0.55, title=title,
            resampling_interpolation="nearest", output_file=str(out_png),
        )
    except Exception as exc:  # noqa: BLE001
        rep.warn(atlas, "qc_overlay", f"overlay failed for {roi.name}: {exc}")
        return False
    return True


# --------------------------------------------------------------------------
# Label inventory
# --------------------------------------------------------------------------
def build_cbig_labels(lut: list[dict], dlabel_names: dict[int, str],
                      glossary: dict[str, tuple], variant: str) -> list[dict]:
    rows = []
    for entry in lut:
        idx = entry["index"]
        name = entry["name"]
        tokens = name.split("_")
        # Official naming convention (CBIG Update_20190916_README):
        # <NNetworks>_<Hemisphere>_<Network>_<Component...>_<Number>
        hemisphere = tokens[1] if len(tokens) > 1 else None
        network_token = tokens[2] if len(tokens) > 2 else None
        tail = tokens[3:]
        key = name.rsplit("_", 1)[0] if tokens[-1].isdigit() else name
        join = "unmatched"
        net_full = comp_full = None
        if glossary:
            hit = glossary.get(key)
            if hit is not None:
                join = "matched"
            else:
                hit = glossary.get(key.lower())
                if hit is not None:
                    join = "matched_case_normalised"
            if hit is not None:
                net_full, comp_full = hit
        rows.append({
            "variant": variant,
            "index": idx,
            "name": name,
            "hemisphere": hemisphere,
            "network_token": network_token,
            "name_tail_tokens": tail,
            "network_full_name": net_full,
            "component_full_name": comp_full,
            "glossary_join": join,
            "rgb": entry["rgb"],
            "cifti_label_table_name": dlabel_names.get(idx),
        })
    return rows


def write_labels(atlas_dir: Path, variants: dict[str, list[dict]],
                 extra: dict, extra_cols: tuple[str, ...] = ()) -> None:
    ldir = atlas_dir / "labels"
    ldir.mkdir(parents=True, exist_ok=True)
    payload = {"provenance": extra, "variants": variants}
    (ldir / "labels.json").write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n")
    cols = ["variant", "index", "name", "hemisphere", "network_token",
            "network_full_name", "component_full_name", "glossary_join",
            "rgb", "cifti_label_table_name", *extra_cols]
    with (ldir / "labels.tsv").open("w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(cols)
        for variant_rows in variants.values():
            for r in variant_rows:
                w.writerow([
                    r.get("variant"), r.get("index"), r.get("name"),
                    r.get("hemisphere"), r.get("network_token"),
                    r.get("network_full_name"), r.get("component_full_name"),
                    r.get("glossary_join"),
                    " ".join(str(c) for c in r["rgb"]) if r.get("rgb") else "",
                    r.get("cifti_label_table_name") or "",
                    *[r.get(c) or "" for c in extra_cols],
                ])


def load_glossary(path: Path) -> dict[str, tuple]:
    """Load an official Yeo2011 glossary.

    Returns a mapping with both the verbatim key and a lower-cased key so a
    case-normalised join can be reported separately from an exact join.
    """
    if not path.is_file():
        return {}
    out: dict[str, tuple] = {}
    with path.open() as fh:
        for row in csv.DictReader(fh):
            vals = list(row.values())
            if len(vals) < 3:
                continue
            entry = (vals[1].strip(), vals[2].strip())
            out[vals[0]] = entry
            out.setdefault(vals[0].lower(), entry)
    return out


# --------------------------------------------------------------------------
# Space bookkeeping shared by the drivers
# --------------------------------------------------------------------------
def record_space(path: Path, pack_root: Path, role: str, kind: str,
                 refs: list[dict], *, derived_from: Path | None = None,
                 transform: str | None = None,
                 provenance: str = "upstream") -> dict:
    """Build a file record including the space classification."""
    rec = {
        "path": str(path.relative_to(pack_root)),
        "role": role,
        "format": kind,
        "bytes": path.stat().st_size,
        "sha256": sha256(path),
    }
    if kind == "nifti":
        rec["is_volume"] = True
        rec.update(classify_nifti(path, refs, derived_from=derived_from,
                                  transform=transform, provenance=provenance))
    elif is_surface(path):
        rec.update(surface_descriptor(path, kind))
        rec["space_status"] = "surface_asset"
    else:
        rec["is_volume"] = False
        rec["space"] = "n/a"
        rec["space_status"] = "not_applicable"
    return rec


def check_space_record(atlas: str, rec: dict, rep: Report) -> None:
    role = rec["role"]
    if rec.get("format") != "nifti":
        return
    status = rec.get("status")
    if status not in STATUSES:
        rep.fail(atlas, f"space_status[{role}]",
                 f"{rec['path']} has an invalid space status {status!r}")
        return
    if status == "blocked":
        rep.fail(atlas, f"space_status[{role}]",
                 f"{rec['path']} is blocked: {rec.get('reason')}")
        return
    tmpl = rec.get("measured_template")
    direction = rec.get("direction")
    relations = rec.get("affine_relations") or {}
    detail = (f"{Path(rec['path']).name}: {status}, measured template "
              f"{tmpl}, direction {direction} "
              f"({rec.get('storage_convention')}), affine "
              f"{relations}, header {rec.get('header_quality')}")
    if status == "requires_transform":
        rep.fail(atlas, f"space_status[{role}]",
                 f"{detail}; {rec.get('reason')}")
    else:
        rep.ok(atlas, f"space_status[{role}]", detail)
    if rec.get("header_quality") == "weak":
        rep.warn(atlas, f"space_header[{role}]",
                 f"{Path(rec['path']).name}: {rec.get('header_issues')}")


def check_surface_record(atlas: str, rec: dict, rep: Report) -> None:
    if rec.get("format") == "nifti" or rec.get("space_status") != "surface_asset":
        return
    role = rec["role"]
    if "MNI" in str(rec.get("space", "")):
        rep.fail(atlas, f"surface_not_mni[{role}]",
                 f"{rec['path']} is a surface asset but its space field says "
                 f"{rec.get('space')!r}")
    if not rec.get("mesh") or not rec.get("density"):
        rep.fail(atlas, f"surface_mesh_density[{role}]",
                 f"{rec['path']} does not record both mesh and density")
    else:
        rep.ok(atlas, f"surface_mesh_density[{role}]",
               f"{Path(rec['path']).name}: mesh {rec['mesh']}, density "
               f"{rec['density']}")


# --------------------------------------------------------------------------
# Per-atlas drivers
# --------------------------------------------------------------------------
def validate_cbig_atlas(atlas_id: str, spec: dict, pack_root: Path,
                        rep: Report, do_qc: bool, refs: list[dict]) -> dict:
    atlas_dir = pack_root / atlas_id
    src = atlas_dir / "source"
    n = spec["n_parcels"]
    result = {"id": atlas_id, "title": spec["title"], "files": [], "assets": {}}
    labels: dict[str, list[dict]] = {}
    gloss_dir = DEFAULT_DOCS / "sources" / "cbig-schaefer2018"
    dlabel_paths: dict[str, Path] = {}

    mask_img = None
    mask_path = pack_root / SHARED / MASK_NAME
    if mask_path.is_file():
        mask_img = nib.load(mask_path)

    for variant, vspec in spec["variants"].items():
        stem = vspec["stem"]
        prefix = f"{variant}_{stem}" if atlas_id.startswith("yan") else stem
        annot_prefix = f"{variant}_" if atlas_id.startswith("yan") else ""
        paths = {
            "mni_2mm": src / "mni" / f"{prefix}_FSLMNI152_2mm.nii.gz",
            "freeview_lut": src / "lut" / f"{prefix}_freeview_lut.txt",
            "fsleyes_lut": src / "lut" / f"{prefix}_fsleyes_lut.lut",
            "centroids": src / "centroids" / (
                f"{prefix}_FSLMNI152_2mm_centroids.csv" if atlas_id.startswith("yan")
                else f"{prefix}_FSLMNI152_2mm.Centroid_RAS.csv"),
            "dlabel": src / "fslr32k" / f"{prefix}.dlabel.nii",
            "dscalar": src / "fslr32k" / f"{prefix}.dscalar.nii",
            "dlabel_info": src / "fslr32k" / f"{prefix}_info.txt",
            "annot_lh": src / "fsaverage" / f"{annot_prefix}lh.{stem}.annot",
            "annot_rh": src / "fsaverage" / f"{annot_prefix}rh.{stem}.annot",
        }
        for key, p in paths.items():
            if not p.is_file():
                rep.fail(atlas_id, f"missing_file[{variant}:{key}]", str(p))

        vinfo: dict = {}
        if paths["mni_2mm"].is_file():
            vinfo["mni_2mm"] = validate_nifti(paths["mni_2mm"], n, mask_img,
                                             atlas_id, rep, f"{variant}:mni_2mm")
            rec = record_space(paths["mni_2mm"], pack_root,
                               f"{variant}:mni_2mm", "nifti", refs,
                               provenance="upstream")
            result["files"].append(rec)
            check_space_record(atlas_id, rec, rep)
            vinfo["mni_2mm"]["space"] = {
                "status": rec.get("status"),
                "measured_template": rec.get("measured_template"),
                "direction": rec.get("direction"),
                "header_quality": rec.get("header_quality"),
            }
            if do_qc:
                out = atlas_dir / "qc" / f"{variant}_mni2mm_ortho.png"
                title = (f"{spec['title']} / {variant} / "
                         f"{rec.get('measured_template')} {rec.get('direction')} "
                         f"/ {rec.get('status')}")
                if render_ortho(pack_root, paths["mni_2mm"], out, title,
                                atlas_id, rep):
                    vinfo["mni_2mm"]["qc_overlay"] = str(
                        out.relative_to(pack_root))
        if paths["dlabel"].is_file():
            dlabel_paths[variant] = paths["dlabel"]
            vinfo["dlabel"] = validate_dlabel(paths["dlabel"], n, atlas_id, rep,
                                             f"{variant}:dlabel")
            rec = record_space(paths["dlabel"], pack_root,
                               f"{variant}:dlabel", "cifti-dlabel", refs)
            result["files"].append(rec)
            check_surface_record(atlas_id, rec, rep)
        if paths["dscalar"].is_file():
            vinfo["dscalar"] = validate_dscalar(paths["dscalar"], atlas_id, rep,
                                                f"{variant}:dscalar")
            rec = record_space(paths["dscalar"], pack_root,
                               f"{variant}:dscalar", "cifti-dscalar", refs)
            result["files"].append(rec)
            check_surface_record(atlas_id, rec, rep)
        for hemi in ("lh", "rh"):
            if paths[f"annot_{hemi}"].is_file():
                vinfo[f"annot_{hemi}"] = validate_annot(
                    paths[f"annot_{hemi}"], atlas_id, rep, f"{variant}:{hemi}")
                rec = record_space(paths[f"annot_{hemi}"], pack_root,
                                   f"{variant}:annot_{hemi}",
                                   "freesurfer-annot", refs)
                result["files"].append(rec)
                check_surface_record(atlas_id, rec, rep)
        for key in ("freeview_lut", "fsleyes_lut", "centroids", "dlabel_info"):
            if paths[key].is_file():
                result["files"].append(record_space(
                    paths[key], pack_root, f"{variant}:{key}", "text", refs))
        result["assets"][variant] = vinfo

        # ---- label inventory + cross-representation consistency ----------
        if paths["freeview_lut"].is_file():
            lut = parse_freeview_lut(paths["freeview_lut"])
            if len(lut) != n:
                rep.fail(atlas_id, f"lut_rows[{variant}]",
                         f"{paths['freeview_lut'].name} has {len(lut)} rows, "
                         f"expected {n}")
            else:
                rep.ok(atlas_id, f"lut_rows[{variant}]",
                       f"{paths['freeview_lut'].name} has {n} rows")
            dnames = (parse_dlabel_names(paths["dlabel"])
                      if paths["dlabel"].is_file() else {})
            glossary = load_glossary(gloss_dir / vspec["glossary"]) \
                if vspec.get("glossary") else {}
            labels[variant] = build_cbig_labels(lut, dnames, glossary, variant)

            if dnames:
                mism = [r["index"] for r in labels[variant]
                        if r["cifti_label_table_name"] != r["name"]]
                if mism:
                    rep.fail(atlas_id, f"lut_vs_dlabel_names[{variant}]",
                             f"{len(mism)} label names differ between the LUT "
                             f"and the CIFTI label table, e.g. indices {mism[:5]}")
                else:
                    rep.ok(atlas_id, f"lut_vs_dlabel_names[{variant}]",
                           f"all {n} LUT names match the CIFTI label table")

            for hemi, tag in (("lh", "LH"), ("rh", "RH")):
                ap = paths[f"annot_{hemi}"]
                if not ap.is_file():
                    continue
                _, _, names = read_annot(str(ap))
                decoded = {n_.decode() if isinstance(n_, bytes) else n_
                           for n_ in names}
                want = {r["name"] for r in labels[variant]
                        if r["hemisphere"] == tag}
                if not want:
                    continue
                missing = sorted(want - decoded)
                if missing:
                    rep.fail(atlas_id, f"lut_vs_annot[{variant}:{hemi}]",
                             f"{len(missing)} {tag} names missing from "
                             f"{ap.name}, e.g. {missing[:3]}")
                else:
                    rep.ok(atlas_id, f"lut_vs_annot[{variant}:{hemi}]",
                           f"all {len(want)} {tag} names present in {ap.name}")

            unmatched = sum(1 for r in labels[variant]
                            if r["glossary_join"] == "unmatched")
            if vspec.get("glossary") is None:
                rep.ok(atlas_id, f"glossary_join[{variant}]",
                       "no official Yeo2011 glossary applies to this variant; "
                       "network tokens are recorded verbatim only")
            elif unmatched:
                rep.warn(atlas_id, f"glossary_join[{variant}]",
                         f"{unmatched}/{n} parcel names do not join to the "
                         f"official Yeo2011 glossary; network tokens are "
                         f"recorded verbatim and no mapping is inferred")
            else:
                rep.ok(atlas_id, f"glossary_join[{variant}]",
                       f"all {n} parcel names join to the official Yeo2011 "
                       f"glossary")

    # ---- reused project derivatives -------------------------------------
    reused = atlas_dir / "reused"
    official = None
    for cand in sorted(reused.glob("*_order_FSLMNI152_2mm.nii.gz")):
        official = cand
        rec = record_space(cand, pack_root, "reused:official_copy", "nifti",
                           refs, provenance="upstream")
        rec["duplicate_of"] = str(
            (atlas_dir / "source" / "mni" / cand.name).relative_to(pack_root))
        result["files"].append(rec)
        check_space_record(atlas_id, rec, rep)
    for cand in sorted(reused.glob("*_MNI152NLin6Asym_2mm.nii.gz")):
        rec = record_space(cand, pack_root, "reused:project_2mm", "nifti", refs,
                           derived_from=official,
                           transform="x-axis storage flip (LAS -> RAS), "
                                     "voxel-exact",
                           provenance="derived")
        result["files"].append(rec)
        check_space_record(atlas_id, rec, rep)
        if official is not None and official.is_file():
            a = np.asarray(nib.load(official).dataobj).squeeze().astype(int)
            b = np.asarray(nib.load(cand).dataobj).squeeze().astype(int)
            identical = bool(np.array_equal(a, b))
            flipped = bool(np.array_equal(a[::-1], b))
            if flipped and not identical:
                rep.ok(atlas_id, f"derivative_transform[{cand.name}]",
                       f"{cand.name} is the exact x-axis flip of "
                       f"{official.name}")
            elif identical:
                rep.ok(atlas_id, f"derivative_transform[{cand.name}]",
                       f"{cand.name} is voxel-identical to {official.name}")
            else:
                rep.fail(atlas_id, f"derivative_transform[{cand.name}]",
                         f"{cand.name} is neither identical to nor an x-flip "
                         f"of {official.name}")
    for p in sorted(reused.rglob("*")):
        if not p.is_file() or p.suffix in (".nii.gz",):
            continue
        if is_surface(p):
            kind = ("freesurfer-annot" if p.name.endswith(".annot")
                    else "cifti-dlabel" if p.name.endswith(".dlabel.nii")
                    else "cifti-dscalar" if p.name.endswith(".dscalar.nii")
                    else "surface")
            rec = record_space(p, pack_root, f"reused:{p.name}", kind, refs)
            result["files"].append(rec)
            check_surface_record(atlas_id, rec, rep)
        else:
            result["files"].append(record_space(
                p, pack_root, f"reused:{p.name}", "text", refs))

    # ---- cross-variant parcel geometry -----------------------------------
    if len(dlabel_paths) > 1:
        sigs = {v: parcel_geometry_signature(p) for v, p in dlabel_paths.items()}
        keys = sorted(sigs)
        base = sigs[keys[0]]
        geometry = {"reference_variant": keys[0], "compared": {}}
        for k in keys[1:]:
            same = sigs[k] == base
            geometry["compared"][k] = {
                "identical_parcel_geometry": same,
                "n_parcels": len(sigs[k]),
            }
            if same:
                rep.ok(atlas_id, f"variant_parcel_geometry[{k}]",
                       f"{k} and {keys[0]} cover identical vertex sets; they "
                       f"differ only in parcel naming / ordering, as documented "
                       f"by the upstream release")
            else:
                rep.warn(atlas_id, f"variant_parcel_geometry[{k}]",
                         f"{k} and {keys[0]} do not cover identical vertex sets; "
                         f"upstream states the ROIs are the same, so inspect "
                         f"before relying on cross-variant equivalence")
        result["variant_parcel_geometry"] = geometry

    # ---- homotopic correspondence ---------------------------------------
    homotopic = {}
    for variant, p in dlabel_paths.items():
        hemis = parse_dlabel_hemispheres(p)
        left = hemis.get("CIFTI_STRUCTURE_CORTEX_LEFT")
        right = hemis.get("CIFTI_STRUCTURE_CORTEX_RIGHT")
        if left is None or right is None:
            continue
        half = n // 2
        ds = np.array([dice(left == k, right == k + half)
                       for k in range(1, half + 1)])
        homotopic[variant] = {
            "pairing": f"L1..L{half} <-> R{half + 1}..R{n}",
            "mean_dice": float(np.nanmean(ds)),
            "median_dice": float(np.nanmedian(ds)),
            "min_dice": float(np.nanmin(ds)),
            "max_dice": float(np.nanmax(ds)),
        }
    if homotopic:
        result["homotopic_dice_fsLR32k"] = homotopic
        if spec["homotopic"]:
            for variant, h in homotopic.items():
                if h["mean_dice"] >= 0.7:
                    rep.ok(atlas_id, f"homotopic_correspondence[{variant}]",
                           f"mean Dice {h['mean_dice']:.3f} for {h['pairing']} "
                           f"(fsLR32k symmetric vertex correspondence)")
                else:
                    rep.fail(atlas_id, f"homotopic_correspondence[{variant}]",
                             f"mean Dice {h['mean_dice']:.3f} is too low for a "
                             f"parcellation released as homotopic")
        else:
            for variant, h in homotopic.items():
                rep.ok(atlas_id, f"homotopic_control[{variant}]",
                       f"mean Dice {h['mean_dice']:.3f} for {h['pairing']}; "
                       f"this parcellation is not released as homotopic, so a "
                       f"low value is expected and is recorded as a control")

    write_labels(atlas_dir, labels, {
        "lut_source": "CBIG freeview lookup table (official release)",
        "name_convention": ("<NNetworks>_<Hemisphere>_<Network>_<Component...>"
                            "_<Number> per CBIG Update_20190916_README.md"),
        "hemisphere_source": "token 2 of the official parcel name",
        "network_token_source": "token 3 of the official parcel name",
        "glossary_source": ("ThomasYeoLab/CBIG Yeo2011 split-component glossary "
                            "(official); no mapping is inferred when the join "
                            "does not match"),
        "cifti_label_table_source": "label table inside the official .dlabel.nii",
    })
    return result


# --------------------------------------------------------------------------
# Native BALSA fsLR32k assets
# --------------------------------------------------------------------------
BALSA_NATIVE = {
    "glasser-hcpmmp1-360": {
        "file": ("Q1-Q6_RelatedParcellation210."
                 "CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii"),
        "expected_rows": 59412,
        "expected_label_table": 361,
        "expected_used_min": 1,
        "expected_used_max": 360,
        "expected_table_name": "#1 dilated",
        "upstream_file": ("Q1-Q6_RelatedParcellation210."
                          "CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii"),
        "balsa_study": "RVVG (Glasser et al. 2016, A multi-modal parcellation "
                       "of human cerebral cortex)",
    },
    "gordon-333": {
        "file": "Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii",
        "expected_rows": 91282,
        "expected_label_table": 353,
        "expected_used_min": 0,
        "expected_used_max": 352,
        "expected_table_name": "333Cort+SubCort",
        "upstream_file": "Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii",
        "balsa_study": "BALSA database (Gordon333_FreesurferSubcortical)",
    },
}


def _compare_one(native: Path, xcpd: Path,
                 name_by_key: dict[int, str] | None) -> dict:
    native_sets = dlabel_vertex_sets(native)
    xcpd_sets = dlabel_vertex_sets(xcpd, name_by_key=name_by_key)
    only_native = sorted(set(native_sets) - set(xcpd_sets))
    only_xcpd = sorted(set(xcpd_sets) - set(native_sets))
    common = sorted(set(native_sets) & set(xcpd_sets))
    identical = [k for k in common if native_sets[k] == xcpd_sets[k]]
    dices = []
    for k in common:
        a, b = native_sets[k], xcpd_sets[k]
        s = len(a) + len(b)
        dices.append(2 * len(a & b) / s if s else 0.0)
    arr = np.array(dices) if dices else np.array([0.0])
    union_native = set().union(*native_sets.values()) if native_sets else set()
    union_xcpd = set().union(*xcpd_sets.values()) if xcpd_sets else set()
    return {
        "naming_source": ("XCP-D atlas TSV `label` column"
                          if name_by_key is not None
                          else "XCP-D CIFTI label table"),
        "n_native_parcels": len(native_sets),
        "n_xcpd_parcels": len(xcpd_sets),
        "name_sets_equal": not only_native and not only_xcpd,
        "names_only_in_native": only_native,
        "names_only_in_xcpd": only_xcpd,
        "n_common_names": len(common),
        "n_identical_vertex_sets": len(identical),
        "n_differing_vertex_sets": len(common) - len(identical),
        "dice_mean": float(arr.mean()),
        "dice_median": float(np.median(arr)),
        "dice_min": float(arr.min()),
        "dice_max": float(arr.max()),
        "cortical_vertex_union_equal": union_native == union_xcpd,
        "n_cortical_vertices_native": len(union_native),
        "n_cortical_vertices_xcpd": len(union_xcpd),
    }


def compare_with_xcpd(atlas_id: str, native: Path, xcpd: Path,
                      xcpd_name_by_key: dict[int, str] | None,
                      rep: Report) -> dict:
    """Compare a native BALSA dlabel with the XCP-D redistribution.

    Two naming sources are tried, because the XCP-D CIFTI label table and the
    XCP-D TSV ``label`` column use different conventions (for Gordon the CIFTI
    table is ``Parcel_N`` while the TSV is ``L_Default_1``; for Glasser the
    CIFTI table is ``R_V1_ROI`` while the TSV is ``Right_V1``). The comparison
    with the larger common-name count is reported as the primary result and
    both are kept.
    """
    candidates = [_compare_one(native, xcpd, None)]
    if xcpd_name_by_key is not None:
        candidates.append(_compare_one(native, xcpd, xcpd_name_by_key))
    best = max(candidates, key=lambda c: (c["n_common_names"],
                                          c["n_identical_vertex_sets"]))
    result = dict(best)
    result["native_path"] = native.name
    result["xcpd_path"] = xcpd.name
    result["all_naming_sources_tried"] = [
        {k: c[k] for k in ("naming_source", "n_common_names",
                           "n_identical_vertex_sets", "dice_mean")}
        for c in candidates
    ]
    if (result["name_sets_equal"]
            and result["n_common_names"] > 0
            and result["n_identical_vertex_sets"] == result["n_common_names"]):
        rep.ok(atlas_id, "balsa_native_vs_xcpd",
               f"native BALSA and XCP-D describe the same "
               f"{result['n_common_names']} cortical parcels "
               f"(naming: {result['naming_source']}): identical vertex sets "
               f"for every name")
        result["verdict"] = "same_parcels_verified"
    else:
        rep.ok(atlas_id, "balsa_native_vs_xcpd",
               f"native BALSA and XCP-D are NOT the same parcellation "
               f"(naming: {result['naming_source']}): "
               f"{len(result['names_only_in_native'])} names only in native, "
               f"{len(result['names_only_in_xcpd'])} only in XCP-D, "
               f"{result['n_identical_vertex_sets']}/"
               f"{result['n_common_names']} common names with identical "
               f"vertex sets (Dice mean {result['dice_mean']:.4f})")
        result["verdict"] = "different_parcellation_variants"
    return result


def validate_balsa_native(atlas_id: str, spec: dict, pack_root: Path,
                          rep: Report, refs: list[dict], result: dict) -> dict:
    """Validate the native BALSA fsLR32k dense label and compare it."""
    cfg = BALSA_NATIVE.get(atlas_id)
    if cfg is None:
        return {}
    native = pack_root / atlas_id / "source" / "balsa-fslr32k" / cfg["file"]
    if not native.is_file():
        return {}
    info = validate_dlabel(native, None, atlas_id, rep, "balsa_native_fslr32k")
    rec = record_space(native, pack_root, "balsa_native_fslr32k",
                       "cifti-dlabel", refs)
    result["files"].append(rec)
    check_surface_record(atlas_id, rec, rep)

    rows = info["n_rows"]
    table = info["label_table_size"]
    used_min = info["label_min_used"]
    used_max = info["label_max_used"]
    if rows != cfg["expected_rows"]:
        rep.fail(atlas_id, "balsa_native_rows",
                 f"{native.name} has {rows} rows, expected "
                 f"{cfg['expected_rows']}")
    else:
        rep.ok(atlas_id, "balsa_native_rows",
               f"{native.name} has the expected {rows} rows")
    if table != cfg["expected_label_table"]:
        rep.fail(atlas_id, "balsa_native_label_table",
                 f"{native.name} label table has {table} entries, expected "
                 f"{cfg['expected_label_table']}")
    else:
        rep.ok(atlas_id, "balsa_native_label_table",
               f"{native.name} label table has the expected {table} entries")
    if (used_min, used_max) != (cfg["expected_used_min"],
                                cfg["expected_used_max"]):
        rep.fail(atlas_id, "balsa_native_labels_used",
                 f"{native.name} uses labels {used_min}..{used_max}, expected "
                 f"{cfg['expected_used_min']}..{cfg['expected_used_max']}")
    else:
        rep.ok(atlas_id, "balsa_native_labels_used",
               f"{native.name} uses labels {used_min}..{used_max}")

    table_names = []
    try:
        ax0 = nib.load(native).header.get_axis(0)
        table_names = [str(x) for x in (ax0.name or [])]
    except Exception:  # noqa: BLE001
        table_names = []
    if cfg["expected_table_name"] not in table_names:
        rep.fail(atlas_id, "balsa_native_table_name",
                 f"{native.name} label table name {table_names} does not "
                 f"contain {cfg['expected_table_name']!r}")
    else:
        rep.ok(atlas_id, "balsa_native_table_name",
               f"{native.name} label table is named "
               f"{cfg['expected_table_name']!r}")

    cortex = [s for s in info["structures"] if "CORTEX" in s["structure"]]
    expected_cortex = {"CIFTI_STRUCTURE_CORTEX_LEFT": 29696,
                       "CIFTI_STRUCTURE_CORTEX_RIGHT": 29716}
    got = {s["structure"]: s["rows"] for s in cortex}
    if got != expected_cortex:
        rep.fail(atlas_id, "balsa_native_cortex_rows",
                 f"{native.name} cortex rows {got} differ from "
                 f"{expected_cortex}")
    else:
        rep.ok(atlas_id, "balsa_native_cortex_rows",
               f"{native.name} cortex rows are 29696 L + 29716 R")

    native_info = {
        "path": rec["path"],
        "sha256": rec["sha256"],
        "rows": rows,
        "label_table_size": table,
        "labels_used_min": used_min,
        "labels_used_max": used_max,
        "label_table_name": table_names,
        "structures": info["structures"],
        "n_volume_structures": rec.get("n_volume_structures", 0),
        "has_volume_data": rec.get("has_volume_data", False),
        "upstream_file": cfg["upstream_file"],
        "balsa_study": cfg["balsa_study"],
    }

    xcpd = pack_root / atlas_id / "source" / "xcpd-fslr32k" / \
        f"tpl-fsLR_atlas-{spec['atlas_name']}_den-32k_dseg.dlabel.nii"
    comparison = None
    if xcpd.is_file():
        name_by_key = None
        tsv = pack_root / atlas_id / "source" / "xcpd-fslr32k" / \
            f"atlas-{spec['atlas_name']}_dseg.tsv"
        if tsv.is_file():
            rows_tsv = list(csv.DictReader(tsv.open(), delimiter="\t"))
            name_by_key = {int(r["index"]): r["label"] for r in rows_tsv}
        comparison = compare_with_xcpd(atlas_id, native, xcpd, name_by_key,
                                       rep)
        native_info["vs_xcpd"] = comparison

    result.setdefault("assets", {})["balsa_native_fslr32k"] = native_info
    return native_info


def write_gordon_index_map(pack_root: Path, native: Path, xcpd: Path,
                          tsv: Path, comparison: dict) -> dict | None:
    """Write a verified XCP-D index -> BALSA key map, if one can be proven.

    A mapping is only written when the XCP-D TSV ``label`` names and the native
    BALSA label-table names agree as sets *and* every name has an identical
    vertex set. Otherwise nothing is written and the mapping stays unresolved.
    """
    if comparison.get("verdict") != "same_parcels_verified":
        return None
    rows = list(csv.DictReader(tsv.open(), delimiter="\t"))
    xcpd_index_to_name = {int(r["index"]): r["label"] for r in rows}
    native_names = parse_dlabel_names(native)
    native_key_by_name = {v: k for k, v in native_names.items() if k != 0}
    entries = []
    for idx, nm in sorted(xcpd_index_to_name.items()):
        key = native_key_by_name.get(nm)
        if key is None:
            return None
        entries.append({
            "xcpd_index": idx,
            "xcpd_cifti_label": parse_dlabel_names(xcpd).get(idx),
            "name": nm,
            "balsa_key": key,
        })
    payload = {
        "generated_by": "script/validate_cortical_atlas_pack.py",
        "mapping": "XCP-D index -> native BALSA label key",
        "status": "verified",
        "verification": [
            "the XCP-D atlas TSV `label` name set equals the native BALSA "
            "cortical label-table name set",
            "every name has an identical fsLR32k vertex set in both files",
        ],
        "caveats": [
            "Index equivalence must not be assumed: XCP-D index 1 is not "
            "BALSA key 1.",
            "The XCP-D CIFTI label table uses Parcel_N names; the name "
            "correspondence comes from the XCP-D TSV `label` column, not from "
            "the CIFTI label table.",
            "The native file additionally carries subcortical/cerebellar "
            "labels that have no XCP-D counterpart.",
        ],
        "n_entries": len(entries),
        "entries": entries,
    }
    out = pack_root / "gordon-333" / "labels" / "balsa-index-map.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return {"path": str(out.relative_to(pack_root)), "n_entries": len(entries)}


def validate_xcpd_atlas(atlas_id: str, spec: dict, pack_root: Path,
                        rep: Report, do_qc: bool, refs: list[dict]) -> dict:
    atlas_dir = pack_root / atlas_id
    name = spec["atlas_name"]
    n = spec["n_parcels"]
    src = atlas_dir / "source" / "xcpd-fslr32k"
    reused = atlas_dir / "reused"
    result = {"id": atlas_id, "title": spec["title"], "files": [], "assets": {}}

    mask_img = None
    mask_path = pack_root / SHARED / MASK_NAME
    if mask_path.is_file():
        mask_img = nib.load(mask_path)

    project_name = ("Glasser360_MNI152NLin6Asym_2mm.nii.gz" if name == "Glasser"
                    else "Gordon333_MNI152NLin6Asym_2mm.nii.gz")
    paths = {
        "fslr32k_dlabel": src / f"tpl-fsLR_atlas-{name}_den-32k_dseg.dlabel.nii",
        "fslr32k_json": src / f"tpl-fsLR_atlas-{name}_dseg.json",
        "tsv": src / f"atlas-{name}_dseg.tsv",
        "mni_dseg": reused / f"tpl-MNI152NLin6Asym_atlas-{name}_res-2_dseg.nii.gz",
        "mni_dseg_tsv": reused / f"tpl-MNI152NLin6Asym_atlas-{name}_res-2_dseg.tsv",
        "mni_dseg_json": reused / f"tpl-MNI152NLin6Asym_atlas-{name}_res-2_dseg.json",
        "project_2mm": reused / project_name,
    }

    assets: dict = {}
    if paths["fslr32k_dlabel"].is_file():
        assets["fslr32k_dlabel"] = validate_dlabel(
            paths["fslr32k_dlabel"], n, atlas_id, rep, "fslr32k_dlabel")
        rec = record_space(paths["fslr32k_dlabel"], pack_root,
                           "fslr32k_dlabel", "cifti-dlabel", refs)
        result["files"].append(rec)
        check_surface_record(atlas_id, rec, rep)
    for key in ("mni_dseg", "project_2mm"):
        if paths[key].is_file():
            assets[key] = validate_nifti(paths[key], n, mask_img, atlas_id,
                                         rep, key)
            if key == "mni_dseg":
                rec = record_space(paths[key], pack_root, key, "nifti", refs,
                                   provenance="upstream")
            else:
                rec = record_space(
                    paths[key], pack_root, key, "nifti", refs,
                    derived_from=paths["mni_dseg"],
                    transform="identity (squeeze + int16 cast), voxel-exact",
                    provenance="derived")
            result["files"].append(rec)
            check_space_record(atlas_id, rec, rep)
            assets[key]["space"] = {
                "status": rec.get("status"),
                "measured_template": rec.get("measured_template"),
                "direction": rec.get("direction"),
                "header_quality": rec.get("header_quality"),
            }
            if do_qc:
                out = atlas_dir / "qc" / f"{key}_ortho.png"
                title = (f"{spec['title']} / {key} / "
                         f"{rec.get('measured_template')} {rec.get('direction')} "
                         f"/ {rec.get('status')}")
                if render_ortho(pack_root, paths[key], out, title, atlas_id, rep):
                    assets[key]["qc_overlay"] = str(out.relative_to(pack_root))

    if paths["mni_dseg"].is_file() and paths["project_2mm"].is_file():
        a = np.asarray(nib.load(paths["mni_dseg"]).dataobj).squeeze().astype(int)
        b = np.asarray(nib.load(paths["project_2mm"]).dataobj).squeeze().astype(int)
        same = bool(np.array_equal(a, b))
        assets["mni_dseg_vs_project_2mm"] = {
            "identical_voxel_arrays": same,
            "x_flipped_identical": bool(np.array_equal(a[::-1], b)),
        }
        if same:
            rep.ok(atlas_id, "project_derivative_identity",
                   "the project *_MNI152NLin6Asym_2mm derivative is voxel-wise "
                   "identical to the XCP-D res-2 dseg source")
        else:
            rep.warn(atlas_id, "project_derivative_identity",
                     "the project derivative differs from the XCP-D res-2 dseg "
                     "source; inspect before reuse")
    result["assets"] = assets

    for key in ("fslr32k_json", "tsv", "mni_dseg_tsv", "mni_dseg_json"):
        if paths[key].is_file():
            result["files"].append(record_space(
                paths[key], pack_root, key, "text", refs))
    for p in sorted(reused.rglob("*")):
        if not p.is_file() or p.suffix == ".nii.gz":
            continue
        if is_surface(p):
            kind = ("freesurfer-annot" if p.name.endswith(".annot")
                    else "cifti-dlabel" if p.name.endswith(".dlabel.nii")
                    else "cifti-dscalar" if p.name.endswith(".dscalar.nii")
                    else "surface")
            rec = record_space(p, pack_root, f"reused:{p.name}", kind, refs)
            result["files"].append(rec)
            check_surface_record(atlas_id, rec, rep)

    labels: dict[str, list[dict]] = {}
    tsv_path = paths["tsv"] if paths["tsv"].is_file() else paths["mni_dseg_tsv"]
    dlabel_names = (parse_dlabel_names(paths["fslr32k_dlabel"])
                    if paths["fslr32k_dlabel"].is_file() else {})
    if tsv_path.is_file():
        rows = list(csv.DictReader(tsv_path.open(), delimiter="\t"))
        out_rows = []
        for r in rows:
            idx = int(r["index"])
            out_rows.append({
                "variant": "default",
                "index": idx,
                "name": r.get("label") or r.get("name"),
                "hemisphere": None,
                "network_token": (r.get("community") or r.get("community_yeo")
                                  or r.get("network_label")),
                "name_tail_tokens": [],
                # Left empty on purpose: the XCP-D community columns are not
                # Yeo2011 glossary joins, so they must not be presented as such.
                "network_full_name": None,
                "component_full_name": None,
                "glossary_join": "not_applicable",
                "rgb": None,
                "cifti_label": r.get("cifti_label"),
                "cifti_label_table_name": dlabel_names.get(idx),
                "community_yeo": r.get("community_yeo"),
                "community_mesulam": r.get("community_mesulam"),
                "community_economo": r.get("community_economo"),
                "community": r.get("community"),
            })
        labels["default"] = out_rows
        if len(out_rows) != n:
            rep.fail(atlas_id, "tsv_rows",
                     f"{tsv_path.name} has {len(out_rows)} rows, expected {n}")
        else:
            rep.ok(atlas_id, "tsv_rows", f"{tsv_path.name} has {n} rows")
        if dlabel_names:
            mism = [r["index"] for r in out_rows
                    if r["cifti_label"] is not None
                    and r["cifti_label_table_name"] != r["cifti_label"]]
            if mism:
                rep.fail(atlas_id, "tsv_vs_dlabel_names",
                         f"{len(mism)} indices differ between the TSV cifti_label "
                         f"column and the CIFTI label table, e.g. {mism[:5]}")
            else:
                rep.ok(atlas_id, "tsv_vs_dlabel_names",
                       "the TSV cifti_label column matches the CIFTI label table")

    write_labels(atlas_dir, labels, {
        "tsv_source": f"XCP-D atlas-{name}_dseg.tsv (label table)",
        "name_convention": "XCP-D `label` column, verbatim",
        "hemisphere_source": None,
        "network_token_source": ("XCP-D community / community_yeo column, "
                                 "verbatim; no mapping is inferred"),
        "network_full_name_source": None,
        "component_full_name_source": None,
        "community_columns_source": ("XCP-D atlas TSV; the Yeo/Mesulam/von "
                                     "Economo assignments for Glasser are "
                                     "those XCP-D records per Paquola 2019"),
        "cifti_label_table_source": "label table inside the .dlabel.nii",
        "note": ("XCP-D parcel indices are not asserted to equal the parcel "
                 "indices of any other Gordon/Glasser distribution."),
    }, extra_cols=("community_yeo", "community_mesulam", "community_economo",
                   "community"))

    native_info = validate_balsa_native(atlas_id, spec, pack_root, rep, refs,
                                        result)
    if native_info and atlas_id == "gordon-333":
        native = pack_root / atlas_id / "source" / "balsa-fslr32k" / \
            BALSA_NATIVE[atlas_id]["file"]
        xcpd = paths["fslr32k_dlabel"]
        tsv = paths["tsv"]
        if xcpd.is_file() and tsv.is_file():
            written = write_gordon_index_map(
                pack_root, native, xcpd, tsv,
                native_info.get("vs_xcpd") or {})
            if written:
                native_info["index_map"] = written
                rep.ok(atlas_id, "balsa_index_map",
                       f"verified XCP-D index -> BALSA key map written "
                       f"({written['n_entries']} entries)")
            else:
                rep.warn(atlas_id, "balsa_index_map",
                         "no verified index mapping could be proven; the "
                         "mapping remains unresolved and none was written")
    elif native_info and atlas_id == "glasser-hcpmmp1-360":
        rep.ok(atlas_id, "balsa_index_map",
               "no index mapping is asserted: the native and XCP-D Glasser "
               "files are different parcellation variants")
    return result


# --------------------------------------------------------------------------
# Trusted reference and quarantine checks
# --------------------------------------------------------------------------
def check_references(pack_root: Path, refs: list[dict], rep: Report) -> dict:
    if not refs:
        rep.fail("_shared", "trusted_references",
                 f"no reference registry at {pack_root / REFERENCE_REGISTRY}")
        return {}
    by_id = {r["id"]: r for r in refs}
    for ref in refs:
        if not ref.get("present"):
            rep.fail("_shared", f"reference_present[{ref['id']}]",
                     f"{ref['path']} is missing")
            continue
        if not ref.get("sha256_matches_registry"):
            rep.fail("_shared", f"reference_integrity[{ref['id']}]",
                     f"{ref['path']} sha256 does not match the registry")
        else:
            rep.ok("_shared", f"reference_integrity[{ref['id']}]",
                   f"{ref['path']} sha256 matches the registry "
                   f"({ref.get('integrity')})")

    # Direction-agnostic comparison sanity: the TemplateFlow NLin6Asym res-02
    # reference and the FSL MNI152 2 mm reference must share one world grid
    # even though their storage direction differs.
    tf6 = by_id.get("templateflow-MNI152NLin6Asym-res02")
    fsl = by_id.get("fsl-MNI152-2mm-brain-mask-dil")
    if tf6 and fsl and tf6.get("present") and fsl.get("present"):
        g1, g2 = tf6["measured_geometry"], fsl["measured_geometry"]
        same_grid = _grid_equal(g1, g2)
        if same_grid and g1["direction"] != g2["direction"]:
            rep.ok("_shared", "reference_world_grid_agreement",
                   f"TemplateFlow NLin6Asym res-02 ({g1['direction']}) and the "
                   f"FSL MNI152 2 mm reference ({g2['direction']}) share one "
                   f"world grid; the comparison is direction-agnostic")
        elif same_grid:
            rep.warn("_shared", "reference_world_grid_agreement",
                     "the two references share a world grid but also the same "
                     "storage direction; the direction-agnostic comparison is "
                     "not exercised")
        else:
            rep.fail("_shared", "reference_world_grid_agreement",
                     "the TemplateFlow and FSL references do not share a world "
                     "grid; the direction-agnostic comparison is unsafe")

    tf9 = by_id.get("templateflow-MNI152NLin2009cAsym-res02")
    if tf6 and tf9 and tf6.get("present") and tf9.get("present"):
        if _grid_equal(tf6["measured_geometry"], tf9["measured_geometry"]):
            rep.fail("_shared", "reference_discrimination",
                     "the two TemplateFlow references are indistinguishable by "
                     "grid; template assignment would be ambiguous")
        else:
            rep.ok("_shared", "reference_discrimination",
                   "the NLin6Asym and NLin2009cAsym res-02 references are "
                   "distinguishable by shape and world bounding box")
    return {r["id"]: r.get("measured_geometry") for r in refs if r.get("present")}


def check_quarantine(pack_root: Path, refs: list[dict], rep: Report,
                     do_qc: bool) -> list[dict]:
    qdir = pack_root / QUARANTINE_DIR
    out: list[dict] = []
    if not qdir.is_dir():
        rep.ok("_quarantine", "quarantine_present",
               "no quarantine directory; nothing is quarantined")
        return out
    for sub in sorted(p for p in qdir.iterdir() if p.is_dir()):
        man = sub / "manifest.json"
        if not man.is_file():
            rep.fail("_quarantine", f"quarantine_manifest[{sub.name}]",
                     f"missing {man}")
            continue
        manifest = json.loads(man.read_text())
        prepared = pack_root / manifest["prepared_path"]
        entry = dict(manifest)
        entry["prepared_present"] = prepared.is_file()
        if not prepared.is_file():
            rep.fail("_quarantine", f"quarantine_file[{sub.name}]",
                     f"missing prepared derivative {prepared}")
            out.append(entry)
            continue
        cls = classify_nifti(prepared, refs, provenance="upstream")
        entry["classification"] = cls
        entry["classification_as_prepared_name"] = cls
        original_decl = {
            "declared_token": manifest.get("declared_template_from_path"),
            "declared_template": manifest.get("declared_template_from_path"),
            "declaration_specific": True,
            "source": "declaration of the live source path the prepared "
                      "derivative was copied from",
        }
        cls_orig = classify_nifti(prepared, refs, provenance="upstream",
                                  declared_override=original_decl)
        entry["classification_against_original_declaration"] = cls_orig
        if cls_orig["status"] != "requires_transform":
            rep.fail("_quarantine", f"quarantine_status[{sub.name}]",
                     f"against the original declaration the prepared derivative "
                     f"is {cls_orig['status']}, expected requires_transform")
        else:
            rep.ok("_quarantine", f"quarantine_status[{sub.name}]",
                   f"against the original declaration "
                   f"({original_decl['declared_template']}): "
                   f"{cls_orig['status']} - {cls_orig['reason']}")
        if cls["status"] != "validated_native":
            rep.fail("_quarantine", f"quarantine_prepared_status[{sub.name}]",
                     f"the prepared name still does not validate cleanly: "
                     f"{cls['status']} - {cls.get('reason')}")
        else:
            rep.ok("_quarantine", f"quarantine_prepared_status[{sub.name}]",
                   f"under its prepared name the derivative is "
                   f"{cls['status']} on "
                   f"{cls.get('measured_template')} ({cls.get('direction')})")
        if sha256(prepared) != manifest.get("prepared_sha256"):
            rep.fail("_quarantine", f"quarantine_integrity[{sub.name}]",
                     "prepared derivative sha256 does not match its manifest")
        else:
            rep.ok("_quarantine", f"quarantine_integrity[{sub.name}]",
                   "prepared derivative sha256 matches its manifest")
        if manifest.get("prepared_sha256") != manifest.get("live_source_sha256"):
            rep.fail("_quarantine", f"quarantine_copy[{sub.name}]",
                     "the prepared derivative is not a byte-exact copy of the "
                     "live source; a rename/relocate must not change data")
        else:
            rep.ok("_quarantine", f"quarantine_copy[{sub.name}]",
                   "the prepared derivative is a byte-exact copy of the live "
                   "source (rename/relocate only)")
        if do_qc:
            outpng = sub / "qc" / "measured_grid_ortho.png"
            title = (f"{sub.name} / measured {cls.get('measured_template')} "
                     f"{cls.get('direction')} / prepared "
                     f"{cls['status']}; declared "
                     f"{original_decl['declared_template']} -> "
                     f"{cls_orig['status']}")
            if render_ortho(pack_root, prepared, outpng, title,
                            "_quarantine", rep):
                entry["qc_overlay"] = str(outpng.relative_to(pack_root))
        out.append(entry)
    return out


# --------------------------------------------------------------------------
# Orientation relationship (Schaefer official LAS vs project RAS)
# --------------------------------------------------------------------------
def check_orientation_relationship(pack_root: Path, rep: Report) -> None:
    for parcels, atlas_id in ((200, "schaefer2018-200"),
                              (400, "schaefer2018-400")):
        stem = f"Schaefer2018_{parcels}Parcels_7Networks"
        official = pack_root / atlas_id / "reused" / f"{stem}_order_FSLMNI152_2mm.nii.gz"
        project = pack_root / atlas_id / "reused" / f"{stem}_MNI152NLin6Asym_2mm.nii.gz"
        if not (official.is_file() and project.is_file()):
            continue
        ia, ib = nib.load(official), nib.load(project)
        a = np.asarray(ia.dataobj).squeeze().astype(int)
        b = np.asarray(ib.dataobj).squeeze().astype(int)
        info = {
            "official_axcodes": "".join(nib.aff2axcodes(ia.affine)),
            "project_axcodes": "".join(nib.aff2axcodes(ib.affine)),
            "identical_voxel_arrays": bool(np.array_equal(a, b)),
            "x_flipped_identical": bool(np.array_equal(a[::-1], b)),
        }
        if info["x_flipped_identical"] and not info["identical_voxel_arrays"]:
            rep.ok(atlas_id, "orientation_relationship",
                   "the official CBIG FSLMNI152 volume (LAS storage) and the "
                   "project MNI152NLin6Asym derivative (RAS storage) hold the "
                   "same world-space parcellation: the arrays are identical "
                   "after an x-axis flip, so a naive array comparison fails")
        elif info["identical_voxel_arrays"]:
            rep.ok(atlas_id, "orientation_relationship",
                   "the official and project volumes are voxel-wise identical")
        else:
            rep.fail(atlas_id, "orientation_relationship",
                     "the official and project volumes are neither identical nor "
                     "x-flip equivalent; they must not be treated as the same grid")


# --------------------------------------------------------------------------
# Read-only live atlas space audit
# --------------------------------------------------------------------------
def audit_live_atlases(root: Path, refs: list[dict]) -> dict:
    rows = []
    for p in sorted(root.rglob("*.nii*")):
        if p.name.endswith(".nii") or p.name.endswith(".nii.gz"):
            try:
                cls = classify_nifti(p, refs, provenance="upstream")
            except Exception as exc:  # noqa: BLE001
                cls = {"status": "blocked",
                       "reason": f"{type(exc).__name__}: {exc}"}
            rows.append({
                "path": str(p.relative_to(root)),
                "status": cls.get("status"),
                "reason": cls.get("reason"),
                "declared_template": cls.get("declaration", {}).get(
                    "declared_template"),
                "declared_token": cls.get("declaration", {}).get(
                    "declared_token"),
                "declaration_specific": cls.get("declaration", {}).get(
                    "declaration_specific"),
                "measured_templates": cls.get("measured_templates"),
                "measured_template": cls.get("measured_template"),
                "affine_relations": cls.get("affine_relations"),
                "direction": cls.get("direction"),
                "storage_convention": cls.get("storage_convention"),
                "header_quality": cls.get("header_quality"),
                "header_issues": cls.get("header_issues"),
                "declaration_mismatches": cls.get("declaration_mismatches"),
                "geometry": cls.get("geometry"),
            })
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {
        "root": str(root),
        "read_only": True,
        "n_files": len(rows),
        "status_counts": counts,
        "files": rows,
    }


def write_live_audit(audit: dict, json_path: Path, md_path: Path) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(audit, indent=2, sort_keys=True) + "\n")
    lines = [
        "# Live atlas tree - read-only space audit",
        "",
        f"- root (run record, resolved at run time): `{audit['root']}`",
        "- re-run with: `--audit-live-atlases \"$LIVE_CHECKOUT/atlases\"`",
        f"- files: {audit['n_files']}",
        f"- status counts: {audit['status_counts']}",
        "",
        "Template assignment is measured, never taken from a path. A path or "
        "BIDS template entity is recorded as a declaration only.",
        "",
        "`validated_native` in this audit means *space proven*: the measured "
        "grid matches a trusted reference and the declaration agrees. It does "
        "not assert that the file is an upstream artefact - derivation is not "
        "classified in this read-only sweep.",
        "",
        "| File | Status | Declared | Measured | Direction | Header | Reason |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in audit["files"]:
        detail = (r.get("reason") or "").replace("|", "\\|")
        issues = "; ".join(r.get("header_issues") or []).replace("|", "\\|")
        lines.append(
            f"| `{r['path']}` | {r['status']} | "
            f"{r.get('declared_template') or '-'} | "
            f"{r.get('measured_template') or '-'} | "
            f"{r.get('direction') or '-'} | {r.get('header_quality') or '-'}"
            f"{' (' + issues + ')' if issues else ''} | {detail} |")
    md_path.write_text("\n".join(lines) + "\n")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pack-root", type=Path, default=DEFAULT_PACK)
    ap.add_argument("--report-json", type=Path,
                    default=DEFAULT_DOCS / "validation-report.json")
    ap.add_argument("--report-md", type=Path,
                    default=DEFAULT_DOCS / "validation-report.md")
    ap.add_argument("--atlas", action="append", default=None,
                    help="restrict to one atlas id (repeatable)")
    ap.add_argument("--no-qc", action="store_true",
                    help="skip rendering QC overlays")
    ap.add_argument("--audit-live-atlases", type=Path, default=None,
                    help="read-only space audit of another atlas tree")
    ap.add_argument("--audit-json", type=Path,
                    default=DEFAULT_DOCS / "live-atlas-space-audit.json")
    ap.add_argument("--audit-md", type=Path,
                    default=DEFAULT_DOCS / "live-atlas-space-audit.md")
    args = ap.parse_args(argv)

    pack_root = args.pack_root.resolve()
    if not pack_root.is_dir():
        print(f"pack root not found: {pack_root}", file=sys.stderr)
        return 2

    ids = args.atlas or list(ATLASES)
    unknown = [i for i in ids if i not in ATLASES]
    if unknown:
        print(f"unknown atlas id(s): {unknown}", file=sys.stderr)
        return 2

    rep = Report()
    refs = load_references(pack_root)
    ref_summary = check_references(pack_root, refs, rep)

    results = []
    for atlas_id in ids:
        spec = ATLASES[atlas_id]
        atlas_dir = pack_root / atlas_id
        if not atlas_dir.is_dir():
            rep.fail(atlas_id, "atlas_dir", f"missing directory {atlas_dir}")
            continue
        if spec["kind"] == "cbig":
            res = validate_cbig_atlas(atlas_id, spec, pack_root, rep,
                                      not args.no_qc, refs)
        else:
            res = validate_xcpd_atlas(atlas_id, spec, pack_root, rep,
                                      not args.no_qc, refs)
        results.append(res)

    if not args.atlas:
        check_orientation_relationship(pack_root, rep)

    quarantine = check_quarantine(pack_root, refs, rep, not args.no_qc)

    space_rows = []
    for res in results:
        for f in res["files"]:
            if f.get("format") == "nifti":
                space_rows.append({
                    "atlas": res["id"],
                    "path": f["path"],
                    "status": f.get("status"),
                    "measured_template": f.get("measured_template"),
                    "direction": f.get("direction"),
                    "header_quality": f.get("header_quality"),
                    "declared_template": f.get("declaration", {}).get(
                        "declared_template"),
                    "reason": f.get("reason"),
                })

    pack_bytes = 0
    pack_files = 0
    for p in pack_root.rglob("*"):
        if p.is_file():
            pack_files += 1
            pack_bytes += p.stat().st_size

    payload = {
        "generated_by": "script/validate_cortical_atlas_pack.py",
        "pack_root": str(pack_root),
        "pack_size": {
            "bytes": pack_bytes,
            "files": pack_files,
            "mebibytes": round(pack_bytes / (1024 * 1024), 1),
            "measured_by": "sum of st_size over every file under pack_root",
        },
        "qc_rendered": not args.no_qc,
        "statuses": list(STATUSES),
        "n_atlases": len(results),
        "n_checks": len(rep.checks),
        "n_fail": rep.n_fail,
        "n_warn": rep.n_warn,
        "trusted_references": ref_summary,
        "nifti_space_status": space_rows,
        "quarantine": quarantine,
        "atlases": results,
        "checks": rep.checks,
    }
    args.report_json.parent.mkdir(parents=True, exist_ok=True)
    args.report_json.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")

    lines = [
        "# Cortical atlas pack - validation report",
        "",
        f"- pack root (run record, resolved at run time): "
        f"`{payload['pack_root']}`",
        f"- pack size: {payload['pack_size']['bytes']:,} bytes "
        f"({payload['pack_size']['mebibytes']} MiB) across "
        f"{payload['pack_size']['files']} files",
        f"- atlases validated: {payload['n_atlases']}",
        f"- checks: {payload['n_checks']} "
        f"(fail {payload['n_fail']}, warn {payload['n_warn']})",
        f"- QC overlays rendered: {payload['qc_rendered']}",
        "",
        "## NIfTI space status",
        "",
        "Template assignment is measured against trusted reference images; "
        "paths and BIDS entities are declarations only.",
        "",
        "| Atlas | File | Status | Measured template | Direction | Header | "
        "Declared | Reason |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in space_rows:
        lines.append(
            f"| `{r['atlas']}` | `{Path(r['path']).name}` | **{r['status']}** | "
            f"{r.get('measured_template') or '-'} | {r.get('direction') or '-'} | "
            f"{r.get('header_quality') or '-'} | "
            f"{r.get('declared_template') or '-'} | "
            f"{(r.get('reason') or '').replace('|', chr(92) + '|')} |")
    lines += ["", "## Quarantine", ""]
    if quarantine:
        for q in quarantine:
            cls = q.get("classification", {})
            orig = q.get("classification_against_original_declaration", {})
            lines.append(
                f"- `{q['quarantine_id']}`: live source declares "
                f"`{q.get('declared_template_from_path')}`; measured "
                f"`{cls.get('measured_template')}` "
                f"({cls.get('direction')}). Against the original declaration: "
                f"**{orig.get('status')}**. Under the prepared name: "
                f"**{cls.get('status')}**. Live source "
                f"`{q.get('live_source_path')}` unmodified; prepared "
                f"`{q.get('prepared_path')}`")
    else:
        lines.append("- none")
    lines += ["", "## Per-atlas summary", "",
              "| Atlas | Files | Formats |", "|---|---|---|"]
    for res in results:
        fmts = sorted({f["format"] for f in res["files"]})
        lines.append(f"| `{res['id']}` | {len(res['files'])} | "
                     f"{', '.join(fmts)} |")
    lines += ["", "## Checks", "", "| Atlas | Check | Status | Detail |",
              "|---|---|---|---|"]
    for c in rep.checks:
        detail = c["detail"].replace("|", "\\|")
        lines.append(f"| `{c['atlas']}` | {c['check']} | {c['status']} | {detail} |")
    args.report_md.write_text("\n".join(lines) + "\n")

    if args.audit_live_atlases is not None:
        root = args.audit_live_atlases.resolve()
        audit = audit_live_atlases(root, refs)
        write_live_audit(audit, args.audit_json, args.audit_md)
        print(f"live audit: {audit['n_files']} files, "
              f"{audit['status_counts']}")

    print(f"atlases={len(results)} checks={len(rep.checks)} "
          f"fail={rep.n_fail} warn={rep.n_warn}")
    for c in rep.checks:
        if c["status"] in ("fail", "warn"):
            print(f"{c['status'].upper():4s} {c['atlas']} {c['check']}: {c['detail']}")
    return 1 if rep.n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
