# Tian / Melbourne Subcortex Atlas — 3T, Scales I–IV

Staged under `atlases/subcortical/tian-3t-s1/` … `tian-3t-s4/`.
Source, commit and licence: [`sources-and-licenses.md`](sources-and-licenses.md) §1.

## Exact region counts (3T) — verified, not assumed

| Scale | Official 3T count | Measured in every staged variant | 7T count (not used) |
|---|---|---|---|
| S1 | 16 | **16** (2 mm NLin6, 1 mm NLin6, 2 mm 2009c, CIFTI) | 16 |
| S2 | 32 | **32** (all four variants) | 34 |
| S3 | 50 | **50** (all four variants) | 54 |
| S4 | 54 | **54** (all four variants) | 62 |

Every volumetric variant has labels contiguous `1..N` with no gaps, and the CIFTI
label set equals the NIfTI label set with all cortical vertices exactly zero.
No 7T product was downloaded.

## Variants actually released upstream (and staged)

Per scale, `source/` contains:

| File | Grid | Orientation | Non-zero voxels |
|---|---|---|---|
| `Tian_Subcortex_Sx_3T.nii` | 91×109×91, 2 mm, MNI152NLin6Asym | LAS | 7 984 |
| `Tian_Subcortex_Sx_3T_1mm.nii.gz` | 182×218×182, 1 mm, MNI152NLin6Asym | LAS | 63 872 |
| `Tian_Subcortex_Sx_3T_2009cAsym.nii.gz` | 97×115×97, 2 mm, MNI152NLin2009cAsym | **RAS** | 8 562 |
| `Tian_Subcortex_Sx_3T_32k.dscalar.nii` | CIFTI, 91 282 grayordinates, 1 map | — | labels only in subcortical structures |
| `Tian_Subcortex_Sx_3T_label.txt` | official nomenclature, one name per label index | | |
| `Tian_Subcortex_Sx_3T_COG.txt` | official centres of gravity (MNI mm) | | |

Notes:

- The upstream README states the 3T atlas is sampled at 2 mm; the repository
  nevertheless also ships a 1 mm NLin6 copy, and both were staged.
- The 1 mm NLin6 mask is exactly 8× the 2 mm mask (63 872 vs 7 984 voxels).
- The 2009c copy is stored **RAS** on a different grid, so it is not a
  voxel-aligned sibling of the NLin6 copy — do not compare it to NLin6 data by
  array index.
- The CIFTI file is cropped relative to the NIfTI file on purpose (upstream:
  "Cropping eliminated less than 1 % of subcortical voxels").

## Exact labels

Full inventories with per-label voxel counts (2 mm / 1 mm / 2009c), official COG,
recomputed COG and a `tiny_2mm` flag are in
`label-inventories/tian-3t-s{1,2,3,4}_labels.tsv`.

### Scale I — 16 regions

`HIP-rh, AMY-rh, pTHA-rh, aTHA-rh, NAc-rh, GP-rh, PUT-rh, CAU-rh` then the same
eight for `-lh`.

### Scale II — 32 regions

Right hemisphere (1–16): `aHIP, pHIP, lAMY, mAMY, THA-DP, THA-VP, THA-VA, THA-DA,
NAc-shell, NAc-core, pGP, aGP, aPUT, pPUT, aCAU, pCAU`; left hemisphere (17–32) identical.

### Scale III — 50 regions

Right (1–25): `HIP-head-m, HIP-head-l, HIP-body, HIP-tail, THA-VPm, THA-VPl,
THA-VAi, THA-VAs, THA-DAm, THA-DAl, PUT-VA, PUT-DA, PUT-VP, PUT-DP, CAU-VA,
CAU-DA, CAU-body, CAU-tail, lAMY, mAMY, THA-DP, NAc-shell, NAc-core, pGP, aGP`;
left (26–50) identical.

### Scale IV — 54 regions

