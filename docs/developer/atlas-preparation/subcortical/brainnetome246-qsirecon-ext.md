# Brainnetome 246 — sensitivity atlas, and the QSIRecon `Ext` distinction

Staged under `atlases/subcortical/brainnetome246/`.
Sources and licence: [`sources-and-licenses.md`](sources-and-licenses.md) §5.

## What is staged (reused from the live checkout, read-only)

| Path | Origin |
|---|---|
| `source/BN_Atlas_246_2mm.nii.gz` | official Brainnetome 2 mm volume (91×109×91, LAS, uint8) |
| `source/BN_Atlas_246_LUT.txt` | official label/colour LUT |
| `source/BNA_subregions.xlsx` | official subregion workbook (names, descriptions, MNI coordinates) |
| `source/subregion_func_network_Yeo.csv` | official Yeo 7/17-network annotation |
| `project/BN_Atlas_246_MNI152NLin6Asym_2mm.nii.gz` | project nearest-neighbour resample onto the project NLin6 2 mm grid |
| `project/BN_Atlas_246_labels.tsv` | project harmonised labels (index, name, hemisphere, region, Yeo 7/17, RGBA) |
| `project/brainnetome_validation.json`, `project/README_live.md` | the live provenance/QC records |

## Counts and subcortical block

- 246 labels in both the official volume and the project NLin6 volume; no label
  missing after resampling.
- **36 subcortical labels are indices 211–246** (210 cortical are 1–210):

  | indices | structure family | labels |
  |---|---|---|
  | 211–214 | amygdala | `mAmyg`, `lAmyg` (L/R) |
  | 215–218 | hippocampus | `rHipp`, `cHipp` (L/R) |
  | 219–230 | basal ganglia | `vCa`, `GP`, `NAC`, `vmPu`, `dCa`, `dlPu` (L/R) |
  | 231–246 | thalamus | `mPFtha`, `mPMtha`, `Stha`, `rTtha`, `PPtha`, `Otha`, `cTtha`, `lPFtha` (L/R) |

- Smallest subcortical label at 2 mm: **86 voxels**; no label under the 20-voxel
  "tiny" threshold. Brainnetome's subcortical block is coarse enough to survive
  2 mm comfortably, which is why it is a reasonable *sensitivity* atlas rather
  than a nuclei atlas.
- QC: `qc/brainnetome_subcortical_211_246_ortho.png` (36 labels only).
- Exact inventory: `label-inventories/brainnetome246_labels.tsv` (index, name,
  hemisphere, region, Yeo 7/17, subcortical flag, voxel counts in both volumes,
  tiny flag).

## Licence (non-commercial)

From the official download page: free of charge for researchers at colleges,
universities, not-for-profit foundations and similar institutions, **subject to
proper attribution and an agreement to share alike, for non-commercial purposes
only**; commercial use requires a separate licence from the Brainnetome Center.
The GitHub mirror carries no licence file. This is compatible with the study's
research use but is a constraint on any redistribution or commercial reuse, and
it is a stronger restriction than the MIT/CC-BY licences of the other staged
sources.

## QSIRecon: plain `Brainnetome246` vs `Brainnetome246Ext`

The project pins `qsirecon: "/home/clivewong/software/qsirecon-1.2.0.sif"`.
QSIRecon's own documentation at tag **1.2.0** (`docs/builtin_workflows.rst`,
"Atlases") lists the built-in atlases as:

```
--atlases 4S156Parcels 4S256Parcels 4S456Parcels Brainnetome246Ext AICHA384Ext Gordon333Ext AAL116
```

with the descriptions:

- `Brainnetome246Ext`: *Fan et al., extended with subcortical parcels.*
- `AICHA384Ext` / `Gordon333Ext`: same "extended with subcortical parcels" note.
- `AAL116`: Tzourio-Mazoyer et al.

So:

1. **The staged plain 246-region volume is not QSIRecon's `Brainnetome246Ext`.**
   QSIRecon's variant is the Brainnetome cortical parcellation *plus* additional
   subcortical parcels from another source. Node counts, node order and node
   names therefore differ from `BN_Atlas_246_*`.
2. **The `Ext` composition was not verified here.** The QSIRecon atlas set is
   distributed as a Box archive (`https://upenn.box.com/shared/static/5k1tvg6soelxdhi9nvrkry6w0z49ctne.xz`),
   not a versioned public URL, and was not downloaded. Nothing in this pack
   states how many nodes `Brainnetome246Ext` has or which subcortical parcels it
   adds.
3. Older QSIPrep/QSIRecon (0.23.x) used the plain `brainnetome246` name, and the
   QSIPrep paper describes "the brainnetome atlas (264 regions)" — an
   inconsistency with the 246-region atlas that is noted here but not resolved.
4. QSIRecon's default atlas template is `MNI152NLin2009cAsym`
   (`qsirecon.utils.atlases.DEFAULT_ATLAS_TEMPLATE`); custom atlases must be
   registered to a TemplateFlow template, and older docs additionally required
   LPS+ orientation with a zeroed sform. The staged project Brainnetome volume
   is **NLin6 / RAS**, so it is not directly usable as a QSIRecon custom atlas
   without a 2009c copy and the expected orientation.

## 442 status — explicitly not a validated QSIRecon integration

Checked in this lane:

- The live QSIRecon atlas store
  (`derivatives/preprocessing/qsirecon/atlases/`) contains **only**
  `atlas-4S456Parcels`, `atlas-Buckner7Cereb`, `atlas-DiFuMo19` and
  `atlas-ZonesCereb`. There is **no** 442-parcel atlas there.
- The worktree's `.github/connectivity_config.yaml` contains no 442 / longevity442
  atlas entry.
- The 442 atlas exists only as the volumetric file
  `atlases/tian/LongevitySchaefer400TianCer_MNI152NLin6Asym_2mm*.nii.gz` plus
  the scripts that build and consume it.

Therefore nothing in this pack may be read as "the 442 atlas is a validated
QSIRecon integration". If a 442 QSIRecon atlas YAML is produced later, it needs
its own validation, and the Tian label names it would carry must come from the
official nomenclature (not from XCP-D's `atlas-Tian` TSV, which has three name
deviations — see [`tian-melbourne-subcortex-3t.md`](tian-melbourne-subcortex-3t.md)).
