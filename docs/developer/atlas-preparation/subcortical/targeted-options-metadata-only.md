# Targeted specialist options — metadata only

**Nothing here was downloaded.** No toolchain, container, atlas archive or
subject data was fetched for any item on this page. The purpose is to record the
official source, the licence and the reason each option is *not* part of the
core subcortical selection, so a later decision does not have to re-derive it.

Date of the checks: 2026-12-19.

---

## 1. HIPS-THOMAS / sTHOMAS

| | |
|---|---|
| Official repository | <https://github.com/thalamicseg/hipsthomasdocker> |
| Container | `anagrammarian/sthomas` on Docker Hub (~17 GB); apptainer/singularity `.sif` also offered |
| Licence | **Proprietary.** "© Copyright Manoj Saranathan, Julie Vidal 2023 2024 2025. All rights reserved." plus a University-of-Arizona AS-IS / no-warranty / indemnity disclaimer; research-use-only warning; not FDA-reviewed |
| Papers | Su et al. 2020 (THOMAS); Vidal et al. 2024 (HIPS); Saranathan et al. 2025, *Human Brain Mapping* 46(14):e70350, <https://doi.org/10.1002/hbm.70350> (sTHOMAS) |
| Structures | 11 thalamic nuclei + mammillothalamic tract, plus caudate, accumbens, GPe, GPi, putamen, whole GP, claustrum, red nucleus, amygdala, habenula; CL nucleus provided separately (overlapping provenance) |

Why not core: the licence is not an open licence — no redistribution grant, no
modification grant — so nothing derived from it can live in a shared repository
or be shipped to a cluster as part of a project image. The container is ~17 GB
and Docker-first. Coverage gaps for this study: **no subthalamic nucleus and no
substantia nigra** (iron-sensitive structures deliberately omitted), and
hippocampus/ventricles/mammillary bodies are described as "coming very soon".
The pipeline also synthesises white-matter-nulled contrast from T1 (HIPS), which
is a modelling step that would need its own validation.

## 2. HippUnfold

| | |
|---|---|
| Official repository | <https://github.com/khanlab/hippunfold> (BIDS App) |
| Licence | **MIT** (repo and Zenodo record) |
| Docs | <https://hippunfold.readthedocs.io> / <https://hippunfold.khanlab.ca> |
| Paper | Khan A, DeKraker J, Haast R. *Automated hippocampal unfolding for morphometry and subfield segmentation with HippUnfold.* eLife (2022). <https://elifesciences.org/articles/77945> |
| Requirements | Snakemake/snakebids workflow; dependencies are containerised (Singularity/Docker) or installed via pixi; nnU-Net inference; 30–60 min per subject on a desktop |
| Output | volumetric subfield segmentations (`desc-subfields`, default atlas `multihist7`/BigBrain), inner/midthickness/outer + dentate surfaces, Laplace/equivolume coordinates, morphometry, QC report |

Why not core: it is a **workflow**, not an atlas — adopting it means a new
pipeline lane with its own QC, containers, storage and failure modes, for
hippocampus only. It is designed for sub-millimetre (often T2-weighted) input;
the study's T1w is 0.9 mm isotropic with two runs per session, so the benefit over
the existing FreeSurfer subfield route is unproven for this dataset. The
subfield definitions come from BigBrain histology rather than from the project's
existing parcellations, so results would not be comparable with current
hippocampus nodes without a bridging analysis.

## 3. FreeSurfer thalamic nuclei

| | |
|---|---|
| Official source | FreeSurfer 7.3.2 `ThalamicNuclei/` (staged lookup table only) |
| Licence | FreeSurfer licence (`LICENSE.txt`, staged) |
| Entry points | `segmentThalamicNuclei.sh` (MATLAB Runtime — the script calls `checkMCR.sh` first, and requires a recon-all-processed subject) or, from FS 7.3, `segment_subregions thalamus` (python reimplementation, T1 only) |
| Output | 25 thalamic nuclei per hemisphere from a probabilistic atlas built on histological data |

