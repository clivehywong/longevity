# Cerebellar selection pack - contents, evidence and guidance

Prepared 2026-12-19. Pinned source: `DiedrichsenLab/cerebellar_atlases` at commit
`6857dfa732de6dd60c94da2f84d0b15ccf316618` (v1.2, 2026-09-12).
Pack: `atlases/cerebellum/`. Nothing committed; no study data, analysis, HPC or
configuration change.

---

## 0. Direct answer - which are functional?

| atlas | functional or anatomical | evidence type |
|---|---|---|
| Nettekoven 2024 Sym32 / Asym32 / Asym68 | **functional** | probabilistic fusion of 7 task-based fMRI datasets |
| King 2019 MDTB10 | **functional** | multi-domain task battery (47 task conditions, 24 participants) |
| Buckner 2011 7 / 17 networks | **functional** | resting-state fMRI, 1000 subjects |
| Ji 2019 / CAB-NP 10 networks | **functional** | resting-state fMRI, HCP |
| Xue 2021 (metadata only) | **functional** | resting-state fMRI, individual parcellations |
| Diedrichsen 2009 / 2011 lobules + nuclei | **anatomical** | manual identification on structural MRI (20 + 23 participants) |

The Diedrichsen templates and the SUIT flat map are neither: they are spaces, not
parcellations.

---

## 1. Nettekoven 2024 - Sym32, Asym32, Asym68

**Functional.** Source `Nettekoven_2024/`, licence CC BY (see `sources-and-licenses.md`).

### What is in the pack

| variant | files | spaces |
|---|---|---|
| Sym32 | dseg + probseg + LUT + `.border` + surface labels | MNI, MNISym, SUIT |
| Asym32 | dseg + probseg + LUT + surface labels | MNI, MNISym, SUIT |
| Asym68 | dseg + probseg + LUT + surface labels | MNI, MNISym, SUIT |

The 128-region variants were **not** downloaded (explicitly out of scope) and
Sym68 was not requested; `script/atlas_preparation/cerebellar/validate_and_qc.py` asserts that no `128` volume
is present in the pack.

### Exact format and metadata

* discrete volumes: NIfTI-1, `uint8`, 1 mm isotropic, labels `0..32` / `0..68`
* probability maps: NIfTI-1, `float32`, 4D with one volume per label
  (`153x103x84x32`, `153x100x79x32`, `141x95x87x32`; `...x68` for Asym68)
* grids (verified, not assumed):
  * `space-MNI` = `tpl-MNI152NLin6AsymC`, shape `153x103x84`, affine
    `diag(-1,1,1)` origin `(76,-108,-72)` - **identical** to the pack's
    `tpl-MNI152NLin6AsymC_T1w.nii`
  * `space-MNISym` = `tpl-MNI152NLin2009cSymC`, shape `153x100x79`, affine
    `diag(1,1,1)` origin `(-76,-103,-70)` - identical to its T1w
  * `space-SUIT` = `tpl-SUIT` lattice, shape `141x95x87`, but stored **LAS**
    (`diag(-1,1,1)` origin `(70,-100,-75)`) while `tpl-SUIT_T1w.nii` is RAS.
    Same world space, mirrored voxel storage: resample by world affine only.
* `tpl-MNI152NLin6AsymC` was verified to be a **voxel-aligned crop** of the
  TemplateFlow full-brain `MNI152NLin6Asym` 1 mm grid (integer voxel transform,
  crop inside the full-brain world box). Same world space, same anatomy,
  different voxel sampling.
* `tpl-MNI152NLin2009cSymC` could **not** be cross-checked: the TemplateFlow
  full-brain `MNI152NLin2009cSym` file in the local cache is a 0-byte placeholder.
* probability maps sum to exactly 1.000 inside the labelled mask and the discrete
  volume equals `argmax(probseg)+1` on **100 %** of labelled voxels (all three
  variants, MNI space). Mean maximum probability is only 0.18-0.24, i.e. the
  parcellation is soft.

### Exact hierarchy (as documented) and what the volumes actually do

Documented upstream and in Nettekoven et al. 2024 (Nat Commun): three nested
levels - **4 domains -> 32 regions -> 68 subregions**; label strings encode
`<domain letter><region number><hemisphere><subregion letter>`.

