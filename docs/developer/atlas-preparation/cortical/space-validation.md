# Template-space validation — method, results, unresolved issues

**Status: prepared metadata only. Nothing is activated; no live or app file was
edited.**

This document records how every NIfTI in the cortical pack is assigned a
template, what the assignment is based on, and what remains unresolved.

---

## 1. The rule

**A template is never taken from a path, directory name or BIDS entity.**
Those are recorded as *declarations* and are compared against the
measurement. The measurement decides.

A candidate volume is assigned a template only when all of the following hold
against a trusted reference image:

| Check | What is compared |
|---|---|
| Shape | 3-D shape after squeezing any singleton 4th dimension |
| Voxel size | `pixdim` 1–3, to 1e-4 mm |
| World extent | bounding box of the 8 voxel-grid corners in world space, to 1e-3 mm |
| Affine relation | candidate affine equals the reference affine, **or** `reference_affine @ flip_N` for a pure axis reversal |
| Header codes | `sform_code` and `qform_code`; `sform` vs `qform` agreement; non-degenerate, non-oblique affine |

The world-extent and affine-relation checks are what make the comparison
**direction-agnostic**: a LAS volume and a RAS volume on the same world grid
are recognised as the same template with different storage direction, and the
direction is recorded rather than silently normalised.

`sform_code == 0` **and** `qform_code == 0` means the placement is unknown and
the file is `blocked`, not guessed.

---

## 2. Trusted reference images

Staged under `atlases/cortical/_shared/` and registered in
`_shared/references/references.json`.

| Reference id | Image | Integrity anchor |
|---|---|---|
| `templateflow-MNI152NLin6Asym-res02` | TemplateFlow `tpl-MNI152NLin6Asym_res-02_T1w.nii.gz` | MD5 `b28139dd120e83da003d717b5ef51f42` equals the S3 ETag recorded at download |
| `templateflow-MNI152NLin2009cAsym-res02` | TemplateFlow `tpl-MNI152NLin2009cAsym_res-02_T1w.nii.gz` | MD5 `fd572b03d10cc9ead895bcc0a183542a` equals the S3 ETag recorded at download |
| `fsl-MNI152-2mm-brain-mask-dil` | project dilated MNI mask, staged in the pack | sha256 identical to `$FSLDIR/data/standard/MNI152_T1_2mm_brain_mask_dil.nii.gz` |

Measured reference grids:

| Reference | Shape | Voxel | Direction | World bbox min → max |
|---|---|---|---|---|
| TemplateFlow NLin6Asym res-02 | 91×109×91 | 2 mm | RAS | (−90, −126, −72) → (90, 90, 108) |
| TemplateFlow NLin2009cAsym res-02 | 97×115×97 | 2 mm | RAS | (−96.5, −132.5, −78.5) → (95.5, 95.5, 113.5) |
| FSL MNI152 2 mm mask | 91×109×91 | 2 mm | **LAS** | (−90, −126, −72) → (90, 90, 108) |

Two sanity checks are enforced as regressions:

* **Discrimination** — the two TemplateFlow references must differ in grid, or
  template assignment would be ambiguous.
* **World-grid agreement** — the TemplateFlow NLin6Asym reference (RAS) and
  the FSL reference (LAS) must share one world grid, with the affine relation
  resolving to a pure axis flip. This is what proves the comparison really is
  direction-agnostic rather than accidentally direction-matched.

> Note on the project's own 2009cAsym template: the live
> `atlases/tpl-MNI152NLin2009cAsym_res-02_T1w.nii.gz` is on the correct
> 97×115×97 grid and affine, but it is **not** the TemplateFlow image (int16 vs
> float64, different content, `descrip` "FreeSurfer May 13 2013"). It is
> therefore trusted for geometry only, and the TemplateFlow original is used as
> the reference.

---

## 3. Status definitions

| Status | Meaning |
|---|---|
| `validated_native` | Measured grid matches a trusted reference, the header is self-consistent, and the file is an upstream/official artefact or a byte copy of one. Usable as-is. |
| `validated_transformed` | Measured grid matches a trusted reference **and** the file is a project-derived artefact whose derivation from a `validated_native` file is proven voxel-exact (identity or axis flip). |
| `requires_transform` | Geometry is proven, but it does not match the grid the file *declares*. It cannot be used as declared without a transform or a corrected declaration. |
| `blocked` | Geometry cannot be proven: unreadable, no usable sform/qform, an affine that matches no reference and no pure flip of one, or no trusted reference for the measured grid. |

