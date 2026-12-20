# Non-core candidates — metadata-only comparison

These parcellations were **not downloaded**. The notes below exist so the
selection decision can be made with the reasons visible.

---

## CAB-NP — Cole-Anticevic Brain-wide Network Partition

* **Citation:** Ji JL, Spronk M, Kulkarni K, Repovs G, Anticevic A, Cole MW
  (2019). *Mapping the human brain's cortical-subcortical functional network
  organization.* NeuroImage 185:35–57.
  doi:10.1016/j.neuroimage.2018.10.006
* **Repository:** <https://github.com/ColeLab/ColeAnticevicNetPartition>
  (latest version noted in its README: 1.1.6, 2021-02-07)
* **Licence:** custom, **non-commercial use only**; the software "remains the
  shared property of Rutgers University and Yale University". Read the
  repository `LICENSE` before any redistribution.
* **Spaces available upstream:** fsLR32k CIFTI (`*_LR.dlabel.nii`,
  `*_LR.dscalar.nii`), plus S1200 surface meshes and scene files.

**Why it is not a core cortical candidate:**

* Its cortical parcels **are** the Glasser 2016 areas
  (`Q1-Q6_RelatedValidation210`, HCP1200 release). CAB-NP adds a *network
  partition* (Louvain communities over 337 HCP subjects, extended into
  subcortex by maximum-correlation assignment), not a new cortical
  parcellation. As a cortical node set it is identical to `glasser-hcpmmp1-360`,
  which is already staged.
* Its value is the **network assignment layer**, which is a different question
  from "which cortical parcels".
* The non-commercial licence is a constraint the project would have to accept
  explicitly.

**If it is ever wanted:** it is a network-annotation add-on to the staged
Glasser atlas, not a replacement for it.

---

## Brainnetome Atlas (BN246)

* **Citation:** Fan L, Li H, Zhuo J, et al. (2016). *The Human Brainnetome
  Atlas: A New Brain Atlas Based on Connectional Architecture.* Cerebral Cortex
  26(8):3508–3526. doi:10.1093/cercor/bhw157
* **Content:** 246 regions — 210 cortical + 36 subcortical — defined from
  diffusion-tractography connectivity plus rs-FC.
* **Already in the project:** `atlases/brainnetome_2016/` (MNI 2 mm volume,
  `BN_Atlas_246_labels.tsv`, LUT, subregion workbook, Yeo annotations, QC
  figures).
* **Surface availability:** third-party repos report a native `fs_LR_32`
  distribution (e.g. `dfsp-spirit/brain_atlases`), but that is a
  redistribution, not the authors' own release channel.

**Why it is not a core cortical candidate:**

* It is **whole-brain**, not cortex-only: 36 of the 246 nodes are subcortical,
  so it does not answer a "cortical parcellation" question on its own.
* It is **anatomical/connectional**, derived from diffusion tractography, not a
  resting-state functional parcellation. Mixing it into a functional
  connectivity node set changes the interpretation of the resulting edges.
* The project already has it available and already uses its explicit motor
  effector labels; nothing new would be gained by staging it again here.

---

## Kong — MS-HBM (2019) and Areal MS-HBM (2022)

* **Kong 2019 (network level):** Kong R, Li J, Orban C, et al. (2019). *Spatial
  Topography of Individual-Specific Cortical Networks Predicts Human Cognition,
  Personality, and Emotion.* Cerebral Cortex 29(6):2533–2551.
* **Kong 2022 (areal level):** Kong R, Yang Q, Gordon E, et al. (2021).
  *Individual-Specific Areal-Level Parcellations Improve Functional
  Connectivity Prediction of Behavior.* Cerebral Cortex.
  doi:10.1093/cercor/bhab101
* **Repositories:** `ThomasYeoLab/CBIG` → `stable_projects/brain_parcellation/Kong2019_MSHBM`
  and `Kong2022_ArealMSHBM`; individual parcellations and per-subject FC
  matrices are published at `ThomasYeoLab/Kong2022_ArealMSHBM`.