| level | count | label examples |
|---|---|---|
| domains | 4 | `M` motor, `A` action, `D` multi-demand, `S` social-linguistic-spatial (names from the paper, **not** from the files) |
| regions (medium) | 32 = 16 per hemisphere | `M1L` ... `S5R`, numbered medial to lateral within a domain |
| subregions (fine) | 68 = 34 per hemisphere | `M3La`, `M3Lb`, `D2La`..`D2Ld` |

Per-hemisphere region counts: M 4, A 3, D 4, S 5. Subregions per region:
M1 1, M2 1, M3 2, M4 2, A1 1, A2 2, A3 2, D1 1, D2 4, D3 2, D4 3, S1 4, S2 4,
S3 1, S4 3, S5 1.

**Measured, and important:** the released 32-region and 68-subregion volumes are
**not** a voxel-level refinement of each other.

* only **49.17 %** of Asym68 subregion voxels lie inside their nominally parented
  Asym32 region (MNI space, 66 subregions present);
* only **49.17 %** of Asym32 region voxels are covered by their own subregions;
* domain-level Dice between the two maps is 0.59 (A) to 0.84 (S).

Both maps partition exactly the same voxel set and the labels correspond
(corresponding-label centroid distance median 5.3 mm vs 8.2 mm to the nearest
other label), so this is a property of the release, not a label permutation.
**Do not aggregate subregions to regions voxel-wise.** The hierarchy is
documented at the label-name level only.

### Sym vs Asym guidance (measured)

* Sym32 and Asym32 use **identical label indices and an identical LUT**; only the
  boundaries differ. Identical-label fraction in MNI space is **47.7 %** - they
  are not interchangeable.
* Sym32 is mirror-symmetric **only in the symmetric template**:
  `space-MNISym` mirrors to the partner label on **99.12 %** of voxels, while
  `space-MNI` reaches only 74.76 % and `space-SUIT` 68.09 %. In the asymmetric
  MNI and SUIT templates the symmetric solution has been warped and is no longer
  exactly mirrored.
* Practical consequence: use `space-MNISym` for lateralisation work that needs a
  genuinely symmetric parcellation; treat `space-MNI` Sym32 as "the symmetric
  solution resampled into asymmetric MNI anatomy".
* Labels 1-16 are the left-hemisphere regions and 17-32 their right partners
  (mean world x -21.7 vs +22.7).

### Missing labels (upstream property, recorded exactly)

* `atl-NettekovenAsym68_space-MNI_dseg.nii` has **no voxel** for label 29 (`S2Ld`)
  and 63 (`S2Rd`).
* `atl-NettekovenAsym68_space-SUIT_dseg.nii` additionally has no voxel for label
  11 (`A3Lb`).
* `atl-NettekovenAsym68_space-MNISym_dseg.nii` contains all 68 labels.

### Local reuse

The project's existing
`atlases/cerebellar_atlases/Nettekoven_2024/atl-NettekovenSym32_space-MNI_dseg.nii`
is **byte-identical** (SHA-256
`e386e18fa619ed979b89ad4d2193e699e141f0da9e14e75706b3e42be0a51743`) to the
pinned official file, and so is its LUT. The local source may be treated as the
pinned official source.

---

## 2. King 2019 MDTB10

**Functional.** Source `King_2019/`.

### Official assets obtained

`atl-MDTB10_space-MNI_dseg.nii`, `atl-MDTB10_space-SUIT_dseg.nii`,
`atl-MDTB10.lut`, `atl-MDTB10.tsv`, `atl-MDTB10_dseg.label.gii`,
`atlas_description.json`, `atlas_description.csv`.
No probability map exists for this atlas upstream.

* NIfTI-1, `int8`, 1 mm, 10 labels `1..10`, names `Region1..Region10` (no
  semantic names).
* `space-MNI` and `space-SUIT` are **both** on the `141x95x87` lattice; the MNI
  one is RAS and the SUIT one is LAS, and they are genuinely different data
  (exact label match 83.5 %, mask Dice 0.928).

### Lowest-burden path: reuse the 4S assets (verified)

The 4S family already embeds King 2019 MDTB as `Cerebellar_Region1..10`
(`atlas_name = Cerebellum`, description cites King et al. 2019). Resampling the
official `space-MNI` map onto the project grids and comparing with the labels
already there gives:

| project atlas | labels | exact label match | mask Dice | overlap voxels |
|---|---|---|---|---|
| 4S256Parcels (XCP-D, MNI152NLin6Asym 2 mm) | 247-256 | **1.0000** | 0.9951 | 21 728 |
| 4S456Parcels (project copy, 2 mm) | 447-456 | **1.0000** | 0.9951 | 21 728 |
| LongevitySchaefer400TianCer (project atlas, 2 mm) | 433-442 | **1.0000** | 0.9951 | 21 728 |