Why not core: it needs a **MATLAB Runtime** (or the 7.3+ python route) plus a
complete `recon-all` subjects directory — i.e. a toolchain and an existing
FreeSurfer stream, which is exactly what this lane was told not to install. It is
also a *subject-native* segmentation, not a template atlas, so it cannot be
staged as a node set in MNI space; adopting it would create a second, native-space
analysis path. The staged `ThalamicNuclei_compressionLookupTable.txt` is enough
to interpret label ids if outputs ever appear.

## 4. Brainstem Navigator

| | |
|---|---|
| Official source | NITRC project `brainstemnavig` — <https://www.nitrc.org/projects/brainstemnavig> |
| DOI | <https://doi.org/10.25790/bml0cm.96> |
| Releases | v1.1 (2026-11-10) `BrainstemNavigator1.1.zip` 348 MB; v1.0 (2024-10-08) 85 MB; v0.9 (2022-01-02) 54 MB |
| Licence | **Brainstem Navigator License** — non-commercial research use only; verbatim copies allowed *within your organization*; **"YOU MAY NOT DISTRIBUTE COPIES"** of the atlas labels/templates or derivatives to others outside your organization; attribution required; MGH disclaims all liability |
| Content | 31 brainstem nuclei (+11 subnuclei) and 3 diencephalic nuclei (+2 subnuclei), from 7 T multi-contrast in-vivo segmentation; IIT and MNI space; v1.1 adds a functional-image coregistration script and IIT↔MNI transforms |
| Lab | <https://brainstemimaginglab.martinos.org/research/> |

Why not core: the **no-redistribution clause** makes it unusable inside a
project repository that is shared beyond one organisation, and it is
non-commercial-only. The atlas is 7 T-derived and brainstem-focused, which is
outside the study's current hypotheses, and the releases are large (85–348 MB)
with a NITRC download gate.

## 5. FOCUS

| | |
|---|---|
| Official site | <https://focusatlas.org/> |
| Paper | Friedrich H, Horn A, et al. *A precise atlas of the human subcortex.* Neuron (2026) — <https://www.cell.com/neuron/fulltext/S0896-6273(26)00854-8> |
| Content | 180 anatomical segmentations (85 bilateral + 10 midline) and 77 curated fibre pathways, defined at **100 µm** on an ex-vivo 7 T MRI, registered to **MNI152NLin2009bAsym** |
| Licence | **MGB Open Access License 1.0** — copyleft, **non-commercial academic use only**; the download is gated behind a form (name, e-mail, institution, country) and explicit acceptance of the licence |
| Tooling | Lead-DBS; WarpDrive and CurveToBundle 3D Slicer modules (<https://github.com/netstim/SlicerNetstim>) |

Why not core: the download requires **interactive registration and licence
acceptance**, so it cannot be fetched or re-fetched automatically, and the
copyleft non-commercial licence constrains redistribution of the atlas and of
derivatives. The 100 µm definition set and the refined 7 T template are very
large, and the intended route into subject space is Lead-DBS/WarpDrive warps,
which is a different toolchain from the project's fMRIPrep/XCP-D/QSIRecon stack.
Reference space is **2009b**Asym, not the project's 2009c or NLin6.

---

## Summary of the licence picture

| Option | Licence | Redistributable in a shared repo? |
|---|---|---|
| Tian / Melbourne Subcortex 3T | custom, citation required | yes, with citation |
| 4S (AtlasPack) | CC BY-ND overall (MIT / CC BY-SA 4.0 / HCP / CC BY-ND components) | yes, but **no derivatives** of the atlas |
| CIT168 probabilistic | MIT declared by AtlasPack; no licence field on NeuroVault records | yes per AtlasPack's declaration; re-check before redistribution |
| Brainnetome 246 | non-commercial, attribution + share-alike | research use only |
| FastSurfer / FreeSurfer LUTs | FastSurfer / FreeSurfer licences | reference files only |
| HIPS-THOMAS | proprietary, all rights reserved | **no** |
| HippUnfold | MIT | yes (workflow, not an atlas) |
| FreeSurfer thalamic nuclei | FreeSurfer licence | needs toolchain; native space only |
| Brainstem Navigator | non-commercial, **no redistribution outside the organisation** | **no** |
| FOCUS | MGB Open Access License 1.0, copyleft, non-commercial, gated download | **no** (not automatically) |
