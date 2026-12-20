# Grid, orientation and space validation

Every NIfTI in `atlases/subcortical/` and every CIFTI (6 files) was checked
**numerically** against trusted reference grids. Nothing was inferred from a
filename, a directory name or a `space-` entity in a path.

**Current inventory: 79 NIfTI files** — 33 `validated_native`,
25 `validated_transformed`, 0 `requires_transform` (primary axis),
**21 `blocked`** — plus 6 CIFTI. The first grid run covered 57 NIfTI (before the
header-normalization follow-up added 21 derivatives and one `Longevity442`
source copy); the section below titled "Result — pre-follow-up run" reports that
original 57-file run verbatim, and the "Follow-up" section reports the current
totals.

Machine-readable output: [`grid-validation.json`](grid-validation.json).
Runner: `tmp/scripts/subcortical_pack/validate_grids.py` (session-only), executed
through the shared heavy helper.

## Trusted reference grids

Downloaded from TemplateFlow (the same URLs the staged 4S JSON files cite as
`SpatialReference`):

| Reference | URL | sha256 | Grid |
|---|---|---|---|
| `tpl-MNI152NLin6Asym_res-01` | `…/tpl-MNI152NLin6Asym/tpl-MNI152NLin6Asym_res-01_T1w.nii.gz` | `f675946c0a077e0682885c3d6085f10acb0dd22b2274a6cbbf04969c08a77258` | 182×218×182, 1 mm, RAS, origin (−91, −126, −72) |
| `tpl-MNI152NLin6Asym_res-02` | `…_res-02_T1w.nii.gz` | `2a814da50173599a857d96246dc057d548072bd6dffa499f75724dbad20792b1` | 91×109×91, 2 mm, RAS, origin (−90, −126, −72) |
| `tpl-MNI152NLin2009cAsym_res-01` | `…/tpl-MNI152NLin2009cAsym/tpl-MNI152NLin2009cAsym_res-01_T1w.nii.gz` | `0eccb9ade99842f6ccb88dfa7a6c9f5df7cb78637757084ec6372c85146e9b84` | 193×229×193, 1 mm, RAS, origin (−96, −132, −78) |
| `tpl-MNI152NLin2009cAsym_res-02` | `…_res-02_T1w.nii.gz` | `e7e3fbdd4ea56da4bfb0eed3aaab6cf0b689b3dee7a22cf02bad19b5cf7c4a4f` | 97×115×97, 2 mm, RAS, origin (−96.5, −132.5, −78.5) |

All four carry `qform_code = sform_code = 4` (MNI) with equal qform/sform
matrices.

## Declared project targets

| Target | Definition | Evidence |
|---|---|---|
| `fc_ec` | MNI152NLin6Asym res-02 | the project's own dilated mask `atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz` (sha256 `342d41e1…`) is 91×109×91 / 2 mm / LAS on exactly this world grid (reorientation-only match to the TemplateFlow reference) |
| `qsirecon` | MNI152NLin2009cAsym | `qsirecon/utils/atlases.py` at tag 1.2.0 sets `atlas_filter["space"] = atlas_filter.get("space") or "MNI152NLin2009cAsym"` — the space is hardcoded by default. QSIRecon resamples every atlas onto the preprocessed DWI grid, so source resolution is not preserved. |

## Classification scheme

Primary classification answers: *can a standard NIfTI reader use this file
as-is, in its own declared space?*

| Class | Meaning |
|---|---|
| `validated_native` | unambiguous header; grid matches a trusted reference exactly or after a pure storage reorientation; the file is an upstream-native product of that space |
| `validated_transformed` | same, but the file is a derivative **and the transform that produced it was verified numerically in this run** |
| `requires_transform` | header and grid are fine, but a transform is needed before use on a project target |
| `blocked` | header is ambiguous, the space cannot be verified, or a required transform is missing |