The official map has 213 extra labelled voxels on the 2 mm grid (edge of the
crop); every 4S voxel matches.

**Only the 4S456 copy exists in the QSIRecon atlas directory.** The directory
`derivatives/preprocessing/qsirecon/atlases/` contains `atlas-4S456Parcels`,
`atlas-Buckner7Cereb`, `atlas-DiFuMo19` and `atlas-ZonesCereb`; there is **no**
`LongevitySchaefer400TianCer` atlas directory there, even though
`qsirecon.atlases` in `longevity_config.yaml` declares that name. Any statement
about "the QSIRecon atlas directory" below applies to **4S456 only** and never to
Longevity442, which is a 2 mm MNI152NLin6Asym project atlas on the fMRI/XCP-D
side.

The QSIRecon copy
`atlas-4S456Parcels_space-MNI152NLin2009cAsym_res-01_dseg.nii.gz` carries labels
447-456 as `Cerebellar_Region1..10`, but in 2009cAsym anatomy, where the
agreement with the official MNI152NLin6Asym-space map drops to 84.1 % (mask Dice
0.930) - a template-anatomy effect, not an error.

**Guidance**

* Lowest burden: keep using the existing 4S / Longevity442 labels. No new asset
  and no resampling. 4S256 / 4S456 / Longevity442 are native to the XCP-D side
  (MNI152NLin6Asym 2 mm); **only 4S456 is additionally present in the QSIRecon
  atlas directory** (MNI152NLin2009cAsym 1 mm). Longevity442 is not there.
* **Frozen confirmatory use:** the correspondence `Cerebellar_RegionN` <->
  official `RegionN` is now verified and can be treated as frozen; analyses
  already run on 4S remain valid and must not be re-labelled.
* The official files are only needed if you want the SUIT-space version, the
  upstream bytes, or an independent cross-check.

---

## 3. Buckner 2011 - 7 and 17 networks

**Functional.** Source `Buckner_2011/`.

### Official assets obtained

For both variants: `space-MNI_dseg`, `space-SUIT_dseg`, `desc-confid` maps in
both spaces, LUT, TSV, surface labels, `atlas_description.json`.

* discrete volumes: NIfTI-1, `int8`, 1 mm, `141x95x87`; 7-network labels `1..7`,
  17-network labels `1..17`.
* confidence maps: NIfTI-1, `float32`, continuous, range about `-0.075 .. 0.61`.
  **Their type is not declared upstream** - `atlas_description.json` lists only
  `dseg` for `atl-Buckner7` / `atl-Buckner17`, so the meaning is carried by the
  filename token `confid` alone. Do not assume a documented semantics.
* The 7-network `space-MNI` and `space-SUIT` confidence files are
  **byte-identical** (same SHA-256), so at least one of those two space tokens is
  wrong. Both are classified `blocked`.
* The 17-network confidence files do differ, but the `space-MNI` one is still
  `blocked` (anatomy unverifiable).

### Local reuse - what is valid and what is not

| local file | official counterpart | exact label match | mask Dice | verdict |
|---|---|---|---|---|
| `Buckner2011_7Networks_MNI152NLin6Asym_2mm.nii.gz` (project-derived 2 mm) | `atl-Buckner7_space-MNI_dseg.nii` | **0.9909** | 0.9981 | valid reuse |
| `Buckner2011_7Networks_MNI152_FreeSurferConformed1mm_TightMask.nii.gz` | `atl-Buckner7_space-MNI_dseg.nii` | **0.9915** | 0.9979 | valid reuse |
| `Buckner2011_17Networks_MNI152_FreeSurferConformed1mm_TightMask.nii.gz` | `atl-Buckner17_space-MNI_dseg.nii` | 0.8641 | 0.9340 | **not equivalent** |

Per-label agreement for the 17-network pair ranges from 0.07 (label 1) to 0.92
(label 17); the labelled masks differ by about 6 %. The official 17-network map
uses a different mask from the official 7-network map (180 674 vs 185 545
labelled voxels), while the two local conformed files share one mask (185 410
voxels). **For the 17-network map use the official file**; the local conformed
17-network map is `blocked` for space identity.

### MNI vs SUIT vs FreeSurfer-conformed grids (measured)