`validated_native` in the **live audit** means "space proven"; derivation is
not classified in that read-only sweep.

---

## 4. Result — the cortical pack

All **15** NIfTIs are classified. **0 `blocked`, 0 `requires_transform`.**

| Atlas | File | Status | Template | Direction |
|---|---|---|---|---|
| `schaefer2018-200` | `source/mni/…_7Networks_order_FSLMNI152_2mm.nii.gz` | `validated_native` | MNI152NLin6Asym | LAS |
| `schaefer2018-200` | `source/mni/…_17Networks_order_FSLMNI152_2mm.nii.gz` | `validated_native` | MNI152NLin6Asym | LAS |
| `schaefer2018-200` | `reused/…_order_FSLMNI152_2mm.nii.gz` | `validated_native` | MNI152NLin6Asym | LAS |
| `schaefer2018-200` | `reused/…_7Networks_MNI152NLin6Asym_2mm.nii.gz` | `validated_transformed` | MNI152NLin6Asym | RAS |
| `schaefer2018-400` | same four files | same | MNI152NLin6Asym | LAS / RAS |
| `yan2023-homotopic-400` | `source/mni/yeo7_…`, `yeo17_…`, `kong17_…` | `validated_native` ×3 | MNI152NLin6Asym | LAS |
| `glasser-hcpmmp1-360` | `reused/tpl-MNI152NLin6Asym_atlas-Glasser_res-2_dseg.nii.gz` | `validated_native` | MNI152NLin6Asym | RAS |
| `glasser-hcpmmp1-360` | `reused/Glasser360_MNI152NLin6Asym_2mm.nii.gz` | `validated_transformed` | MNI152NLin6Asym | RAS |
| `gordon-333` | `reused/tpl-MNI152NLin6Asym_atlas-Gordon_res-2_dseg.nii.gz` | `validated_native` | MNI152NLin6Asym | RAS |
| `gordon-333` | `reused/Gordon333_MNI152NLin6Asym_2mm.nii.gz` | `validated_transformed` | MNI152NLin6Asym | RAS |

Every pack NIfTI has `sform_code > 0`, `qform_code > 0`, `sform == qform`, a
non-degenerate and non-oblique affine, and `header_quality: ok`.

The four `validated_transformed` files carry a proven derivation:

* Schaefer 200/400 project derivatives — exact x-axis flip of the official
  CBIG LAS volume (LAS → RAS), voxel-exact.
* Glasser/Gordon project derivatives — voxel-identical to the XCP-D `res-2`
  `dseg` (squeeze + int16 cast only).

---

## 5. Quarantine — `LongevitySchaefer200`

| | |
|---|---|
| Live source | `atlases/xcpd_project_atlases/tpl-MNI152NLin2009cAsym/tpl-MNI152NLin2009cAsym_atlas-LongevitySchaefer200_res-02_dseg.nii.gz` |
| Declared (path / BIDS entity) | `MNI152NLin2009cAsym`, res-02 |
| Measured | **MNI152NLin6Asym**, 2 mm, **LAS**, 91×109×91 |
| Status against the original declaration | **`requires_transform`** |
| Status under the prepared name | **`validated_native`** |
| Live source modified | **no** |
| Prepared derivative | `atlases/cortical/_quarantine/longevity-schaefer200/longevitySchaefer200_measured-MNI152NLin6Asym_res-02_dseg.nii.gz` |
| Prepared derivative is | a **byte-exact copy** (rename/relocate only; no resampling, no re-save) |

The prepared name was chosen from the **measured** geometry. It does not derive
from the source path, directory or BIDS template entity.

### Independent proof of the measured geometry

None of these lines of evidence comes from the path:

1. World bounding box, shape and voxel size match the TemplateFlow
   `MNI152NLin6Asym` res-02 reference and differ from the TemplateFlow
   `MNI152NLin2009cAsym` res-02 reference (97×115×97).
2. World bounding box matches the FSL MNI152 2 mm reference, which shares the
   same world grid with the opposite storage direction.
