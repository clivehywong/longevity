# 4S — Schaefer supplemented with subcortical structures (CIT168 + HCP)

Staged under `atlases/subcortical/4s256parcels/` and `atlases/subcortical/4s456parcels/`.
Sources and licences: [`sources-and-licenses.md`](sources-and-licenses.md) §2.

## What is staged

| Copy | Origin | Files |
|---|---|---|
| `source/` | live XCP-D atlas store (`xcp_d 26.0.2`), read-only copy | `tpl-MNI152NLin6Asym_atlas-4S{256,456}Parcels_res-2_dseg.{nii.gz,tsv,json}`, `atlas-4S*Parcels_description.json`, `xcpd_atlases_dataset_description.json` |
| `atlaspack-0.2.0/` | official AtlasPack release 0.2.0 tarball | `tpl-MNI152NLin6Asym/…_res-01_dseg.*`, `tpl-MNI152NLin2009cAsym/…_res-01_dseg.*`, `tpl-fsLR/…_den-91k_dseg.{dlabel.nii,json,tsv}` |

Provenance checks that passed:

- The staged `*_dseg.tsv` files and both `atlas-4S*Parcels_description.json`
  files are **byte-identical** to the AtlasPack git-tracked copies
  (sha256 `d1921cd0…` for 4S256 TSV, `1793f3f3…` for 4S456 TSV,
  `d3b4830d…` for both description JSONs).
- The AtlasPack 0.2.0 tarball matches its published `SHA256SUMS`
  (`c06657d9…`), and all 20 staged release files match `atlaspack.sha256`.
- The XCP-D `res-2` JSON is *not* identical to AtlasPack's `res-01` JSON
  (different `res` entity and XCP-D-generated `Sources`/`SpatialReference`);
  that difference is expected and is not a defect.

## Composition (exact, from the staged TSVs)

| `atlas_name` | 4S256 indices | 4S456 indices | n | What it is |
|---|---|---|---|---|
| `4S256` / `4S456` | 1–200 | 1–400 | 200 / 400 | Schaefer 2018 cortical parcels (7-network columns populated) |
| `CIT168Subcortical` | 201–228 | 401–428 | 28 | 14 CIT168 structures per hemisphere |
| `ThalamusHCP` | 229–242 | 429–442 | 14 | 7 HCP thalamic nuclei per hemisphere |
| `SubcorticalHCP` | 243–246 | 443–446 | 4 | hippocampus + amygdala, L/R |
| `Cerebellum` | 247–256 | 447–456 | 10 | King 2019 MDTB regions |