| grid | shape | affine | note |
|---|---|---|---|
| official `space-MNI` | `141x95x87` | RAS, origin `(-70,-100,-75)` | **SUIT lattice**, MNI152NLin6Asym anatomy |
| official `space-SUIT` | `141x95x87` | LAS (7-net) / RAS (17-net) | SUIT lattice, SUIT anatomy |
| local FreeSurfer conformed | `256x256x256` | rotated, origin `(127,-145,147)` | MGH conformed 1 mm; world box `x[-61,61] y[-94,-24] z[-67,1]` |
| local derived 2 mm | `91x109x91` | LAS, origin `(90,-126,-72)` | FSL MNI152 2 mm |

The official `space-MNI` files are **not** on the `tpl-MNI152NLin6AsymC` grid;
they sit on the SUIT lattice and must be resampled by world affine. The
`space-MNI` and `space-SUIT` versions are genuinely different data (exact match
0.897 for 7 networks, 0.855 for 17).

### Network names

The official LUTs carry `Network1..7` / `Network_1..17` with no semantics. The
official Buckner7 LUT RGB values are **identical** to the official Yeo 2011
7-network ColorLUT (`Yeo2011_7Networks_ColorLUT.txt`) for all seven labels, which
is what ties the indices to the published colour scheme. The index-to-name
mapping used by the project (`script/annotate_king10.py`, `BUCK_ORDER`) is
consistent with that colour scheme but is **not** part of the Diedrichsen
distribution and must be cited as an inference from the published colours.

Upstream typos preserved verbatim: Buckner7 LUT/TSV label 6 is `Netowrk6`;
Buckner17 TSV labels 8 and 9 are `Networks_8` / `Networks_9` while the LUT says
`Network_8` / `Network_9`. The Buckner7 LUT and TSV also disagree on the red
channel of label 1 (`0.4706` -> `#781286` vs TSV `#771286`); both values are kept
in `labels_from_official_lut.tsv`.

---

## 4. Ji 2019 / CAB-NP - 10 networks (optional network sensitivity)

**Functional.** Source `Ji_2019/`.

Obtained: `atl-Ji10_space-MNI_dseg.nii`, `atl-Ji10_space-SUIT_dseg.nii`, LUT, TSV,
surface labels, `atlas_description.json`. NIfTI-1, `int8`, 1 mm, `141x95x87`,
labels `1..10` named `Region1..Region10` - **no network names**.

* The official `space-MNI` file is `blocked`: its lattice is the SUIT lattice and
  its declared MNI152NLin6Asym anatomy cannot be verified (no independent trusted
  rendering exists here).
* **Licence caveat (recorded, not resolved).** The CAB-NP release that this map
  derives from is distributed under a Rutgers/Yale licence that permits
  **non-commercial use only** and forbids reproduction, modification or transfer
  without the universities' express permission. The Diedrichsen collection states
  CC BY "if not otherwise noted in the contributing paper", and the Ji 2019 paper
  is exactly such a case. Treat this map as **optional sensitivity analysis only**
  and clear the licence before any redistribution or commercial use. Full text and
  links are in `sources-and-licenses.md`.
* Note also that the released CAB-NP defines 12 networks while `atl-Ji10` has 10
  labels; the mapping between the two is **not** provided by the official files
  and must not be inferred.

---

## 5. SUIT / Diedrichsen 2009 - anatomical lobules and deep nuclei

**Anatomical, not functional.** Source `Diedrichsen_2009/`.

Obtained for all three spaces: `dseg`, `probseg`, `atl-Anatom.lut`,
`atl-Anatom.tsv`, `atl-Anatom_dseg.label.gii`, `atlas_description.json`.
The SUIT flat map is included as an optional display asset
(`templates/tpl-SUIT_flat.surf.gii`, `tpl-SUIT_sulc.shape.gii`).

* **28 lobular labels (1-28)** - `Left_I_IV`, `Right_I_IV`, `Left_V`, `Right_V`,
  `Left_VI`, `Vermis_VI`, `Right_VI`, `Left_CrusI`, `Vermis_CrusI`,
  `Right_CrusI`, `Left_CrusII`, `Vermis_CrusII`, `Right_CrusII`, `Left_VIIb`,
  `Vermis_VIIb`, `Right_VIIb`, `Left_VIIIa`, `Vermis_VIIIa`, `Right_VIIIa`,
  `Left_VIIIb`, `Vermis_VIIIb`, `Right_VIIIb`, `Left_IX`, `Vermis_IX`,
  `Right_IX`, `Left_X`, `Vermis_X`, `Right_X`.
