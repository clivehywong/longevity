# FastSurfer / FreeSurfer ASEG references (native subject anatomy)

Staged under `atlases/subcortical/freesurfer-fastsurfer-aseg/source/`.
**Reference files only** — no toolchain, no container, no subject data was
installed or read.

## Versions (and how they were established)

| Component | Version | Evidence |
|---|---|---|
| FreeSurfer | **7.3.2** | the project-pinned fMRIPrep image is `fmriprep-25.2.5.simg` (`neuconn_app/config/longevity_config.yaml`); `Dockerfile.base` at fMRIPrep tag `25.2.5` downloads `freesurfer-linux-ubuntu22_amd64-7.3.2.tar.gz` |
| FastSurfer | **2.5.4** | `fastsurfer: "/home/clivewong/software/fastsurfer-cu128-v2.5.4.sif"` in the project config; LUTs staged from tag `v2.5.4` |

**Version verification caveat.** These are *declared* versions taken from the
project configuration and from upstream build files. No container was run, no
FreeSurfer/FastSurfer binary was executed, and **no real subject output was
opened** — the live checkout does contain
`derivatives/preprocessing/fastsurfer/sub-*/` outputs, and they were
deliberately not inspected (no real subject data in this lane). Whether the
pinned images really contain those versions, and whether existing outputs were
produced by them, is **unverified here**.

Separately, the project handoff records that FastSurfer 2.6.1 exists and
documents a rare severe surface-collapse issue affecting 2.5.0–2.6.0, and that
any upgrade requires a separate review plus triage of existing 2.5.4 outputs.
Nothing in this pack changes that.

## What is staged

`source/freesurfer-7.3.2/`

| File | Purpose |
|---|---|
| `FreeSurferColorLUT.txt` | the canonical FreeSurfer colour/label table (1 436 parsed entries) |
| `ASegStatsLUT.txt` | ASEG statistics lookup |
| `SubCorticalMassLUT.txt` | subcortical mass lookup |
| `HippoSF_compressionLookupTable.txt` | hippocampal-subfield / amygdala-nuclei label compression table (40 lines) |
| `ThalamicNuclei_compressionLookupTable.txt` | thalamic-nuclei label compression table (66 lines) |
| `hypothalamic_subunits_LUT.txt` | hypothalamic subunit LUT (10 lines) |
| `LICENSE.txt` | FreeSurfer licence |

`source/fastsurfer-2.5.4/`

| File | Purpose |
|---|---|
| `FastSurfer_ColorLUT.tsv` | labels produced by the FastSurfer VINN segmentation |
| `FastSurferCNN_FreeSurferColorLUT.txt` | the FreeSurfer LUT **bundled with FastSurfer 2.5.4** |
| `CerebNet_ColorLUT.tsv` | cerebellar lobule labels (29 rows) |
| `HypVINN_ColorLUT.txt` | hypothalamus / optic-tract / mammillary labels |
| `reduce_to_aseg.py` | the official fast-label → ASEG mapping code |
| `LICENSE`, `doc_overview_license.rst` | FastSurfer licence |

## ASEG subcortical labels available for native-subject anatomy

All of the following exist in the FreeSurfer 7.3.2 LUT (checked
programmatically; none missing):

`Left/Right-Thalamus`, `Left/Right-Caudate`, `Left/Right-Putamen`,
`Left/Right-Pallidum`, `Left/Right-Hippocampus`, `Left/Right-Amygdala`,
`Left/Right-Accumbens-area`, `Left/Right-VentralDC`, `Brain-Stem`,
`Left/Right-Cerebellum-Cortex`, `Left/Right-Cerebellum-White-Matter`,
`Left/Right-Substancia-Nigra`.

The FastSurfer VINN colour LUT covers the same subcortical set with the same
ids for the ASEG-equivalent structures (`10/49` thalamus, `11/50` caudate,
`12/51` putamen, `13/52` pallidum, `16` brain-stem, `17/53` hippocampus,
`18/54` amygdala, `26/58` accumbens, `28/60` ventral DC), plus cortical labels.