A separate **per-target status** (`native_exact`, `native_reorientation_only`,
`requires_resample`, `requires_template_to_template_transform`, `blocked`) is
recorded for both project targets, because a file can be perfectly valid in its
own space and still need work to reach a target.

## Result — pre-follow-up run (57 NIfTI files)

> Snapshot of the first grid run, kept verbatim. The current totals are 79 NIfTI
> (33 `validated_native`, 25 `validated_transformed`, 0 `requires_transform`,
> 21 `blocked`); see "Follow-up: header-normalized derivatives".

| Count | Class |
|---|---|
| 33 | `validated_native` |
| 4 | `validated_transformed` |
| 0 | `requires_transform` (primary axis; see per-target column) |
| **20** | **`blocked` (ambiguous header)** |

Header severity: 16 `ok`, 21 `minor`, **20 `ambiguous`**.

### By group

| Group | n | Class | Header | Trusted reference (match) | → `fc_ec` | → `qsirecon` |
|---|---|---|---|---|---|---|
| Tian 3T subcortex-only, 2 mm NLin6 | 4 | `validated_native` | ok | NLin6 res-02 (reoriented) | `native_reorientation_only` | `requires_template_to_template_transform` |
| Tian 3T subcortex-only, 1 mm NLin6 | 4 | `validated_native` | ok | NLin6 res-01 (reoriented) | `requires_resample` | `requires_template_to_template_transform` |
| Tian 3T subcortex-only, 2 mm 2009c | 4 | `validated_native` | ok | 2009c res-02 (exact) | `requires_template_to_template_transform` | `requires_resample` |
| **Tian 3T cortex-subcortex, NLin6** | 10 | **`blocked`** | **ambiguous** | NLin6 res-02 (reoriented, via sform) | `native_reorientation_only` | `requires_template_to_template_transform` |
| **Tian 3T cortex-subcortex, 2009c** | 10 | **`blocked`** | **ambiguous** | 2009c res-02 (exact, via sform) | `requires_template_to_template_transform` | `requires_resample` |
| XCP-D 4S res-2 (NLin6) | 2 | `validated_transformed` | ok | NLin6 res-02 (exact) | `native_exact` | `requires_template_to_template_transform` |
| AtlasPack 4S res-01 NLin6 | 2 | `validated_native` | minor | NLin6 res-01 (exact) | `requires_resample` | `requires_template_to_template_transform` |
| AtlasPack 4S res-01 2009c | 2 | `validated_native` | minor | 2009c res-01 (exact) | `requires_template_to_template_transform` | `native_exact` |
| CIT168 probabilistic (16 maps) | 16 | `validated_native` | minor | 2009c res-01 (exact) | `requires_template_to_template_transform` | `native_exact` |
| Brainnetome official 2 mm | 1 | `validated_native` | ok | NLin6 res-02 (reoriented) | `native_reorientation_only` | `requires_template_to_template_transform` |
| Brainnetome project NLin6 2 mm | 1 | `validated_transformed` | minor | NLin6 res-02 (exact) | `native_exact` | `requires_template_to_template_transform` |
| XCP-D `atlas-Tian` res-2 | 1 | `validated_transformed` | ok | NLin6 res-02 (exact) | `native_exact` | `requires_template_to_template_transform` |

## The 20 blocked files — exact evidence

All 20 are the **Tian 3T combined cortex-subcortex volumes** (Schaefer 200/400 ×
S1–S4 × both templates, plus the four live-reuse copies of the S2 files). Their
headers are internally inconsistent:

```
qform_code = 0            (unknown)
sform_code = 1            (scanner_anat — wrong code for an MNI-space volume)
qform affine != sform affine
```

Concrete example, `Schaefer2018_400Parcels_7Networks_order_Tian_Subcortex_S1_MNI152NLin6Asym_2mm.nii.gz`:

| | matrix (first three rows) |
|---|---|
| qform | `[2,0,0,0] [0,2,0,0] [0,0,-2,0]` — origin (0,0,0), x and z directions opposite to the sform |
| sform | `[-2,0,0,90] [0,2,0,-126] [0,0,2,-72]` — matches TemplateFlow NLin6 res-02 exactly |

So the **sform** grid is verified against the trusted reference, but a reader
that prefers the qform (several ITK/ANTs code paths, and anything that treats
`sform_code=1` as low-trust) would place the volume at the origin with flipped
x and z. These files therefore cannot be called validated as-is.

Required repair before any use: promote the sform into the qform
(`qform_code = sform_code = 4`) and rewrite the header. That is a file
modification, which this lane did not perform.

**The same defect exists in the project's existing 442 atlas.** Read-only
observation of
`/home/clivewong/proj/longevity/atlases/tian/LongevitySchaefer400TianCer_MNI152NLin6Asym_2mm.nii.gz`
(sha256 `2a8be78da0bcf01a56f189f1f92d7b142e8ebf98d15552149440d655ad6825b1`):
`qform_code = 0`, `sform_code = 1`, qform ≠ sform, LAS, 91×109×91 — the identical
ambiguous-header pattern. Nothing in the live checkout was modified.

**Discoverable without this document.** Each atlas directory carries a
`validation.json` with a `header_status` block listing every blocked original in
that directory (path, sha256, `qform_code`, `sform_code`, header severity,
reason) together with its normalized derivative (path, sha256, status). It is
written for `tian-3t-s1` … `tian-3t-s4` (4 / 8 / 4 / 4 blocked originals) and
`longevity442` (1), i.e. all 21 blocked volumes.

## Verified transforms (the evidence behind `validated_transformed`)

| Derivative | Check | Result |
|---|---|---|
| Tian 2 mm NLin6 ← Tian 1 mm NLin6 (all 4 scales) | world-aligned nearest-neighbour sample: for every 2 mm voxel centre, take the 1 mm voxel containing that world point and compare labels | **0 mismatches**, 0 voxels outside the 1 mm grid |
| XCP-D 4S res-2 ← AtlasPack 4S res-01 (both atlases) | same world-aligned NN test | **0 mismatches**, 0 voxels outside the 1 mm grid |
| Brainnetome project NLin6 ← official Brainnetome | canonical reorientation + array comparison | canonical affines equal, **0 differing voxels** — the "resample" is a pure storage reorientation, no interpolation |
| XCP-D `atlas-Tian` res-2 ← official Tian 3T S3 | canonical reorientation + array comparison | canonical affines equal, **0 differing voxels** |

## Space distinctions that must not be collapsed

1. **Tian 3T MNI152NLin6Asym vs MNI152NLin2009cAsym.** Different templates *and*
   different grids (91×109×91 @ 2 mm, origin −90/−126/−72 vs 97×115×97 @ 2 mm,
   origin −96.5/−132.5/−78.5). The 2009c copies are also stored **RAS** while
   the NLin6 copies are **LAS**. No transform between the two is staged; both are
   upstream-native in their own space.
2. **CIT168-native space is not staged.** The 16 probabilistic maps are in
   MNI152NLin2009cAsym res-01 (exact match). The CIT168-native 0.7 mm space and
   the native→MNI transform are **not** in this pack and could not be verified.
3. **AtlasPack derivatives.** The AtlasPack 0.2.0 res-01 volumes are exact
   matches to the res-01 references; the XCP-D res-2 copies are exact matches to
   res-02 and were shown to be a world-aligned NN downsample of the res-01
   originals. The 2009c res-01 4S256 and 4S456 copies differ in 9 of 56
   non-cortical labels (see `4s-cit168-hcp-components.md`).