* **6 deep-nuclei labels (29-34)** - `Left_Dentate`, `Right_Dentate`,
  `Left_Interposed`, `Right_Interposed`, `Left_Fastigial`, `Right_Fastigial`.
* Lobules were identified on 20 participants and the nuclei on a different set of
  23, so the two families overlap: the probability maps sum to 0.30-1.19 (not
  normalised), mean maximum probability 0.74-0.75.
* `dseg == argmax(probseg)+1` on 100 % of labelled voxels in MNI and MNISym and on
  all but 1 voxel in SUIT (a tie).
* probseg is 4D `float64` with 34 volumes; dseg is `uint8` (MNI, MNISym) or
  `int8` (SUIT).
* The surface label file carries only labels 1-28: the deep nuclei are not on the
  SUIT outer-hull flat map.

---

## 6. Not in the initial core (metadata only, nothing downloaded)

### Xue et al. 2021 - metadata only

Only `atlas_description.json`, `atl-Xue10Sub1.lut`, `atl-Xue10Sub1.tsv`,
`atl-Xue10Sub2.lut`, `atl-Xue10Sub2.tsv` were fetched. **No volume was
downloaded** and `script/atlas_preparation/cerebellar/validate_and_qc.py` asserts that no Xue volume exists in
the pack.

Reasons it is not in the initial core:

* the two maps are **individual** parcellations (subject 1 and subject 2, 31
  sessions each), not a group atlas - they are not comparable across a 44-subject
  cohort;
* resting-state, 10 networks, and the network identity is again only `Network_1..10`;
* the two variants ship byte-identical LUT and TSV files, so they carry no
  distinguishing metadata;
* the benefit over Buckner 7/17 and Nettekoven is not established for this study.

### DiFuMo - not downloaded, already in the project

Reasons it is not part of this cerebellar pack:

* it is a whole-brain ICA component atlas, not a cerebellar parcellation; the
  cerebellar content is a subset of components that has to be selected and
  annotated (the project already does this in
  `atlases/difumo256_network_definitions.json` and `script/annotate_difumo_yeo7.py`);
* it is distributed as 4D probabilistic maps, so a discrete cerebellar
  parcellation would have to be derived - an analysis decision, not an asset;
* it is already present in the project at `atlases/difumo256*`, so nothing new is
  gained by re-fetching it here;
* it lives on the `MNI152NLin2009cAsym` 2 mm grid in this project, which is a
  different template from every space in this pack.

---

## 7. Blocked and unresolved

| item | status | reason |
|---|---|---|
| `atl-Buckner17_space-MNI_dseg.nii` | **blocked** | declared MNI anatomy unverifiable; the only candidate independent rendering disagrees on 13.6 % of overlapping voxels |
| `atl-Ji10_space-MNI_dseg.nii` | **blocked** | no independent trusted rendering exists; declared anatomy unverifiable |
| `atl-Buckner7_desc_confid_space-MNI.nii` / `..._space-SUIT.nii` | **blocked** | the two files are byte-identical, so at least one space token is wrong; the map type is also undeclared upstream |
| `atl-Buckner17_desc-confid_space-MNI.nii` | **blocked** | anatomy unverifiable and map type undeclared |
| `tpl-MNI152NLin6AsymC_desc-cereb_mask.nii` | requires_transform | same shape and direction cosines as its own T1w but the origin differs by **-2 mm in x**; do not use it as the reference mask without accounting for the offset |
| Nettekoven 32/68 nesting | finding | not a voxel-level refinement (49.2 %); do not aggregate subregions to regions voxel-wise |
| Ji 2019 licence | unresolved | CAB-NP non-commercial terms vs the collection's CC BY statement |
| 4S MDTB licence | conflict recorded | the XCP-D/AtlasPack metadata says CC BY-ND for the Cerebellum component, the upstream collection at the pinned commit says CC BY |

Nothing in this list was worked around silently; every item is recorded in
`validation_summary.json`, `grid_verification.json` and `sources-and-licenses.md`.

---

## 8. Counts

* official files downloaded and checksummed: **88**
* derived files (label tables, validation JSON, QC PNGs, manifests, pack README): **40**
* discrete volumes with an ortho QC overlay: **20**
* pack size: about **299 MB**
* upstream files deliberately not fetched: Nettekoven 128 variants, Nettekoven
  Sym68, the 50 King task-contrast maps, all Xue volumes and surface labels, and
  the 12 inter-template deformation fields (about 170 MB)