**56 non-cortical regions** in both atlases (AtlasPack: "100–1000 Schaefer
parcels plus 56 non-cortical regions").

### CIT168 labels used, and the merges

4S uses 14 of the CIT168 structures per hemisphere. Mapping against the official
ITK-SNAP label description (`atlases/subcortical/cit168-probabilistic/source/CIT168_ITK-SNAP_labels.txt`):

| 4S name | CIT168 id(s) | CIT168 label |
|---|---|---|
| `LH-Pu` / `RH-Pu` | 201 | `BN_STR_Pu` |
| `LH-Ca` / `RH-Ca` | 202 | `BN_STR_Ca` |
| `LH-NAC` / `RH-NAC` | 203 | `BN_STR_NAC` |
| `LH-EXA` / `RH-EXA` | 206 | `EXA` (extended amygdala) |
| `LH-GPe` / `RH-GPe` | 207 | `BN_GP_GPe` |
| `LH-GPi` / `RH-GPi` | 208 | `BN_GP_GPi` |
| `LH-SNc_PBP_VTA` / `RH-SNc_PBP_VTA` | **209 + 212 + 213** | `MTg_SN_SNc` + `MTg_VTR_PBP` + `MTg_VTR_VTA` **merged into one structure** |
| `LH-RN` / `RH-RN` | 210 | `MTg_RN` |
| `LH-SNr` / `RH-SNr` | 211 | `MTg_SN_SNr` |
| `LH-VeP` / `RH-VeP` | 214 | `BN_GP_VeP` |
| `LH-HN` / `RH-HN` | 400 | `THM_ETH_HN` (habenula) |
| `LH-HTH` / `RH-HTH` | 410 | `Die_HTH` (hypothalamus) |
| `LH-MN` / `RH-MN` | 411 | `Die_HTH_MN` (mammillary) |
| `LH-STH` / `RH-STH` | 420 | `Die_STH` (subthalamic nucleus) |

Two transformations are applied by AtlasPack, both stated in the description JSON:

1. **Hemisphere split** — "Atlases originally assigned the same label to
   structures in each hemisphere. Here we have split the regions into hemispheres."
2. **SNc + PBP + VTA merge** — "the SNC, PBP and VTA regions have been merged
   into a single structure."

CIT168 content that 4S deliberately does **not** use:

- CIT168 thalamus (ids 300–352) — replaced by `ThalamusHCP`.
- CIT168 amygdala nuclei (ids 1–10) — replaced by HCP amygdala.
- `MTg_PAG` (215, periaqueductal gray).
- ids 101–113 (`PrPir`, `SI+BNM`, `BN_Pu_PuPV`, `Cla`, `ac`, `ot`, `st`, `fx`,
  `mtt`, `xscp`, `lf`).

So 4S gives **no** periaqueductal gray, **no** CIT168 thalamic subdivision and
**no** CIT168 amygdala nuclei; the 4S thalamus is the HCP (Najdenovska) one and
the 4S amygdala is a single HCP parcel per hemisphere.

### HCP thalamus, HCP hippocampus/amygdala, cerebellum

- `ThalamusHCP` (7/hemisphere): `Pulvinar`, `Anterior`, `Medio_Dorsal`,
  `Ventral_Latero_Dorsal`,
  `Central_Lateral-Lateral_Posterior-Medial_Pulvinar`, `Ventral_Anterior`,
  `Ventral_Latero_Ventral` — Najdenovska et al. 2018 maximum-probability atlas
  (Zenodo 1405484), **CC BY-SA 4.0**.
- `SubcorticalHCP` (4): `LH_Hippocampus`, `LH_Amygdala`, `RH_Hippocampus`,
  `RH_Amygdala` — taken from HCP `Atlas_ROIs.1.60.nii.gz` (Glasser 2013), HCP
  pipelines licence.
- `Cerebellum` (10): `Cerebellar_Region1..10` — King et al. 2019 MDTB, **CC BY-ND**.

The overall 4S product is licensed **CC BY-ND**, which forbids distributing
derivatives of the atlas itself. That matters if the project ever intends to
publish a modified 4S-derived atlas.

## Tiny-label survival (the point of this check)

All TSV indices are present in every staged volume — no label is dropped.

At **2 mm** (XCP-D `res-2`, MNI152NLin6Asym), six labels are under 20 voxels:

| 4S256 index | 4S456 index | name | voxels @2 mm |
|---|---|---|---|
| 210 | 410 | `LH-VeP` | 16 |
| 211 | 411 | `LH-HN` | 10 |
| 213 | 413 | `LH-MN` | 9 |
| 224 | 424 | `RH-VeP` | 19 |
| 225 | 425 | `RH-HN` | **8** (minimum) |
| 227 | 427 | `RH-MN` | 17 |

At **1 mm** (AtlasPack `res-01`), the same structures survive with tens of
voxels: `LH-HN` 61 (NLin6) / 66 (2009c), `RH-HN` 68 / 59, `LH-MN` 83 (NLin6).
Minimum label size at 1 mm is 59 voxels.

Practical reading: habenula, mammillary body and ventral pallidum are usable as
*labels* at both resolutions, but at 2 mm they carry 8–19 voxels, which is thin
for timeseries extraction (partial volume, dropout, one bad TR). If these nuclei
matter to a hypothesis, prefer the 1 mm AtlasPack copies and check survival per
subject after warping.

## Cross-copy consistency findings

1. **NLin6 res-01**: the 56 non-cortical labels are voxel-identical between
   4S256 and 4S456 (56 pairs, 0 differences).
2. **NLin6 res-2 (XCP-D)**: same — 56 pairs, 0 differences.
3. **NLin2009cAsym res-01 (AtlasPack)**: **9 of the 56 labels differ** between
   4S256 and 4S456, by 1–7 voxels each (24 voxels in total out of 267 706
   non-cortical voxels, ~0.009 %): `LH-Ca` (1), `RH_Hippocampus` (3),
   `RH_Amygdala` (3), `Cerebellar_Region1` (1), `Cerebellar_Region2` (7),
   `Cerebellar_Region3` (4), `Cerebellar_Region4` (2), `Cerebellar_Region7` (2),
   `Cerebellar_Region8` (1). This is an upstream property of AtlasPack 0.2.0,
   not a staging artefact — it is reproducible from the release tarball.
   Consequence: 4S256 and 4S456 in 2009c are **not** interchangeable
   node-for-node in the non-cortical block, so do not compare a 4S256 result
   against a 4S456 result assuming identical subcortical masks.
4. **fsLR 91k CIFTI**: 1 map, label tables of 257 (4S256) and 457 (4S456)
   entries including background, matching the TSV row counts exactly; the same
   21 CIFTI structures as the Tian CIFTI files.

## QC overlays

- `4s256parcels/qc/subcortical_and_cerebellar_56_ortho.png` (XCP-D 2 mm)
- `4s456parcels/qc/subcortical_and_cerebellar_56_ortho.png` (XCP-D 2 mm)
- `4s256parcels/qc/atlaspack_4S256Parcels_res-01_tpl-MNI152NLin6Asym_noncortical56_ortho.png`
- `4s256parcels/qc/atlaspack_4S256Parcels_res-01_tpl-MNI152NLin2009cAsym_noncortical56_ortho.png`
- `4s456parcels/qc/atlaspack_4S456Parcels_res-01_tpl-MNI152NLin6Asym_noncortical56_ortho.png`
- `4s456parcels/qc/atlaspack_4S456Parcels_res-01_tpl-MNI152NLin2009cAsym_noncortical56_ortho.png`

Each shows only the 56 non-cortical labels (the 200/400 cortical parcels are
masked out) so the subcortical block is actually visible.

## Exact inventories

`label-inventories/4s256parcels_labels.tsv` and
`label-inventories/4s456parcels_labels.tsv` — index, name, source atlas,
7/17-network columns, voxel count at 2 mm, tiny flag.