Right (1–27): `HIP-head-m1, HIP-head-m2, THA-VAip, THA-VAia, HIP-head-l, HIP-body,
HIP-tail, THA-VPm, THA-VPl, THA-VAs, THA-DAm, THA-DAl, PUT-VA, PUT-DA, PUT-VP,
PUT-DP, CAU-VA, CAU-DA, CAU-body, CAU-tail, lAMY, mAMY, THA-DP, NAc-shell,
NAc-core, pGP, aGP`; left (28–54) identical.

## Hierarchy verified on the shared 2 mm NLin6 grid

Each scale is a strict refinement of the previous one, and the check is exact
(not approximate): for S1→S2, S2→S3 and S3→S4 the child mask is a subset of the
parent mask and every parent voxel carries a child label
(`parent_voxels_without_child_label = 0`, parent voxels = child voxels = 7 984).

- S1→S2: every one of the 16 S1 regions splits into exactly 2 S2 regions.
- S2→S3 and S3→S4: some regions persist unchanged while others split
  (the full parent→child label map is in `validation-summary.json`
  under `tian_hierarchy`).

## Combined cortex-subcortex volumes

`cortex-subcortex/` holds the official 2 mm combined atlases for Schaefer 200 and
Schaefer 400 in both templates. Totals verified:

| Scale | Schaefer200 + Tian | Schaefer400 + Tian |
|---|---|---|
| S1 | 216 | 416 |
| S2 | 232 | 432 |
| S3 | 250 | 450 |
| S4 | 254 | 454 |

Labels `1..N` are the subcortical regions in the same order as the subcortex-only
files; the cortical parcels follow.

## Reuse of what the live checkout already had

- `atlases/tian/Schaefer2018_{200,400}Parcels_7Networks_order_Tian_Subcortex_S2_*_2mm.nii.gz`
  (both templates) and the two S2 `*_label.txt` files are **byte-identical** to
  the official yetianmed blobs at the pinned commit (sha256 comparison; copies
  staged under `tian-3t-s2/live-reuse/` for audit).
- XCP-D's bundled `atlas-Tian` (50 labels, `tpl-MNI152NLin6Asym_atlas-Tian_res-2_dseg.nii.gz`)
  is **voxel-identical** to the official 3T Scale III volume (0 differing voxels
  after canonical reorientation). Its TSV has **three label-name deviations**
  from the official nomenclature:

  | index | XCP-D TSV | official |
  |---|---|---|
  | 27 | `HIP-head-l-l` | `HIP-head-l-lh` |
  | 28 | `HIP-body-l` | `HIP-body-lh` |
  | 37 | `PUT-DA-l` | `PUT-DA-lh` |

  The volume is unaffected; only the names differ. Do not build label maps from
  the XCP-D TSV without applying these three corrections.

## QC overlays

`qc/` per scale (small ortho PNGs, ~50 KB each):

- `tian_s{1,2,3,4}_subcortex_2mm_NLin6_ortho.png`
- `tian_s{1,2,3,4}_subcortex_1mm_NLin6_ortho.png`
- `tian_s{1,2,3,4}_subcortex_2mm_2009c_ortho.png`

Backgrounds are the project's read-only MNI templates from the live checkout.

## Smallest labels (2 mm, NLin6)

| Scale | min voxels | median voxels | labels under 20 voxels |
|---|---|---|---|
| S1 | 198 | 411 | none |
| S2 | 90 | 195.5 | none |
| S3 | 42 | 160 | none |
| S4 | 42 | 139 | none |

At 2 mm every Tian label survives comfortably; the subcortical granularity
question for this atlas is about statistical power per node, not voxel survival.

## Caveats

- Custom licence with a **mandatory citation condition** (see
  `sources-and-licenses.md` §1); a methods section must cite Tian et al. 2020.
- The official NITRC release archive could not be fetched (bot interstitial), so
  the GitHub repository at a pinned commit is the provenance of record.
- Upstream README states the atlas was mapped on minimally smoothed (FWHM 4–6 mm)
  data and recommends minimal smoothing before connectome mapping — relevant to
  any future use, not to this pack.