**Why it is not a core cortical candidate:**

* MS-HBM produces **individual-specific** parcellations. There is no single
  fixed group atlas to stage; using it requires per-subject fMRI plus the
  pre-trained group priors, and the released parcellations are HCP-subject
  specific.
* The Kong 2022 areal variants come in three flavours (distributed, contiguous,
  gradient-infused), which is itself a modelling decision the project would have
  to make.
* What *is* usable as a fixed group product is the **Kong 2022 17-network
  labelling of the Schaefer parcels**, which CBIG publishes as
  `Schaefer2018_<N>Parcels_Kong2022_17Networks_order` and which is a third
  official Schaefer order in the same release. That order is **not staged** here
  (the task asked for Yeo 7 and Yeo 17); it is recorded in the per-atlas
  manifests as available upstream at the pinned tag.
* The Yan2023 `kong17` variant **is** staged, because Yan2023 releases it.

---

## Yeo 2011 — 7 and 17 networks

* **Citation:** Yeo BTT, Krienen FM, Sepulcre J, et al. (2011). *The
  organization of the human cerebral cortex revealed by intrinsic functional
  connectivity.* J Neurophysiology 106(3):1125–1165. doi:10.1152/jn.00338.2011
* **Already in the project:** `atlases/yeo_2011/` (7-network MNI 1 mm
  FreeSurfer-conformed liberal mask + colour LUT).
* **Upstream:** `ThomasYeoLab/CBIG` → `Yeo2011_fcMRI_clustering/1000subjects_reference/`
  (split-component volumes in MNI 1/2 mm and fsLR32k, fsaverage annotations,
  glossaries).

**Why it is not a core cortical candidate:**

* It is a **network partition**, not an areal parcellation: 7 or 17 clusters
  (51 / 114 split components). It is far too coarse to serve as a node set for
  parcel-level connectivity.
* Its real role in this pack is as the **annotation layer**: the Schaefer and
  Yan parcel names are built from Yeo 2011 network and split-component names,
  and the official glossaries are staged under
  `sources/cbig-schaefer2018/` so the label inventories can be read without
  inventing mappings.

---

## DiFuMo

* **Citation:** Dadi K, Varoquaux G, Machlou A, et al. (2020). *Fine-grain
  atlases of functional modes for fMRI analysis.* NeuroImage 221:117126.
  doi:10.1016/j.neuroimage.2020.117126
* **Content:** 64 / 128 / 256 / 512 / 1024 **probabilistic** components.
* **Already in the project, and heavily used:** `difumo256_*`, `difumo512wb`,
  and the derived `difumo19_blocks` atlas (19 Yeo-7 blocks, 444 components).

**Why it is not a core cortical candidate:**

* It is **probabilistic and 4D**, not a discrete label volume. Every
  connectivity measure in this pack is defined on discrete parcels; a
  probabilistic atlas needs a different extraction model, not just a different
  file.
* It is **not cortex-only** — it spans subcortical and cerebellar components,
  which is exactly why the project already derives network-level blocks from it.
* It has no official fsLR32k / fsaverage release in the same shape as the CBIG
  parcellations.
* It is already the project's whole-brain workhorse; staging it again as a
  "cortical candidate" would add nothing.

---

## Summary table

| Atlas | Cortical-only? | Discrete labels? | Official fsLR32k + fsaverage? | Group (not individual)? | Licence constraint |
|---|---|---|---|---|---|
| CAB-NP | no (cortex + subcortex) | yes | yes | yes | non-commercial only |
| Brainnetome 246 | no (210 + 36 subcortical) | yes | third-party redistribution only | yes | check authors' terms |
| Kong MS-HBM 2019/2022 | yes | yes | individual releases | **no** | MIT (CBIG) |
| Yeo 2011 | yes | yes (networks) | yes | yes | MIT (CBIG) |
| DiFuMo | no | **no** (probabilistic) | no | yes | check authors' terms |