3. Voxel array **and** affine are identical to the official CBIG
   `Schaefer2018_200Parcels_7Networks_order_FSLMNI152_2mm` volume, which CBIG
   documents as FSL MNI152.
4. Parcel name order matches the official CBIG Schaefer-200 7Networks order
   (0 mismatches after stripping the `7Networks_` prefix).

### Resolution

Use it as `MNI152NLin6Asym` res-02. **No resampling is required — only the
declaration is wrong.** The live source was not touched; correcting the live
declaration is a separate, reviewed step.

---

## 6. Result — read-only live atlas audit

`live-atlas-space-audit.{json,md}`, produced with
`--audit-live-atlases "$LIVE_CHECKOUT/atlases"`.

**87 files: 30 `validated_native`, 56 `blocked`, 1 `requires_transform`.**

The single `requires_transform` is the `LongevitySchaefer200` file above. Every
Schaefer-400 analogue is space-clean:

| Analogous file | Measured | Status |
|---|---|---|
| `schaefer_2018/Schaefer2018_400Parcels_7Networks_MNI152NLin6Asym_2mm.nii.gz` | MNI152NLin6Asym, RAS | `validated_native` |
| `schaefer_2018/Schaefer2018_400Parcels_7Networks_order_FSLMNI152_2mm.nii.gz` | MNI152NLin6Asym, LAS | `validated_native` |
| `schaefer400_7net.nii` | MNI152NLin6Asym, LAS | `validated_native` |
| `tian/LongevitySchaefer400TianCer_MNI152NLin6Asym_2mm.nii.gz` | MNI152NLin6Asym, LAS | `validated_native` (header weak) |
| `tian/LongevitySchaefer400TianCer_MNI152NLin6Asym_2mm_resampled.nii.gz` | MNI152NLin6Asym, RAS | `validated_native` |
| `tian/Schaefer2018_400Parcels_7Networks_order_Tian_Subcortex_S2_3T_MNI152NLin2009cAsym_2mm.nii.gz` | MNI152NLin2009cAsym, RAS | `validated_native` |
| `tian/Schaefer2018_400Parcels_7Networks_order_Tian_Subcortex_S2_MNI152NLin6Asym_2mm.nii.gz` | MNI152NLin6Asym, LAS | `validated_native` |
| `xcpd_project_atlases/tpl-MNI152NLin2009cAsym/…LongevitySchaefer200…` | MNI152NLin6Asym, LAS | **`requires_transform`** |

`schaefer400_7net.nii` is additionally **voxel-identical** to the official CBIG
Schaefer-400 volume, and
`LongevitySchaefer400TianCer_…_resampled.nii.gz` is the exact x-axis flip of the
LAS original — so both are proven, not assumed.

---

## 7. Unresolved space issues

### 7.1 `blocked` — no trusted reference for the measured grid (56 live files)

None of these are in the cortical pack. They are blocked because no trusted
reference image covers their grid, **not** because they are wrong.

| Count | Grid | Direction | sform/qform | Example | Reference that would resolve it |
|---|---|---|---|---|---|
| 49 | 104×123×104 @ 2 mm | RAS | 2 / 0 | `difumo256.nii`, all `seed_visualizations/*` | a trusted image on the DiFuMo 2 mm grid |
| 1 | 104×123×104 @ 3 mm | RAS | 2 / 0 | `difumo_atlases/256/3mm/maps.nii.gz` | same family at 3 mm |
| 3 | 256×256×256 @ 1 mm | LIA | 1 / 1 | `buckner_cerebellum/*FreeSurferConformed1mm*`, `yeo_2011/*` | FreeSurfer-conformed MNI152 1 mm |
| 1 | 181×217×181 @ 1 mm | RAS | 2 / 2 | `aal/AAL3v1_1mm.nii.gz` | an AAL/MNI 1 mm reference |
| 1 | 182×218×182 @ 1 mm | LAS | 3 / 3 | `hmat_2006/HMAT.nii` | FSL `MNI152_T1_1mm.nii.gz` |
| 1 | 153×103×84 @ 1 mm | LAS | 2 / 0 | `cerebellar_atlases/Nettekoven_2024/…` | a Diedrichsen-lab reference |

Adding those references is deliberately **not** done here: they are outside the
cortical pack and each would add substantial bytes to a git-ignored staging
area. Say so if they should be covered.