4. **Brainnetome space.** What was verified here is the grid, and only the grid:
   the official `BN_Atlas_246_2mm.nii.gz` is on the **FSL MNI152 2 mm world grid,
   which is the same world grid as TemplateFlow MNI152NLin6Asym res-02**
   (91×109×91, 2 mm, world bbox −90/−126/−72 → 90/90/108; reorientation-only
   match, LAS on disk). Consequently its `fc_ec` target status is
   **`native_reorientation_only`** — an axis reorder, no interpolation and **no
   registration required** — and the project's NLin6 copy is voxel-identical to
   it after canonical reorientation.
   No claim is made here about template equivalence beyond that verified grid:
   the file's provenance label is FSL MNI152 (per the official download
   documentation), and this pack does not assert that the FSL MNI152 template
   image and MNI152NLin6Asym are the same template — only that this volume's
   world grid coincides with the NLin6 res-02 reference grid.
   The `qsirecon` target is a different matter and is unchanged: the file is not
   in `space-MNI152NLin2009cAsym`, so it is
   `requires_template_to_template_transform` for that target.

## Missing / ambiguous transforms

| What | Status | Consequence |
|---|---|---|
| Tian NLin6 ↔ 2009c transform | not staged | converting one Tian copy to the other needs a TemplateFlow template-to-template transform |
| CIT168-native (0.7 mm) → MNI152 2009c | not staged (native space not staged either) | maps are usable in 2009c; they cannot be moved back to CIT168-native space from this pack |
| XCP-D res-01 → res-2 transform file | not staged as a file | the relationship was verified numerically instead (0 mismatches) |
| Header repair for the 20 ambiguous Tian combined volumes | not performed **on the originals** | originals remain `blocked`; separate header-normalized derivatives exist under `normalized/` (see "Follow-up") |

Per-file flags are in `grid-validation.json` under `missing_transform_flags`.

## CIFTI files (6)

CIFTI files have no NIfTI qform/sform, so the check uses the embedded
`BrainModel` voxel→mm transformation and `volume_shape`:

| File | Embedded grid | Class |
|---|---|---|
| `Tian_Subcortex_S{1,2,3,4}_3T_32k.dscalar.nii` | 91×109×91, LAS, 2 mm, origin (90, −126, −72) | `validated_native` — matches NLin6 res-02 (reoriented) |
| `tpl-fsLR_atlas-4S{256,456}Parcels_den-91k_dseg.dlabel.nii` | same | `validated_native` — matches NLin6 res-02 (reoriented) |

## QSIRecon readiness — none of these files is QSIRecon-ready

`qsirecon_ready` is `false` for all 79 files — the 57 pre-follow-up files, the
21 header-normalized derivatives and the `Longevity442` source copy alike.
Verified requirements from QSIRecon **1.2.0** (the version pinned in the project
config):

1. **Space**: `collect_atlases` hardcodes `space-MNI152NLin2009cAsym` by
   default, so only the 2009c files are even candidates (AtlasPack 4S res-01
   2009c, Tian 2009c 2 mm, CIT168 probabilistic).
2. **Packaging**: the atlas must live in a BIDS-Atlas dataset with
   `DatasetType: "atlas"`, `suffix: dseg`, extension `.nii.gz`/`.nii`, a TSV and
   a JSON. The staged files are not packaged that way.
3. **TSV columns**: `collect_atlases` raises unless the labels TSV has **both**
   an `index` and a **`label`** column. The staged AtlasPack/XCP-D TSVs use
   `name`, not `label` — so they would fail that check as-is. (The live QSIRecon
   atlas store's `atlas-4S456Parcels_dseg.tsv` does use `label`, i.e. the
   QSIRecon-distributed copy is not the AtlasPack TSV verbatim.)
4. **Resolution/orientation**: QSIRecon resamples every atlas onto the
   preprocessed DWI grid, so no source resolution, orientation or voxel size
   survives; a "ready" claim based on a source grid would be meaningless anyway.
5. **Version drift**: the live QSIRecon atlas store's `dataset_description.json`
   says it was generated by `qsirecon 1.2.1.dev0+g339140bfe.d20260218`, while
   the project config pins `qsirecon-1.2.0.sif`. That mismatch was not
   investigated here and is flagged, not resolved.