**Spelling trap:** FreeSurfer spells the substantia nigra
`Left-Substancia-Nigra` (id 27) and `Right-Substancia-Nigra` (id 59). Any
label-matching code that expects "Substantia" will silently miss both.

## Downstream hippocampus / amygdala / thalamus compatibility

**Hippocampus and amygdala.**

- FastSurfer produces FreeSurfer-compatible `aseg`/`aseg.stats` labels for whole
  hippocampus (17/53) and whole amygdala (18/54). It does **not** produce
  hippocampal subfields or amygdala nuclei: the FastSurfer v2.5.4 tree contains
  `FastSurferCNN`, `CerebNet`, `HypVINN`, `CorpusCallosum` and `recon_surf`, and
  `doc/overview/modules/index.rst` lists only the **CC** (corpus callosum) and
  **LIT** (lesion inpainting, experimental) modules. No hippocampal-subfield or
  thalamic-nuclei module exists in that release.
- FreeSurfer 7.3.2 provides the subfields through `HippoSF`
  (`segmentSubjectT1…`, `SegmentSubfieldsT1Longitudinal`) and, from 7.3, the
  python `segment_subregions hippo-amygdala` reimplementation; the label
  compression table is staged so label ids can be interpreted without the
  toolchain. Running it requires a full `recon-all` subjects directory.

**Thalamus.**

- FreeSurfer 7.3.2 `segmentThalamicNuclei.sh` requires a MATLAB Runtime
  (`checkMCR.sh` is the first thing it calls) and a recon-all-processed subject;
  `segment_subregions thalamus` (7.3+) is the python route. The atlas data ships
  inside the FreeSurfer distribution, not in the source repository, so only the
  lookup table is staged.

**Hypothalamus.**

- FastSurfer's `HypVINN` covers hypothalamus subunits, mammillary bodies, optic
  nerves/tracts, chiasm, fornix, anterior commissure, epiphysis, hypophysis,
  infundibulum and — note — **globus pallidus labels 13/20**. FreeSurfer 7.3.2
  has a separate `mri_segment_hypothalamic_subunits` LUT (staged).

## LUT divergence: FastSurfer's bundled FreeSurfer LUT ≠ FreeSurfer 7.3.2

This is the compatibility finding that matters most:

| | entries |
|---|---|
| FreeSurfer 7.3.2 `distribution/FreeSurferColorLUT.txt` | 1 436 |
| FastSurfer 2.5.4 `FastSurferCNN/config/FreeSurferColorLUT.txt` | 1 791 |

- **357 ids exist only in the FastSurfer copy**, including hippocampal subfield
  entries (`Prosubiculum` 230, `SubiculumU` 278), brainstem nuclei
  (`Brainstem-inferior-colliculus` 7100, `Brainstem-cochlear-nucleus` 7101),
  locus coeruleus (`Left/Right-Locus-Coeruleus` 75/76), vermis areas (183/184),
  cortical layer labels (270–281), hypothalamus subunits (801/802) and
  amygdala-nuclei entries (7009/7010).
- **2 ids exist only in FreeSurfer 7.3.2**: 7301 `Left-LC`, 7401 `Right-LC`.
- **3 ids have different names** in the two files:

  | id | FreeSurfer 7.3.2 | FastSurfer 2.5.4 copy |
  |---|---|---|
  | 33 | `Left-lOg` | `Left-aOg` |
  | 34 | `Left-aOg` | `Left-WMCrowns` |
  | 66 | `Right-aOg` | `Right-WMCrowns` |

Consequence: **label ids are not portable between the two LUTs.** Any script
that reads FastSurfer output and looks up names in a FreeSurfer 7.3.2 LUT (or
vice versa) can silently mislabel three structures and will not find 357 others.
Pin one LUT per pipeline and record which one was used.

## What this pack deliberately does not do

- No FreeSurfer/FastSurfer installation, no container pull, no MATLAB Runtime.
- No subject-level segmentation, no `aseg.stats` parsing, no re-run.
- No claim that any existing derivative output is correct or version-consistent.
