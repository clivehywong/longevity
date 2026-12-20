# CIT168 probabilistic atlas (targeted nuclei)

Staged under `atlases/subcortical/cit168-probabilistic/`.
Sources and licences: [`sources-and-licenses.md`](sources-and-licenses.md) §3.

## What was obtained

The **jmtyszka/CIT168-SubCorticalAtlas repository does not host the atlas
itself**. It contains code, a `Contributions/` folder (label descriptions for
the eight CIT168 subsample templates) and an MIT `LICENSE.md`; its README points
to OSF for the templates. The official probabilistic atlas that AtlasPack/XCP-D
cite is hosted on **NeuroVault collection 3145**, which is what was downloaded.

`probabilistic/` contains 16 files — volumes 1–16 of
`CIT168toMNI152_prob_atlas_bilat_1mm`, one 3D probability map per structure:

| # | Structure | file | voxels p>0 | voxels p≥0.5 | volume mm³ at p≥0.5 |
|---|---|---|---|---|---|
| 1 | Pu (putamen) | `…__Pu.nii.gz` | 25 207 | 13 315 | 13 315 |
| 2 | Ca (caudate) | `…__Ca.nii.gz` | 25 911 | 11 259 | 11 259 |
| 3 | NAC (nucleus accumbens) | `…__NAC.nii.gz` | 3 697 | 935 | 935 |
| 4 | EXA (extended amygdala) | `…__EXA.nii.gz` | 2 104 | 280 | 280 |
| 5 | GPe | `…__GPe.nii.gz` | 4 994 | 1 823 | 1 823 |
| 6 | GPi | `…__GPi.nii.gz` | 2 693 | 950 | 950 |
| 7 | SNc | `…__SNc.nii.gz` | 1 686 | 249 | 249 |
| 8 | RN (red nucleus) | `…__RN.nii.gz` | 1 742 | 731 | 731 |
| 9 | SNr | `…__SNr.nii.gz` | 3 017 | 576 | 576 |
| 10 | PBP (parabrachial pigmented) | `…__PBP.nii.gz` | 1 747 | 128 | 128 |
| 11 | VTA | `…__VTA.nii.gz` | 791 | **29** | 29 |
| 12 | VeP (ventral pallidum) | `…__VeP.nii.gz` | 1 119 | 144 | 144 |
| 13 | HN (habenula) | `…__HN.nii.gz` | 419 | **75** | 75 |
| 14 | HTH (hypothalamus) | `…__HTH.nii.gz` | 5 950 | 1 449 | 1 449 |
| 15 | MN (mammillary) | `…__MN.nii.gz` | 680 | 165 | 165 |
| 16 | STH (subthalamic nucleus) | `…__STH.nii.gz` | 1 520 | 333 | 333 |

All 16 maps share one grid: **193×229×193, 1 mm isotropic, RAS**, values in
`[0, 1]`, description "in MNI152 2009c nlin asym space". NeuroVault records the
uploads as `image_type = statistic_map`, `map_type = other`,
`is_thresholded = True`.

`qc/cit168_prob_argmax_1mm_ortho.png` renders the argmax across the 16 maps
(one voxel → one structure) on the project's 2009c template.

Also staged in `source/`: the official `CIT168_LICENSE.md` (MIT),
`CIT168_repo_README.md`, `CIT168_Contributions_README.md` and
`CIT168_ITK-SNAP_labels.txt` — the full official label description (ids 1–10
amygdala, 101–113 tracts/structures, 201–215 striatum/GP/midbrain, 300–352
thalamus, 400 habenula, 410/411 hypothalamus/mammillary, 420 subthalamic).

## Relationship to 4S

The 16 maps are exactly the CIT168 structures that 4S uses **before** its two
transformations: 4S splits hemispheres (28 labels) and merges SNc + PBP + VTA
into one label, giving 14 per hemisphere. See
[`4s-cit168-hcp-components.md`](4s-cit168-hcp-components.md).

Note that CIT168 also defines a thalamus (300–352), amygdala nuclei (1–10) and
PAG (215) that are **not** in this 16-map release and are not in 4S.

## Tiny-structure survival

At 1 mm with a p≥0.5 threshold, two structures are small:

- **VTA** — 29 voxels (0.029 cm³)
- **HN (habenula)** — 75 voxels (0.075 cm³)

Everything else is ≥128 voxels at p≥0.5. With the looser p>0 support, VTA has
791 and HN 419 voxels. For a 0.8 mm-TR fMRI study these are seed-sized regions,
not parcels; they need explicit per-subject survival checks after warping, and
probably a probability-weighted (not argmax) extraction.

## Not obtained (and why)

| Item | Reason |
|---|---|
| CIT168 probabilistic labels at **0.7 mm** | not hosted in the jmtyszka repo or in NeuroVault collection 3145; the 0.7 mm data on OSF `r2hvk` are the **templates**, not the label probabilities |
| CIT168 700 µm templates | OSF `r2hvk` → `CIT168_Labeling_Templates/`: 8 × `CV_*_T1w_avg.nii.gz` and 8 × `CV_*_T2w_avg.nii.gz`, ~14.2–14.6 MB each (~230 MB total). Not needed for a selection pack. NeuroVault also hosts `CIT168 T1w 700um` (15.5 MB), `CIT168 T1w head 700um` (38.7 MB), `CIT168 T2w 700um` (16.9 MB), `CIT168 T2w head 700um` (38.8 MB) as images 56791–56794. |
| CIT168 subsample label sets | OSF `pz96g` (per the repo's `Contributions/README.md`); not downloaded |

## Licence caveat (must be resolved before any redistribution)

The NeuroVault image records carry **no licence field**. The MIT licence in the
jmtyszka repository covers that repository's contents. AtlasPack — which XCP-D
and QSIRecon use as the source of the 4S CIT168 block — declares
"MIT: `CIT168-SubCorticalAtlas/LICENSE.md`" for the CIT168 source atlas. That
is the strongest official statement found and it is what this pack records; the
probabilistic volumes themselves carry no licence text on their download page.
If these maps are ever redistributed inside the project repository, that gap
should be re-checked rather than assumed.