## Follow-up: header-normalized derivatives

The 20 blocked volumes (plus the live `Longevity442` prepared copy, which has the
same defect) were **not** repaired in place. Separate derivatives were created
under a clearly named `normalized/` subdirectory; the originals remain untouched,
still ambiguous and still `blocked` / provenance-only.

Operation, identical for every file:

1. read the original NIfTI (never written to);
2. take the **independently validated sform affine**;
3. copy the header and set **both** `sform` and `qform` to that affine with
   `qform_code = sform_code = 4` (`NII_XFORM_MNI_152`, the code the trusted
   TemplateFlow references use);
4. write a new file `<stem>_normalized.nii.gz` under `normalized/`.

Nothing else changes: shape, on-disk axis order, voxel sizes, data dtype and the
voxel array are preserved.

| | |
|---|---|
| Derivatives created | **21** (20 blocked Tian combined volumes + the 442 copy) |
| `qform_code` / `sform_code` after | `4` / `4` for all 21 |
| qform-vs-sform max abs deviation | **0.0** for all 21 |
| derivative affine vs source sform | **0.0** deviation for all 21 |
| voxel bytes | **byte-identical** to source (sha256 of the raw voxel buffer recorded per file) |
| labels | identical set and identical per-label voxel counts |
| grid | canonical grid equals the trusted reference with **0.0** deviation |
| visual QC | 21 ortho PNGs under each `normalized/qc/` |
| status | **`validated_transformed`** for all 21 (only because every check passed) |

Manifests: `header-normalization-manifest.json` (source sha256, derivative sha256,
the exact operation, per-file status) and `normalized-validation.json` (the eight
checks per derivative: quarantine, header codes, affine, geometry, voxel bytes,
labels, trusted grid, visual QC).

**Originals are quarantined, not fixed.** Each source still has
`qform_code = 0`, `sform_code = 1` and a qform that contradicts the sform, its
sha256 is unchanged, and `grid-validation.json` still classifies it `blocked`.
The live checkout was never edited: the 442 file was copied into
`atlases/subcortical/longevity442/source/` and only the copy was normalized.
The live `LongevitySchaefer400TianCer_MNI152NLin6Asym_2mm_resampled.nii.gz` was
checked and is **not** affected (`qform_code = sform_code = 4`, qform == sform),
so no derivative was created for it.

**Still not QSIRecon-ready.** Header normalization fixes a NIfTI header; the
BIDS-Atlas packaging requirements (space, `DatasetType: "atlas"`, `dseg` suffix,
TSV with `index` **and** `label` columns, atlas JSON) are separate and are not
satisfied. `qsirecon_ready` is `false` for every original and every derivative.

**Test.** `tests/atlas_preparation/subcortical/test_header_normalization.py`
(66 tests, all passing; run `python -m pytest tests/atlas_preparation/subcortical/ -q`)
proves the
quarantine of the old headers and the consistency of the new ones, and asserts
that no derivative is marked QSIRecon-ready and that no derivative path points
into the live checkout. It is hermetic (nibabel + numpy + the pack's own
manifests; the trusted reference geometry is embedded in
`normalized-validation.json`). A negative control confirmed the header
assertions fail on a deliberately re-broken copy.

### Current inventory after the follow-up

79 NIfTI files: 33 `validated_native`, 25 `validated_transformed` (4 earlier +
21 normalized), 0 `requires_transform` on the primary axis, **21 `blocked`**
(20 originals + the 442 source copy).

## Not done in this lane

- No file in the live checkout was modified (read-only reads only).
- No header repair, no resampling, no registration, no reorientation was written
  to disk — every transform above was *verified*, not applied. The only files
  this lane wrote are the 21 new header-normalized derivatives under
  `normalized/`, which are separate files, not repairs of the originals.
- No activation: nothing was registered in an app config, atlas registry,
  connectivity YAML, QSIRecon atlas store or CI gate.