### 7.2 `header_quality: weak` — `qform_code == 0` (live files)

Recorded, not fixed. The sform places these files correctly, but the qform is
unknown, and on `tian/LongevitySchaefer400TianCer_MNI152NLin6Asym_2mm.nii.gz`
the stored qform is degenerate (`[[2,0,0,0],[0,2,0,0],[0,0,−2,0]]`, no
translation). Any consumer that honours qform over sform would misplace it.
Affected live files include `tian/*`, `difumo19_blocks_*`,
`hmat_2006/HMAT_MNI152NLin6Asym_2mm.nii.gz`,
`brainnetome_2016/BN_Atlas_246_MNI152NLin6Asym_2mm.nii.gz`,
`buckner_cerebellum/Buckner2011_7Networks_MNI152NLin6Asym_2mm.nii.gz`.

**No pack file has a weak header.**

### 7.3 The live 2009cAsym template is not the TemplateFlow image

`atlases/tpl-MNI152NLin2009cAsym_res-02_T1w.nii.gz` is on the correct grid and
affine but is a different image from TemplateFlow's (int16 vs float64,
different content, FreeSurfer provenance). It is trusted for **geometry only**;
the TemplateFlow original is the reference. Not changed.

---

## 8. Surface assets

Surface files are never described as MNI volumes. Each records its mesh and
density:

| Format | Recorded |
|---|---|
| `.dlabel.nii` / `.dscalar.nii` | `mesh: fsLR (fs_LR)`, `density: 32k`, `vertices_per_hemisphere: 32492`, plus the per-structure row counts |
| `.annot` | `mesh: fsaverage`, `density: 164k`, `vertices_per_hemisphere: 163842`, `freesurfer_version: 5.3 (per upstream release README)` |

The Glasser fsLR32k dense label additionally records that its 59412 rows are
29696 left + 29716 right and that label 0 is absent (medial wall excluded).

---

## 9. Regression checks

`tests/atlas_preparation/cortical/test_cortical_atlas_pack_space.py` — 29
tests. They re-derive the classification with the validator rather than
trusting the generated report, and skip when the git-ignored pack is absent.

Covered:

* reference registry integrity (sha256) and the two reference sanity checks;
* golden status / template / direction for all 15 pack NIfTIs;
* the four `validated_transformed` derivations are re-proven voxel-exact;
* no pack NIfTI is `blocked` or `requires_transform`;
* every pack NIfTI header is self-consistent (`sform_code`, `qform_code`,
  `sform == qform`, non-degenerate, non-oblique);
* every surface asset records mesh + density and never says "MNI";
* the quarantine entry is `requires_transform` against its original
  declaration, `validated_native` under its prepared name, and byte-exact
  against the live source;
* a synthetic mis-declared volume (NLin6Asym grid in a
  `tpl-MNI152NLin2009cAsym` path) is flagged `requires_transform`;
* a synthetic volume on an unknown grid is `blocked`, not guessed;
* the generated report agrees with the golden expectations and has no
  failures.

Run (see the environment block in `README.md` §0):

```bash
"$PY" -m pytest tests/atlas_preparation/cortical/ -p no:cacheprovider -q
```

---

## 10. Re-running

```bash
export CORTICAL_PACK_ROOT="$PWD"
export LIVE_CHECKOUT=/path/to/longevity
export FSLDIR=/path/to/fsl
export PY="${CORTICAL_PACK_ROOT}/.venv/bin/python"

# 1. stage trusted references + the quarantine derivative (verifies upstream MD5)
LIVE_CHECKOUT="$LIVE_CHECKOUT" FSLDIR="$FSLDIR" \
    "$PY" tmp/scripts/cortical_pack/stage_space_provenance.py

# 2. validate the pack and audit the live tree read-only
"$PY" script/validate_cortical_atlas_pack.py \
    --audit-live-atlases "$LIVE_CHECKOUT/atlases"

# 3. refresh the per-atlas manifests (they carry space status / mesh / density)
"$PY" tmp/scripts/cortical_pack/build_manifests.py
```

`references.json` records the FSL source as `$FSLDIR/data/standard/…`, and the
quarantine manifest records its live source as `$LIVE_CHECKOUT/atlases/…`, so
no user-home path is baked into the staged metadata.
