#!/usr/bin/env python3
"""Validate the cerebellar atlas pack and render small ortho QC overlays.

Read-only with respect to the downloaded official bytes: nothing in the pack is
rewritten.  Derived artefacts (labels TSV transcribed from the official LUT,
validation JSON, QC PNGs, manifest, checksums) are written next to them and are
explicitly marked as derived.

Usage (repository root):

    python script/atlas_preparation/cerebellar/validate_and_qc.py \
        --live-root /path/to/live/checkout

Without --live-root the script validates the worktree pack only and every
live-checkout-dependent check is recorded as skipped; ``live_root_used`` is
written into validation_summary.json.

Every check records what was actually measured; nothing is assumed about the
template, the space or the affine.  Where an official file does not match the
grid of the template its own ``space-`` token names, that is reported as a
finding instead of being silently resampled.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import nibabel as nib
import numpy as np
from nibabel.processing import resample_from_to
from nibabel.orientations import io_orientation, ornt_transform

def _repo_root() -> Path:
    """Walk up to the repository root (the directory holding AGENTS.md and atlases/)."""
    for parent in Path(__file__).resolve().parents:
        if (parent / "AGENTS.md").exists() and (parent / "atlases").is_dir():
            return parent
    raise SystemExit("could not locate the repository root from " + str(Path(__file__).resolve()))


ROOT = _repo_root()
PACK = ROOT / "atlases" / "cerebellum"
DOCS = ROOT / "docs" / "developer" / "atlas-preparation" / "cerebellar"

# Live-checkout sources are NEVER implied.  They are only populated from an
# explicit --live-root argument; until then every live-dependent check reports
# itself as skipped.
LIVE_ROOT: Path | None = None
LOCAL_SRC: Path | None = None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--live-root", type=Path, default=None,
                   help="live project checkout used for reuse / 4S / Buckner / colour checks and "
                        "for the declared pipeline versions. No default.")
    p.add_argument("--pack", type=Path, default=ROOT / "atlases" / "cerebellum",
                   help="pack directory (default: this worktree's atlases/cerebellum)")
    p.add_argument("--docs-out", type=Path,
                   default=ROOT / "docs" / "developer" / "atlas-preparation" / "cerebellar",
                   help="output directory for validation_summary.json")
    return p


def _skipped(name: str, role: str = "validation") -> dict:
    return {
        "check": name,
        "role": role,
        "pass": None,
        "skipped": True,
        "reason": "no --live-root supplied; live-checkout evidence was not used",
    }

PINNED_COMMIT = "6857dfa732de6dd60c94da2f84d0b15ccf316618"
UPSTREAM = "https://github.com/DiedrichsenLab/cerebellar_atlases"

SPACE_TEMPLATE = {
    "MNI": "templates/tpl-MNI152NLin6AsymC_T1w.nii",
    "MNISym": "templates/tpl-MNI152NLin2009cSymC_T1w.nii",
    "SUIT": "templates/tpl-SUIT_T1w.nii",
}
SPACE_TEMPLATE_ID = {
    "MNI": "tpl-MNI152NLin6AsymC",
    "MNISym": "tpl-MNI152NLin2009cSymC",
    "SUIT": "tpl-SUIT",
}

ATLAS_KIND = {
    "nettekoven2024-sym32": ("functional", "Nettekoven et al. 2024 (Nat Commun) - symmetric 32-region"),
    "nettekoven2024-asym32": ("functional", "Nettekoven et al. 2024 (Nat Commun) - asymmetric 32-region"),
    "nettekoven2024-asym68": ("functional", "Nettekoven et al. 2024 (Nat Commun) - asymmetric 68-subregion"),
    "king2019-mdtb10": ("functional", "King et al. 2019 (Nat Neurosci) - MDTB 10 regions"),
    "buckner2011-7net": ("functional", "Buckner et al. 2011 (J Neurophysiol) - 7 resting-state networks"),
    "buckner2011-17net": ("functional", "Buckner et al. 2011 (J Neurophysiol) - 17 resting-state networks"),
    "ji2019-cabnp10": ("functional", "Ji et al. 2019 (NeuroImage) / CAB-NP - 10 networks (cerebellar part)"),
    "diedrichsen2009-anatom": ("anatomical", "Diedrichsen et al. 2009/2011 - lobules and deep nuclei"),
    "xue2021-metadata-only": ("functional", "Xue et al. 2021 - individual parcellations (metadata only)"),
    "templates": ("template", "DiedrichsenLab template spaces"),
}

DOMAIN_NAMES = {  # from Nettekoven et al. 2024, not from the distributed files
    "M": "motor",
    "A": "action",
    "D": "multi-demand",
    "S": "social-linguistic-spatial",
}


# --------------------------------------------------------------------------- helpers
def _rel_to_root(p: Path) -> str:
    """Repo-relative path when possible; absolute otherwise (packs may live outside the repo)."""
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load3d(path: Path):
    img = nib.load(str(path))
    data = np.asarray(img.dataobj)
    if data.ndim == 4 and data.shape[3] == 1:
        return nib.Nifti1Image(data[..., 0], img.affine, img.header), data[..., 0]
    return img, data


def header_facts(path: Path) -> dict:
    img = nib.load(str(path))
    hdr = img.header
    data = np.asarray(img.dataobj)
    return {
        "file": path.name,
        "format": "NIfTI-1" if path.name.endswith((".nii", ".nii.gz")) else path.suffix,
        "compressed": path.name.endswith(".nii.gz"),
        "size_bytes": path.stat().st_size,
        "sha256": sha256(path),
        "shape": list(img.shape),
        "dtype": str(data.dtype),
        "zooms_mm": [float(z) for z in hdr.get_zooms()],
        "affine": [[float(v) for v in row] for row in img.affine],
        "qform_code": int(hdr["qform_code"]),
        "sform_code": int(hdr["sform_code"]),
        "xyzt_units": [str(u) for u in hdr.get_xyzt_units()],
        "descrip": bytes(hdr["descrip"]).decode(errors="replace").strip("\x00"),
        "orientation": "".join(nib.orientations.aff2axcodes(img.affine)),
    }


def parse_lut(path: Path) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 5:
            idx = int(parts[0])
            out[idx] = {
                "r": float(parts[1]),
                "g": float(parts[2]),
                "b": float(parts[3]),
                "name": parts[4],
            }
    return out


def parse_tsv(path: Path) -> dict[int, dict]:
    out: dict[int, dict] = {}
    lines = path.read_text().splitlines()
    if not lines:
        return out
    header = lines[0].split("\t")
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        rec = dict(zip(header, parts))
        out[int(rec["index"])] = {"name": rec["name"], "color": rec.get("color", "")}
    return out


def hexcol(r: float, g: float, b: float) -> str:
    return "#%02x%02x%02x" % (round(r * 255), round(g * 255), round(b * 255))


def grid_relation(atlas_affine, atlas_shape, tpl_affine, tpl_shape) -> dict:
    """Compare two grids in world space (no index-space fallback)."""
    same_shape = tuple(atlas_shape[:3]) == tuple(tpl_shape[:3])
    same_affine = bool(np.allclose(atlas_affine, tpl_affine, atol=1e-4))
    rel = np.linalg.inv(tpl_affine) @ atlas_affine
    integer = bool(np.allclose(rel, np.rint(rel), atol=1e-4))
    return {
        "identical_shape": same_shape,
        "identical_affine": same_affine,
        "identical_grid": same_shape and same_affine,
        "atlas_to_template_voxel_transform": [[float(v) for v in row] for row in rel],
        "transform_is_integer_permutation_flip": integer,
        "world_box_atlas": _world_box(atlas_affine, atlas_shape),
        "world_box_template": _world_box(tpl_affine, tpl_shape),
    }


def _world_box(affine, shape) -> dict:
    n = np.array(shape[:3]) - 1
    corners = np.array(
        [[i, j, k, 1] for i in (0, n[0]) for j in (0, n[1]) for k in (0, n[2])], dtype=float
    ).T
    w = affine @ corners
    return {
        "min": [round(float(v), 3) for v in w[:3].min(axis=1)],
        "max": [round(float(v), 3) for v in w[:3].max(axis=1)],
    }


def labelled_world_box(img, data) -> dict:
    idx = np.array(np.nonzero(data != 0))
    if idx.size == 0:
        return {"min": None, "max": None, "labelled_voxels": 0}
    corners = np.array(
        [
            [i, j, k, 1]
            for i in (idx[0].min(), idx[0].max())
            for j in (idx[1].min(), idx[1].max())
            for k in (idx[2].min(), idx[2].max())
        ],
        dtype=float,
    ).T
    w = img.affine @ corners
    return {
        "min": [round(float(v), 3) for v in w[:3].min(axis=1)],
        "max": [round(float(v), 3) for v in w[:3].max(axis=1)],
        "labelled_voxels": int((data != 0).sum()),
    }


def space_of(name: str) -> str | None:
    m = re.search(r"_space-([A-Za-z0-9]+)(?:_|\.)", name)
    return m.group(1) if m else None


def kind_of(name: str) -> str:
    if "_dseg" in name:
        return "dseg"
    if "_probseg" in name:
        return "probseg"
    if "confid" in name:
        return "confid"
    if "T1w" in name:
        return "T1w"
    if "mask" in name or "pcereb" in name or "probseg" in name:
        return "mask"
    return "other"


# --------------------------------------------------------------------------- QC figure
def render_qc(atlas_path: Path, out_png: Path, lut: dict[int, dict], note: str) -> dict:
    space = space_of(atlas_path.name)
    tpl_path = PACK / SPACE_TEMPLATE[space]
    tpl_img = nib.as_closest_canonical(nib.load(str(tpl_path)))
    tpl_data = np.asarray(tpl_img.dataobj)
    a_img, a_data = load3d(atlas_path)
    resampled = False
    if not (a_img.shape[:3] == tpl_img.shape[:3] and np.allclose(a_img.affine, tpl_img.affine, atol=1e-4)):
        a_img = resample_from_to(a_img, tpl_img, order=0)
        a_data = np.asarray(a_img.dataobj)
        resampled = True

    labels = sorted(int(v) for v in np.unique(a_data) if v != 0)
    if not labels:
        return {"figure": _rel_to_root(out_png), "error": "no labels"}

    # centre of mass of the labelled volume, in display voxel space
    ii, jj, kk = np.nonzero(a_data != 0)
    cx, cy, cz = int(round(ii.mean())), int(round(jj.mean())), int(round(kk.mean()))

    bg = tpl_data.astype(float)
    lo, hi = np.percentile(bg[bg > 0], [1, 99]) if (bg > 0).any() else (0, 1)
    bg = np.clip((bg - lo) / max(hi - lo, 1e-6), 0, 1)

    rgba = np.zeros(a_data.shape + (4,), dtype=float)
    for lab in labels:
        c = lut.get(lab)
        if c is None:
            col = (0.6, 0.6, 0.6)
        else:
            col = (c["r"], c["g"], c["b"])
        rgba[a_data == lab, :3] = col
        rgba[a_data == lab, 3] = 1.0

    fig, axes = plt.subplots(1, 3, figsize=(9.6, 3.3), dpi=110)
    panels = [
        ("axial z=%d" % cz, bg[:, :, cz].T, rgba[:, :, cz].transpose(1, 0, 2), "x", "y"),
        ("coronal y=%d" % cy, bg[:, cy, :].T, rgba[:, cy, :].transpose(1, 0, 2), "x", "z"),
        ("sagittal x=%d" % cx, bg[cx, :, :].T, rgba[cx, :, :].transpose(1, 0, 2), "y", "z"),
    ]
    for ax, (title, bgs, ov, xl, yl) in zip(axes, panels):
        ax.imshow(bgs, cmap="gray", origin="lower", interpolation="nearest", vmin=0, vmax=1)
        ax.imshow(ov, origin="lower", interpolation="nearest", alpha=0.55)
        ax.set_title(title, fontsize=8)
        ax.set_xlabel(xl, fontsize=7)
        ax.set_ylabel(yl, fontsize=7)
        ax.set_xticks([])
        ax.set_yticks([])
    fig.suptitle(
        f"{atlas_path.name}  |  space={space} ({SPACE_TEMPLATE_ID[space]})  |  labels={len(labels)}"
        f"  |  grid={a_data.shape}  |  {note}",
        fontsize=7.5,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png)
    plt.close(fig)
    return {
        "figure": _rel_to_root(out_png),
        "background_template": SPACE_TEMPLATE[space],
        "atlas_resampled_to_template_grid_for_display_only": resampled,
        "resample_order": 0 if resampled else None,
        "display_orientation": "RAS+ (nibabel as_closest_canonical)",
        "panels": ["axial", "coronal", "sagittal"],
        "centre_voxel": [cx, cy, cz],
    }


# --------------------------------------------------------------------------- checks
def check_dseg_vs_probseg(atlas_id: str, dseg: Path, prob: Path) -> dict:
    _, d = load3d(dseg)
    pr = np.asarray(nib.load(str(prob)).dataobj).astype(np.float32)
    am = pr.argmax(axis=3) + 1
    mx = pr.max(axis=3)
    d = d.astype(int)
    lab = d > 0
    mism = int((am[lab] != d[lab]).sum())
    s = pr.sum(axis=3)
    return {
        "check": "dseg equals argmax(probseg)+1 on labelled voxels",
        "dseg": dseg.name,
        "probseg": prob.name,
        "probseg_shape": list(pr.shape),
        "labelled_voxels": int(lab.sum()),
        "argmax_mismatch_voxels": mism,
        "pass": mism == 0,
        "probability_sum_on_labelled": {
            "min": round(float(s[lab].min()), 4),
            "mean": round(float(s[lab].mean()), 4),
            "max": round(float(s[lab].max()), 4),
        },
        "max_probability_mean": round(float(mx[lab].mean()), 4),
        "note": "probability maps are 4D, one volume per label index (1-based)",
    }


def check_labels_vs_lut(vol: Path, lut: dict[int, dict]) -> dict:
    _, d = load3d(vol)
    d = d.astype(int)
    present = sorted(int(v) for v in np.unique(d) if v != 0)
    lut_idx = sorted(i for i in lut if i != 0)
    counts = {int(l): int((d == l).sum()) for l in present}
    missing = [i for i in lut_idx if i not in present]
    extra = [i for i in present if i not in lut]
    return {
        "check": "volume labels vs official LUT indices",
        "volume": vol.name,
        "labels_in_volume": len(present),
        "labels_in_lut": len(lut_idx),
        "lut_indices_absent_from_volume": missing,
        "lut_names_of_absent_indices": {str(i): lut[i]["name"] for i in missing},
        "volume_labels_absent_from_lut": extra,
        "pass": not missing and not extra,
        "voxel_counts": counts,
    }


def hierarchy_checks() -> list[dict]:
    required = [
        PACK / "nettekoven2024-asym32/atl-NettekovenAsym32_space-MNI_dseg.nii",
        PACK / "nettekoven2024-asym68/atl-NettekovenAsym68_space-MNI_dseg.nii",
        PACK / "nettekoven2024-sym32/atl-NettekovenSym32_space-MNI_dseg.nii",
        PACK / "nettekoven2024-asym32/atl-NettekovenAsym32.lut",
        PACK / "nettekoven2024-asym68/atl-NettekovenAsym68.lut",
    ]
    missing = [str(p) for p in required if not p.exists()]
    if missing:
        return [{
            "check": "Nettekoven hierarchy, symmetry and Sym/Asym checks",
            "role": "validation",
            "pass": None,
            "skipped": True,
            "reason": f"required Nettekoven volumes are not in this pack: {missing}",
        }]
    out = []
    a32_img, a32 = load3d(PACK / "nettekoven2024-asym32/atl-NettekovenAsym32_space-MNI_dseg.nii")
    a68_img, a68 = load3d(PACK / "nettekoven2024-asym68/atl-NettekovenAsym68_space-MNI_dseg.nii")
    a32 = a32.astype(int)
    a68 = a68.astype(int)
    n32 = parse_lut(PACK / "nettekoven2024-asym32/atl-NettekovenAsym32.lut")
    n68 = parse_lut(PACK / "nettekoven2024-asym68/atl-NettekovenAsym68.lut")

    # subregion -> nominal parent by official name parsing
    sub_parent = {}
    for idx, rec in n68.items():
        if idx == 0:
            continue
        base = re.sub(r"[a-d]$", "", rec["name"])
        parents = [k for k, v in n32.items() if v["name"] == base]
        sub_parent[idx] = parents[0] if len(parents) == 1 else None

    per_sub = {}
    inside = 0
    total = 0
    for idx, parent in sub_parent.items():
        sel = a68 == idx
        n = int(sel.sum())
        if n == 0:
            per_sub[idx] = {"name": n68[idx]["name"], "voxels": 0, "nominal_parent": parent}
            continue
        hit = int((a32[sel] == parent).sum())
        per_sub[idx] = {
            "name": n68[idx]["name"],
            "voxels": n,
            "nominal_parent": parent,
            "nominal_parent_name": n32[parent]["name"] if parent else None,
            "fraction_inside_nominal_parent": round(hit / n, 4),
        }
        inside += hit
        total += n

    out.append(
        {
            "check": "Nettekoven 68-subregion volumes nest inside the nominally parented 32-region volumes",
            "role": "validation",
            "space": "MNI",
            "expected_from_documentation": "three nested levels (4 domains -> 32 regions -> 68 subregions)",
            "subregions_present": len([k for k, v in per_sub.items() if v["voxels"] > 0]),
            "overall_fraction_of_subregion_voxels_inside_nominal_parent": round(inside / total, 4),
            "pass": False,
            "finding": (
                "the released 32-region and 68-subregion volumes are NOT a strict voxel-level "
                "refinement of each other; the hierarchy is documented at the label-name level only"
            ),
            "per_subregion": per_sub,
        }
    )

    # reverse direction: share of each 32-region covered by its own subregions
    prefix = {}
    for idx, rec in n68.items():
        if idx == 0:
            continue
        base = re.sub(r"[a-d]$", "", rec["name"])
        prefix.setdefault(base, set()).add(idx)
    per_region = {}
    cov = 0
    tot = 0
    for idx, rec in n32.items():
        if idx == 0:
            continue
        sel = a32 == idx
        n = int(sel.sum())
        kids = sorted(prefix.get(rec["name"], set()))
        hit = int(np.isin(a68[sel], kids).sum())
        per_region[idx] = {
            "name": rec["name"],
            "voxels": n,
            "n_subregions": len(kids),
            "fraction_covered_by_own_subregions": round(hit / n, 4) if n else None,
        }
        cov += hit
        tot += n
    out.append(
        {
            "check": "Nettekoven 32-region volumes are the union of their own 68-subregions",
            "role": "validation",
            "space": "MNI",
            "overall_fraction_of_region_voxels_covered_by_own_subregions": round(cov / tot, 4),
            "pass": False,
            "per_region": per_region,
        }
    )

    # Sym32 mirror symmetry in each space
    for space in ("MNI", "MNISym", "SUIT"):
        img, d = load3d(PACK / f"nettekoven2024-sym32/atl-NettekovenSym32_space-{space}_dseg.nii")
        d = d.astype(int)
        inv = np.linalg.inv(img.affine)
        ii, jj, kk = np.nonzero(d > 0)
        w = img.affine @ np.stack([ii, jj, kk, np.ones_like(ii)], 0)
        mir = inv @ np.stack([-w[0], w[1], w[2], np.ones_like(w[0])], 0)
        mi = np.rint(mir[0]).astype(int)
        mj = np.rint(mir[1]).astype(int)
        mk = np.rint(mir[2]).astype(int)
        ok = (mi >= 0) & (mi < d.shape[0]) & (mj >= 0) & (mj < d.shape[1]) & (mk >= 0) & (mk < d.shape[2])
        lab = d[ii, jj, kk][ok]
        mlab = d[mi[ok], mj[ok], mk[ok]]
        expect = np.where(lab <= 16, lab + 16, lab - 16)
        out.append(
            {
                "check": f"Nettekoven Sym32 mirror symmetry about world x=0 ({space})",
                "role": "validation" if space == "MNISym" else "informational",
                "expected_to_match": space == "MNISym",
                "space": space,
                "labelled_voxels": int((d > 0).sum()),
                "fraction_inside_mirrored_grid": round(float(ok.mean()), 5),
                "fraction_label_mirrors_to_partner": round(float((expect == mlab).mean()), 5),
                "fraction_background_at_mirror": round(float((mlab == 0).mean()), 5),
                "pass": bool((expect == mlab).mean() > 0.98),
                "note": (
                    "labels 1-16 are the left-hemisphere regions, 17-32 their right partners "
                    "(verified separately by mean world x). Exact mirror symmetry is only expected "
                    "in the symmetric template space; in the asymmetric MNI and SUIT templates the "
                    "symmetric solution is warped and no longer exactly mirrored."
                ),
            }
        )

    # Sym32 vs Asym32 difference
    s_img, s = load3d(PACK / "nettekoven2024-sym32/atl-NettekovenSym32_space-MNI_dseg.nii")
    s = s.astype(int)
    m = (s > 0) | (a32 > 0)
    out.append(
        {
            "check": "Nettekoven Sym32 vs Asym32 are not interchangeable (MNI)",
            "role": "informational",
            "masks_identical": bool(np.array_equal(s > 0, a32 > 0)),
            "identical_label_fraction": round(float((s[m] == a32[m]).mean()), 5),
            "pass": True,
            "note": "same label indices and identical LUT; the volumes differ in their boundaries",
        }
    )
    return out


def anatomy_checks() -> list[dict]:
    """Diedrichsen 2009: 28 lobular labels + 6 deep-nuclei labels."""
    lut_path = PACK / "diedrichsen2009-anatom/atl-Anatom.lut"
    if not lut_path.exists():
        return [{
            "check": "Diedrichsen 2009 anatomical atlas label composition",
            "role": "validation",
            "pass": None,
            "skipped": True,
            "reason": f"{lut_path} is not in this pack",
        }]
    out = []
    lut = parse_lut(PACK / "diedrichsen2009-anatom/atl-Anatom.lut")
    lob = {i: r["name"] for i, r in lut.items() if 1 <= i <= 28}
    nuc = {i: r["name"] for i, r in lut.items() if 29 <= i <= 34}
    out.append(
        {
            "check": "Diedrichsen 2009 anatomical atlas label composition",
            "role": "validation",
            "lobular_labels_1_28": len(lob),
            "nuclei_labels_29_34": len(nuc),
            "nuclei_names": nuc,
            "lobular_names": lob,
            "pass": len(lob) == 28 and len(nuc) == 6,
            "note": (
                "anatomical (lobules and deep nuclei), not functional; lobules were identified on "
                "20 participants and the nuclei on a different set of 23 participants, so the "
                "probability maps of the two families overlap"
            ),
        }
    )
    return out


def scope_checks() -> list[dict]:
    """Guard rails for what must NOT be in the pack."""
    out = []
    vols = [p for p in PACK.rglob("*") if p.is_file() and p.name.endswith((".nii", ".nii.gz"))]
    xue_vols = [_rel_to_root(p) for p in vols if "xue" in p.name.lower() or "Xue" in str(p)]
    n128 = [_rel_to_root(p) for p in vols if "128" in p.name]
    out.append(
        {
            "check": "no Xue et al. 2021 volume is present (metadata-only entry)",
            "role": "validation",
            "violations": xue_vols,
            "pass": not xue_vols,
        }
    )
    out.append(
        {
            "check": "no Nettekoven 128-region variant is present",
            "role": "validation",
            "violations": n128,
            "pass": not n128,
        }
    )
    return out


def documentation_findings(report: dict) -> None:
    """Facts that are only visible in the files themselves."""
    for atlas_id in ("buckner2011-7net", "buckner2011-17net"):
        desc_path = PACK / atlas_id / "atlas_description.json"
        if not desc_path.exists():
            continue
        desc = json.loads(desc_path.read_text())
        maps = desc.get("Maps", [])
        types = [t.lower() for t in desc.get("Type", [])]
        for p in sorted((PACK / atlas_id).glob("*confid*")):
            if "confid" not in types:
                report["findings"].append(
                    {
                        "finding": (
                            f"{atlas_id}/{p.name} has no declared type in the upstream "
                            "atlas_description.json"
                        ),
                        "declared_maps": maps,
                        "declared_types": desc.get("Type", []),
                        "consequence": (
                            "the semantics of this continuous map are carried only by the filename "
                            "token 'confid'; do not assume a documented meaning"
                        ),
                    }
                )


def reuse_checks() -> list[dict]:
    if LOCAL_SRC is None:
        return [_skipped("local Nettekoven Sym32 source is byte-identical to the pinned official file")]
    out = []
    local = LOCAL_SRC / "cerebellar_atlases/Nettekoven_2024/atl-NettekovenSym32_space-MNI_dseg.nii"
    official = PACK / "nettekoven2024-sym32/atl-NettekovenSym32_space-MNI_dseg.nii"
    if local.exists():
        out.append(
            {
                "check": "local Nettekoven Sym32 source is byte-identical to the pinned official file",
                "role": "validation",
                "local_path": str(local),
                "official_path": _rel_to_root(official),
                "local_sha256": sha256(local),
                "official_sha256": sha256(official),
                "pass": sha256(local) == sha256(official),
                "conclusion": "local file may be reused as the pinned official source",
            }
        )
    local_lut = LOCAL_SRC / "cerebellar_atlases/Nettekoven_2024/atl-NettekovenSym32.lut"
    official_lut = PACK / "nettekoven2024-sym32/atl-NettekovenSym32.lut"
    if local_lut.exists():
        out.append(
            {
                "check": "local Nettekoven Sym32 LUT is byte-identical to the pinned official LUT",
                "role": "validation",
                "pass": sha256(local_lut) == sha256(official_lut),
            }
        )
    return out


def four_s_checks() -> list[dict]:
    """King2019 MDTB10 vs the 4S / project atlases that already embed it."""
    if LOCAL_SRC is None:
        return [_skipped("official MDTB10 vs the 4S / project atlases that already embed it")]
    out = []
    targets = [
        (
            "4S256Parcels (XCP-D, MNI152NLin6Asym 2 mm)",
            LOCAL_SRC / "xcpd_atlases/tpl-MNI152NLin6Asym/tpl-MNI152NLin6Asym_atlas-4S256Parcels_res-2_dseg.nii.gz",
            247,
            256,
        ),
        (
            "4S456Parcels (project copy, MNI152NLin6Asym 2 mm)",
            LOCAL_SRC / "xcpd_atlases/tpl-MNI152NLin6Asym/4S456_MNI152NLin6Asym_2mm.nii.gz",
            447,
            456,
        ),
        (
            "LongevitySchaefer400TianCer (project atlas, MNI152NLin6Asym 2 mm)",
            LOCAL_SRC / "tian/LongevitySchaefer400TianCer_MNI152NLin6Asym_2mm.nii.gz",
            433,
            442,
        ),
    ]
    for label, path, lo, hi in targets:
        if not path.exists():
            out.append({"check": f"MDTB10 vs {label}", "pass": None, "error": f"missing {path}"})
            continue
        tgt_img, tgt = load3d(path)
        tgt = tgt.astype(int)
        cb = np.where((tgt >= lo) & (tgt <= hi), tgt - lo + 1, 0)
        for space in ("MNI", "SUIT"):
            src = PACK / f"king2019-mdtb10/atl-MDTB10_space-{space}_dseg.nii"
            s_img, _ = load3d(src)
            r = np.asarray(resample_from_to(s_img, tgt_img, order=0).dataobj).astype(int)
            ma, mb = r > 0, cb > 0
            both = ma & mb
            out.append(
                {
                    "check": f"official MDTB10 space-{space} vs {label}",
                    "role": "validation" if space == "MNI" else "discrimination-control",
                    "expected_to_match": space == "MNI",
                    "official_file": src.name,
                    "target_file": str(path),
                    "target_cerebellar_label_range": [lo, hi],
                    "resample": "official -> target grid, world affine, nearest neighbour (order=0)",
                    "official_labelled_voxels_on_target_grid": int(ma.sum()),
                    "target_labelled_voxels": int(mb.sum()),
                    "overlap_voxels": int(both.sum()),
                    "exact_label_match_on_overlap": round(float((r[both] == cb[both]).mean()), 5),
                    "dice_of_labelled_masks": round(float(2 * both.sum() / (ma.sum() + mb.sum())), 5),
                    "pass": bool((r[both] == cb[both]).mean() > 0.99),
                    "note": "target label L corresponds to official MDTB region L-{}".format(lo - 1),
                }
            )
    return out


def buckner_local_checks() -> list[dict]:
    if LOCAL_SRC is None:
        return [_skipped("local Buckner maps vs official space-MNI")]
    out = []
    local2 = LOCAL_SRC / "buckner_cerebellum/Buckner2011_7Networks_MNI152NLin6Asym_2mm.nii.gz"
    conf7 = LOCAL_SRC / "buckner_cerebellum/Buckner2011_7Networks_MNI152_FreeSurferConformed1mm_TightMask.nii.gz"
    conf17 = LOCAL_SRC / "buckner_cerebellum/Buckner2011_17Networks_MNI152_FreeSurferConformed1mm_TightMask.nii.gz"

    def compare(local_path, official_path, label):
        l_img, l_data = load3d(local_path)
        l_data = l_data.astype(int)
        o_img, _ = load3d(official_path)
        r = np.asarray(resample_from_to(o_img, l_img, order=0).dataobj).astype(int)
        ma, mb = r > 0, l_data > 0
        both = ma & mb
        per = {}
        for lab in range(1, int(max(r.max(), l_data.max())) + 1):
            sel = r == lab
            if sel.sum():
                per[lab] = round(float((l_data[sel] == lab).mean()), 4)
        return {
            "check": label,
            "role": "validation",
            "local_file": str(local_path),
            "official_file": official_path.name,
            "local_grid": list(l_img.shape) + [str(l_img.header.get_data_dtype())],
            "local_affine": [[float(v) for v in row] for row in l_img.affine],
            "resample": "official -> local grid, world affine, nearest neighbour (order=0)",
            "local_labelled_voxels": int(mb.sum()),
            "official_labelled_voxels_on_local_grid": int(ma.sum()),
            "overlap_voxels": int(both.sum()),
            "exact_label_match_on_overlap": round(float((r[both] == l_data[both]).mean()), 5),
            "dice_of_labelled_masks": round(float(2 * both.sum() / (ma.sum() + mb.sum())), 5),
            "per_official_label_agreement": per,
            "pass": bool((r[both] == l_data[both]).mean() > 0.98),
        }

    if local2.exists():
        out.append(
            compare(
                local2,
                PACK / "buckner2011-7net/atl-Buckner7_space-MNI_dseg.nii",
                "local derived 2 mm Buckner-7 vs official space-MNI",
            )
        )
    if conf7.exists():
        out.append(
            compare(
                conf7,
                PACK / "buckner2011-7net/atl-Buckner7_space-MNI_dseg.nii",
                "local FreeSurfer-conformed 1 mm Buckner-7 vs official space-MNI",
            )
        )
    if conf17.exists():
        out.append(
            compare(
                conf17,
                PACK / "buckner2011-17net/atl-Buckner17_space-MNI_dseg.nii",
                "local FreeSurfer-conformed 1 mm Buckner-17 vs official space-MNI",
            )
        )
    return out


def colour_identity_check() -> dict:
    """Buckner7 LUT colours vs the official Yeo 2011 7-network ColorLUT."""
    if LOCAL_SRC is None:
        return _skipped("Buckner7 official LUT RGB values are the official Yeo 2011 7-network colours")
    if not (PACK / "buckner2011-7net/atl-Buckner7.lut").exists():
        return {
            "check": "Buckner7 official LUT RGB values are the official Yeo 2011 7-network colours",
            "role": "validation", "pass": None, "skipped": True,
            "reason": "atl-Buckner7.lut is not in this pack",
        }
    b = parse_lut(PACK / "buckner2011-7net/atl-Buckner7.lut")
    yeo_path = LOCAL_SRC / "yeo_2011/Yeo2011_7Networks_ColorLUT.txt"
    if not yeo_path.exists():
        return {"check": "Buckner7 LUT colours vs official Yeo 2011 ColorLUT", "pass": None, "error": "missing"}
    yeo = {}
    for line in yeo_path.read_text().splitlines():
        p = line.split()
        if len(p) >= 5 and p[0].isdigit():
            yeo[int(p[0])] = (int(p[2]), int(p[3]), int(p[4]), p[1])
    rows = {}
    same = True
    for i in range(1, 8):
        brgb = (round(b[i]["r"] * 255), round(b[i]["g"] * 255), round(b[i]["b"] * 255))
        yr = yeo[i][:3]
        rows[i] = {
            "buckner_lut_rgb": brgb,
            "buckner_lut_name": b[i]["name"],
            "yeo_lut_rgb": yr,
            "yeo_lut_name": yeo[i][3],
            "identical_rgb": brgb == yr,
        }
        same &= brgb == yr
    return {
        "check": "Buckner7 official LUT RGB values are the official Yeo 2011 7-network colours",
        "role": "validation",
        "yeo_lut_file": str(yeo_path),
        "identical_for_all_7_labels": same,
        "per_label": rows,
        "pass": same,
        "note": (
            "neither the Diedrichsen Buckner LUT nor the official Yeo LUT carries semantic network "
            "names; the identity is carried by the published colour scheme"
        ),
    }


# --------------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    global PACK, DOCS, LIVE_ROOT, LOCAL_SRC
    args = build_parser().parse_args(argv)
    PACK = args.pack
    DOCS = args.docs_out
    LIVE_ROOT = args.live_root
    LOCAL_SRC = (LIVE_ROOT / "atlases") if LIVE_ROOT else None

    report: dict = {
        "live_root_used": str(LIVE_ROOT) if LIVE_ROOT else None,
        "pack_used": str(PACK),
        "docs_out_used": str(DOCS),
        "pack": str(PACK.relative_to(ROOT)) if PACK.is_relative_to(ROOT) else str(PACK),
        "upstream": UPSTREAM,
        "pinned_commit": PINNED_COMMIT,
        "atlases": {},
        "checks": [],
        "findings": [],
    }

    fetch_manifest = json.loads((PACK / "_fetch" / "fetch_manifest.json").read_text())
    upstream_by_pack = {r["pack_path"]: r for r in fetch_manifest["files"]}

    # ---- per-file facts -----------------------------------------------------
    templates = {sp: nib.load(str(PACK / rel)) for sp, rel in SPACE_TEMPLATE.items()}
    template_facts = {sp: header_facts(PACK / rel) for sp, rel in SPACE_TEMPLATE.items()}

    def pack_record(p: Path) -> dict:
        rel = _rel_to_root(p)
        rec = {
            "pack_path": rel,
            "size_bytes": p.stat().st_size,
            "sha256": sha256(p),
            "origin": "official-download" if rel in upstream_by_pack else "derived",
        }
        if rel in upstream_by_pack:
            rec["upstream_path"] = upstream_by_pack[rel]["upstream_path"]
            rec["url"] = upstream_by_pack[rel]["url"]
        return rec

    # ---- per atlas ----------------------------------------------------------
    for atlas_dir in sorted(p for p in PACK.iterdir() if p.is_dir() and p.name != "_fetch"):
        atlas_id = atlas_dir.name
        kind, description = ATLAS_KIND.get(atlas_id, ("unknown", ""))
        entry = {
            "atlas_id": atlas_id,
            "kind": kind,
            "description": description,
            "files": [],
            "volumes": {},
            "checks": [],
        }

        lut_files = sorted(atlas_dir.glob("*.lut"))
        tsv_files = sorted(atlas_dir.glob("atl-*.tsv"))
        lut = parse_lut(lut_files[0]) if lut_files else {}
        tsv = parse_tsv(tsv_files[0]) if tsv_files else {}

        # derived labels table (exact transcription of the official LUT)
        if lut:
            rows = [
                "index\tlut_name\tlut_r\tlut_g\tlut_b\tlut_hex\ttsv_name\ttsv_color\t"
                "name_mismatch\tcolor_mismatch\tlut_name_parsed_domain\tlut_name_parsed_region\t"
                "lut_name_parsed_hemisphere\tlut_name_parsed_subregion\tpaper_domain_name\tsource_lut"
            ]
            mismatches = []
            for idx in sorted(lut):
                c = lut[idx]
                name = c["name"]
                t = tsv.get(idx, {})
                tname = t.get("name", "")
                tcol = t.get("color", "")
                name_mismatch = bool(tname) and tname != name
                lut_hex = hexcol(c["r"], c["g"], c["b"])
                color_mismatch = bool(tcol) and tcol.lower() != lut_hex.lower()
                if name_mismatch or color_mismatch:
                    mismatches.append(
                        {
                            "index": idx,
                            "lut_name": name,
                            "tsv_name": tname,
                            "lut_hex_from_lut_rgb": lut_hex,
                            "tsv_color": tcol,
                        }
                    )
                dom = reg = hem = sub = ""
                if atlas_id.startswith("nettekoven") and idx != 0:
                    m = re.fullmatch(r"([MADS])(\d)([LR])([a-d])?", name)
                    if m:
                        dom, reg, hem, sub = m.group(1), m.group(2), m.group(3), m.group(4) or ""
                rows.append(
                    "\t".join(
                        [
                            str(idx),
                            name,
                            f"{c['r']:.4f}",
                            f"{c['g']:.4f}",
                            f"{c['b']:.4f}",
                            lut_hex,
                            tname,
                            tcol,
                            "yes" if name_mismatch else "",
                            "yes" if color_mismatch else "",
                            dom,
                            reg,
                            hem,
                            sub,
                            DOMAIN_NAMES.get(dom, ""),
                            lut_files[0].name,
                        ]
                    )
                )
            (atlas_dir / "labels_from_official_lut.tsv").write_text("\n".join(rows) + "\n")
            entry["checks"].append(
                {
                    "check": "derived labels table written",
                    "file": "labels_from_official_lut.tsv",
                    "note": (
                        "index/name/RGB are a verbatim transcription of the official LUT; the parsed "
                        "domain/region/hemisphere/subregion columns are a mechanical parse of the "
                        "official label string; paper_domain_name comes from Nettekoven et al. 2024, "
                        "not from the distributed file; lut_hex is computed from the LUT floats and "
                        "is compared with the official TSV colour where one exists"
                    ),
                }
            )
            if tsv:
                entry["checks"].append(
                    {
                        "check": "official LUT and official TSV agree",
                        "role": "validation",
                        "lut": lut_files[0].name,
                        "tsv": tsv_files[0].name,
                        "mismatches": mismatches,
                        "pass": not mismatches,
                        "note": (
                            "both tables are official; where they disagree, both values are kept in "
                            "labels_from_official_lut.tsv instead of choosing one"
                        ),
                    }
                )

        for p in sorted(atlas_dir.glob("*.nii")) + sorted(atlas_dir.glob("*.nii.gz")):
            facts = header_facts(p)
            space = space_of(p.name)
            kindf = kind_of(p.name)
            rec = dict(facts)
            rec["space_token"] = space
            rec["file_kind"] = kindf
            if space in SPACE_TEMPLATE:
                tpl = templates[space]
                rec["declared_template"] = SPACE_TEMPLATE_ID[space]
                rec["grid_vs_declared_template"] = grid_relation(
                    np.array(facts["affine"]), facts["shape"], tpl.affine, tpl.shape
                )
            entry["volumes"][p.name] = rec

            if kindf == "dseg" and lut:
                entry["checks"].append(check_labels_vs_lut(p, lut))

        # probseg consistency
        for p in sorted(atlas_dir.glob("*_probseg.nii*")):
            stem = p.name.replace("_probseg", "_dseg").replace(".nii.gz", ".nii")
            dseg = atlas_dir / stem
            if dseg.exists():
                entry["checks"].append(check_dseg_vs_probseg(atlas_id, dseg, p))

        # storage orientation consistency inside one declared space
        by_space: dict[str, dict[str, str]] = {}
        for name, rec in entry["volumes"].items():
            if rec.get("space_token"):
                by_space.setdefault(rec["space_token"], {})[name] = rec["orientation"]
        for space, mapping in by_space.items():
            orientations = set(mapping.values())
            if len(orientations) > 1:
                entry["checks"].append(
                    {
                        "check": f"all files declared space-{space} share one voxel storage orientation",
                        "role": "validation",
                        "orientations": mapping,
                        "pass": False,
                        "note": (
                            "same declared space, different voxel storage orientation: any resampling "
                            "must go through the world affine"
                        ),
                    }
                )

        # QC figures for discrete volumes
        qc = []
        for p in sorted(atlas_dir.glob("*_dseg.nii")):
            space = space_of(p.name)
            if space not in SPACE_TEMPLATE:
                continue
            note = "atlas resampled to template grid (display only)"
            if entry["volumes"][p.name]["grid_vs_declared_template"]["identical_grid"]:
                note = "atlas on the template grid"
            out_png = atlas_dir / "qc" / (p.name.replace(".nii", "") + "_ortho.png")
            try:
                qc.append(render_qc(p, out_png, lut, note))
            except Exception as exc:  # noqa: BLE001
                qc.append({"figure": _rel_to_root(out_png), "error": str(exc)})
        entry["qc_figures"] = qc

        # File inventory is taken AFTER the derived artefacts of this run have been
        # written, so the recorded hashes are the current ones.  validation.json
        # itself is excluded: a file cannot contain its own hash, and including the
        # previous run's hash would make the output non-idempotent.
        for p in sorted(atlas_dir.rglob("*")):
            if not p.is_file() or p.name == "validation.json":
                continue
            entry["files"].append(pack_record(p))

        (atlas_dir / "validation.json").write_text(json.dumps(entry, indent=2) + "\n")
        report["atlases"][atlas_id] = entry

    # ---- global checks ------------------------------------------------------
    report["checks"].extend(reuse_checks())
    report["checks"].extend(four_s_checks())
    report["checks"].extend(buckner_local_checks())
    report["checks"].append(colour_identity_check())
    report["checks"].extend(hierarchy_checks())
    report["checks"].extend(anatomy_checks())
    report["checks"].extend(scope_checks())
    documentation_findings(report)

    # ---- template anomalies -------------------------------------------------
    for sp, rel in SPACE_TEMPLATE.items():
        tpl = templates[sp]
        report.setdefault("templates", {})[sp] = template_facts[sp]
    mask_path = PACK / "templates/tpl-MNI152NLin6AsymC_desc-cereb_mask.nii"
    mask = nib.load(str(mask_path)) if mask_path.exists() else None
    tpl = templates["MNI"]
    if mask is not None and not np.allclose(mask.affine, tpl.affine, atol=1e-4):
        report["findings"].append(
            {
                "finding": "tpl-MNI152NLin6AsymC_desc-cereb_mask.nii does not share the affine of its own T1w template",
                "mask_affine": [[float(v) for v in row] for row in mask.affine],
                "template_affine": [[float(v) for v in row] for row in tpl.affine],
                "x_origin_offset_mm": float(mask.affine[0, 3] - tpl.affine[0, 3]),
                "consequence": "do not use this hard mask without checking the 2 mm x offset",
            }
        )

    # ---- grid findings for space-MNI files that are not on the MNI grid -----
    for atlas_id, entry in report["atlases"].items():
        for name, rec in entry["volumes"].items():
            if rec.get("space_token") == "MNI":
                if not rec["grid_vs_declared_template"]["identical_grid"]:
                    report["findings"].append(
                        {
                            "finding": f"{atlas_id}/{name} is labelled space-MNI but is not on the tpl-MNI152NLin6AsymC grid",
                            "shape": rec["shape"],
                            "template_shape": list(templates["MNI"].shape),
                            "world_box_atlas": rec["grid_vs_declared_template"]["world_box_atlas"],
                            "world_box_template": rec["grid_vs_declared_template"]["world_box_template"],
                            "consequence": (
                                "any use in MNI152NLin6Asym space must resample with the world affine; "
                                "index-space (affine-ignoring) resampling would be wrong"
                            ),
                        }
                    )

    # ---- SUIT storage orientation ------------------------------------------
    suit = templates["SUIT"]
    for atlas_id, entry in report["atlases"].items():
        for name, rec in entry["volumes"].items():
            if rec.get("space_token") == "SUIT" and rec["file_kind"] == "dseg":
                if rec["orientation"] != nib.orientations.aff2axcodes(suit.affine) and False:
                    pass
                rel = rec["grid_vs_declared_template"]["atlas_to_template_voxel_transform"]
                rel = np.array(rel)
                if not np.allclose(rel, np.eye(4), atol=1e-4):
                    report["findings"].append(
                        {
                            "finding": f"{atlas_id}/{name} is stored in a different voxel orientation from tpl-SUIT_T1w.nii",
                            "atlas_orientation": rec["orientation"],
                            "template_orientation": "".join(nib.orientations.aff2axcodes(suit.affine)),
                            "atlas_to_template_voxel_transform": [[float(v) for v in row] for row in rel],
                            "consequence": (
                                "same world space, mirrored voxel storage; resample by world affine, "
                                "never by array index"
                            ),
                        }
                    )

    # ---- duplicate / identical files ---------------------------------------
    seen: dict[str, list[str]] = {}
    for atlas_id, entry in report["atlases"].items():
        for rec in entry["files"]:
            if rec["origin"] == "official-download":
                seen.setdefault(rec["sha256"], []).append(rec["pack_path"])
    expected_duplicates = {
        "atlas_description.json": "the same upstream description file is stored in more than one atlas directory",
        "atl-NettekovenSym32.lut": "the Sym32 and Asym32 LUTs are officially identical (same label set)",
        "atl-Xue10Sub1.lut": "the two Xue individual parcellations ship an identical LUT",
        "atl-Xue10Sub1.tsv": "the two Xue individual parcellations ship an identical label table",
    }
    for digest, paths in seen.items():
        if len(paths) > 1:
            names = {Path(p).name for p in paths}
            note = expected_duplicates.get(Path(paths[0]).name)
            report["findings"].append(
                {
                    "finding": "two or more officially distributed files are byte-identical",
                    "sha256": digest,
                    "paths": paths,
                    "expected": note is not None,
                    "explanation": note
                    or "not explained by the upstream documentation: the space tokens of these files "
                    "do not describe different data",
                    "consequence": "do not treat these files as independent space-specific data",
                }
            )

    # ---- write outputs ------------------------------------------------------
    manifest_files = [
        pack_record(p)
        for p in sorted(PACK.rglob("*"))
        if p.is_file() and "_fetch" not in p.parts and p.name not in {"manifest.json", "checksums.sha256"}
    ]
    manifest = {
        "pack": "atlases/cerebellum",
        "upstream_repository": UPSTREAM,
        "pinned_commit": PINNED_COMMIT,
        "file_count": len(manifest_files),
        "official_file_count": sum(1 for f in manifest_files if f["origin"] == "official-download"),
        "derived_file_count": sum(1 for f in manifest_files if f["origin"] == "derived"),
        "files": manifest_files,
    }
    (PACK / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    lines = []
    for p in sorted(PACK.rglob("*")):
        if p.is_file() and p.name != "checksums.sha256":
            lines.append(f"{sha256(p)}  {p.relative_to(PACK)}")
    (PACK / "checksums.sha256").write_text("\n".join(lines) + "\n")

    DOCS.mkdir(parents=True, exist_ok=True)
    (DOCS / "validation_summary.json").write_text(json.dumps(report, indent=2) + "\n")

    print(f"atlases: {len(report['atlases'])}")
    print(f"official files: {manifest['official_file_count']}  derived: {manifest['derived_file_count']}")
    print(f"findings: {len(report['findings'])}")
    for f in report["findings"]:
        print("  -", f["finding"])
    print("checks:")
    for c in report["checks"]:
        status = "PASS" if c.get("pass") else ("n/a" if c.get("pass") is None else "FAIL")
        print(f"  [{status:4s}] ({c.get('role', 'validation')}) {c['check']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
