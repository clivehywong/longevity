# Cortical atlas selection pack (staged, not activated)

**Status: prepared for later user selection. Nothing here is activated.**
No app config, code, registry or atlas registry was edited; no analysis was
run; no subject data was read; nothing was committed.

This directory documents a staged candidate set of **cortical** parcellations
under `atlases/cortical/<atlas-id>/`. The sibling lane for subcortical
candidates lives in `docs/developer/atlas-preparation/subcortical/`.

---

## 0. Reproduction environment

No path in this pack's tooling is hard-coded to a user home or a live checkout.
Set these once and reuse them for every command below:

```bash
export CORTICAL_PACK_ROOT="$PWD"          # repo root containing atlases/ and docs/
export LIVE_CHECKOUT=/path/to/longevity   # live checkout, opened READ-ONLY
export FSLDIR=/path/to/fsl                # only needed to re-verify the FSL reference
export BALSA_DOWNLOADS=/path/to/downloads # only needed to re-stage the native BALSA entries
export PY="${CORTICAL_PACK_ROOT}/.venv/bin/python"   # nibabel/nilearn interpreter
```

`LIVE_CHECKOUT` and `BALSA_DOWNLOADS` have no defaults — the scripts that read
them fail with an actionable message if they are unset. See
`tmp/scripts/cortical_pack/paths.py`.

---

## 1. What is staged

| Atlas id | Atlas | Parcels | Variants staged |
|---|---|---|---|
| `schaefer2018-200` | Schaefer 2018 local-global | 200 | Yeo 7 networks, Yeo 17 networks |
| `schaefer2018-400` | Schaefer 2018 local-global | 400 | Yeo 7 networks, Yeo 17 networks |
| `yan2023-homotopic-400` | Yan 2023 homotopic local-global | 400 | Yeo 7, Yeo 17, Kong 2022 17 networks |
| `glasser-hcpmmp1-360` | Glasser / HCP-MMP1 multi-modal | 360 | native BALSA `CorticalAreasAndSubRegions_dil` **and** XCP-D redistribution |
| `gordon-333` | Gordon 2016 resting-state | 333 | native BALSA `Gordon333_FreesurferSubcortical` **and** XCP-D redistribution |

**Current size (measured, not a fixed figure):** see `pack_size` in
`validation-report.json`, which the validator recomputes on every run. At the
last validation it was **45,538,202 bytes (43.4 MiB) across 135 files**. The
number changes whenever the pack changes, so read it from the report rather
than from this sentence:

```bash
"$PY" -c "import json;print(json.load(open(
  'docs/developer/atlas-preparation/cortical/validation-report.json'
))['pack_size'])"
du -sb atlases/cortical        # independent cross-check
```

Per-atlas layout:

```
atlases/cortical/<atlas-id>/
  source/      official or public upstream downloads (raw URLs, pinned refs)
  reused/      files copied read-only from the live checkout
  labels/      machine-readable label inventory (labels.json + labels.tsv)
  qc/          small ortho overlays for the discrete volumetric atlases
  manifest.json  source URL / release / licence / checksums / blockers / space
atlases/cortical/_shared/            QC background template + project dilated
                                     MNI mask + trusted reference registry
atlases/cortical/_quarantine/        quarantined declaration mismatches
```

`atlases/` is git-ignored in this repository (`.gitignore` line 12), so the
staged assets are working-tree artefacts; only this documentation directory is
tracked. That is intentional for a selection pack — promote the chosen files
into a tracked location as a separate, reviewed step.

---

## 2. Counts, spaces and formats

Counts per atlas, as recorded by the validator in `validation-report.json`:

| Atlas id | NIfTI | CIFTI dlabel | CIFTI dscalar | FreeSurfer `.annot` | Text (LUT / TSV / CSV / JSON) |
|---|---|---|---|---|---|
| `schaefer2018-200` | 4 | 2 | 2 | 4 | 12 |
| `schaefer2018-400` | 4 | 2 | 2 | 6 | 12 |
| `yan2023-homotopic-400` | 3 | 3 | 3 | 6 | 12 |
| `glasser-hcpmmp1-360` | 2 | 2 | 0 | 2 | 4 |
| `gordon-333` | 2 | 2 | 0 | 0 | 4 |

The Schaefer NIfTI counts include both the official `FSLMNI152` source volumes
and the reused project `MNI152NLin6Asym` derivatives; the Schaefer-400 and
Glasser `.annot` counts include the reused copies. The Glasser and Gordon
`dlabel` counts include **both** the native BALSA artifact and the public
XCP-D redistribution.

The native Gordon file is a **grayordinate** file (cortex plus 19 subcortical /
cerebellar volume structures), not a cortex-only surface file; the validator
records `has_volume_data` and the volume structure list explicitly.

Spaces present:

* **MNI152 2 mm** — official CBIG `FSLMNI152` volumes (stored **LAS**) and, for
  Schaefer, the project `MNI152NLin6Asym` derivatives (stored **RAS**).
* **MNI152NLin6Asym 2 mm** — XCP-D `res-2` `dseg` volumes and the project
  `*_MNI152NLin6Asym_2mm` derivatives (stored **RAS**).
* **fsLR32k** — dense label and dense scalar CIFTI files (32492 vertices per
  hemisphere).
* **fsaverage (FreeSurfer 5.3)** — 163842-vertex annotations.

No GIFTI files are staged. Surface QC rendering is therefore not produced; if
it is wanted, add the CBIG `data/templates/surface/fs_LR_32k/` meshes and the
fsaverage surfaces in a follow-up step.

---

## 3. Validation

`script/validate_cortical_atlas_pack.py` is the reusable, family-specific
validator. Current result:

* **184 checks, 0 failures, 2 warnings.**
* The two warnings are expected and documented: 270/400 (`yeo7`) and 153/400
  (`yeo17`) Yan2023 parcel names do not join to the official Yeo2011 glossary.
  Those names are recorded verbatim; **no mapping is inferred**.

What the validator checks:

* **Template space.** Every NIfTI is classified `validated_native`,
  `validated_transformed`, `requires_transform` or `blocked` against trusted
  reference images. Shape, voxel size, world bounding box, affine relation to
  the reference, and `sform`/`qform` codes are all measured. Paths and BIDS
  entities are recorded as declarations only and are never used as proof. See
  `space-validation.md`.
* NIfTI: grid, voxel size, storage orientation, dtype, integer labels, exact
  label set (`0..N`), NaN, and coverage against the project dilated MNI mask.
* CIFTI `.dlabel.nii`: `LabelAxis`, brain-model structures, fsLR32k mesh
  vertex counts, label-table size, labels actually used.
* CIFTI `.dscalar.nii`: axis types, rows, maps.
* FreeSurfer `.annot`: vertex count, colour table, names.
* Cross-representation consistency: official lookup table ↔ CIFTI label table
  ↔ fsaverage annotation names ↔ volumetric label set.
* Cross-variant parcel geometry (order-independent), confirming that the
  released network orders cover identical parcels and differ only in naming.
* Homotopic correspondence on the symmetric fsLR32k mesh, with the
  non-homotopic Schaefer parcellation as a control.
* Orientation relationship between the official LAS volumes and the project
  RAS derivatives.
* Surface assets record mesh and density and are never described as MNI
  volumes.

Regenerate (see §0 for the environment variables):

```bash
"$PY" script/validate_cortical_atlas_pack.py
"$PY" script/validate_cortical_atlas_pack.py --atlas gordon-333 --no-qc
"$PY" script/validate_cortical_atlas_pack.py \
    --audit-live-atlases "$LIVE_CHECKOUT/atlases"
```

Reports: `validation-report.md`, `validation-report.json`,
`live-atlas-space-audit.md`, `live-atlas-space-audit.json`.

Regression tests (42 total, both skip when the git-ignored pack is absent):

| File | Tests | Covers |
|---|---|---|
| `tests/atlas_preparation/cortical/test_cortical_atlas_pack_space.py` | 29 | space classification, references, quarantine, surface mesh/density |
| `tests/atlas_preparation/cortical/test_balsa_native_fslr32k.py` | 13 | native BALSA geometry, label tables, XCP-D comparison, verified Gordon index map |

```bash
"$PY" -m pytest tests/atlas_preparation/cortical/ -p no:cacheprovider -q
```

---

## 4. Provenance findings worth knowing before selecting

1. **Schaefer official volume vs project derivative.** The official CBIG
   `*_FSLMNI152_2mm.nii.gz` files are stored **LAS** (affine `x = -2i + 90`);
   the project `*_MNI152NLin6Asym_2mm.nii.gz` derivatives are stored **RAS**
   (`x = 2i - 90`). The two arrays are **identical after an x-axis flip**, so
   they are the same world-space parcellation, but a naive array comparison
   fails. The project's "nearest-neighbour resample" was effectively an
   orientation change, not an interpolation.
2. **The project dilated MNI mask is LAS**, i.e. it matches the CBIG grid, not
   the RAS template grid. Anything compared voxel-wise against the mask has to
   go through world space.
3. **Glasser and Gordon project derivatives are voxel-identical** to the XCP-D
   `res-2` `dseg` sources (`*_MNI152NLin6Asym_2mm` vs
   `tpl-MNI152NLin6Asym_atlas-*_res-2_dseg.nii.gz`).
4. **The live checkout's Schaefer assets are byte-identical to the official
   CBIG release**: the 200/400 `FSLMNI152_2mm` volumes, the `*_order.txt` label
   files and the Schaefer-400 fsaverage annotations all match the pinned tag
   by sha256.
5. **The live checkout's Glasser fsaverage annotations are byte-identical to
   `canlab/Neuroimaging_Pattern_Masks`** (`src/lh.HCP-MMP1.annot`,
   `src/rh.HCP-MMP1.annot`). They are a third-party redistribution, not an HCP
   artefact.
6. **Schaefer 200/400 label names were changed by CBIG release v0.14.3**
   (`Update_20190916`). `Update_20190916_component_name_changes.csv` has 193
   rows and `Update_20190916_component_number_changes.csv` has 90 rows that
   affect the 200- and 400-parcel resolutions; only
   `Update_20190916_network_changes.csv` leaves them untouched (0 rows). Do not
   assume equivalence with pre-v0.14.3 copies.
7. **AtlasPack is a different release.** PennLINC/AtlasPack builds its 4S
   atlases from `Schaefer2018v0143`. No equivalence between that label set and
   the pinned CBIG tag is asserted here, and none should be assumed.
8. **Homotopy is measurable in the staged files.** On the symmetric fsLR32k
   mesh, Yan2023 left parcel *k* vs right parcel *k+200* gives mean Dice
   **0.836** (min 0.486, max 0.944), identical across all three released
   network orders. The Schaefer control gives mean Dice 0.037–0.126, i.e. the
   Schaefer parcellation is not homotopic.

Every cross-file claim above is recomputed by
`tmp/scripts/cortical_pack/provenance_observations.py` and written to
`provenance-observations.json`, so the numbers can be re-checked rather than
trusted.

```bash
LIVE_CHECKOUT=/path/to/longevity \
    "$PY" tmp/scripts/cortical_pack/provenance_observations.py
```

### Template space

Template assignment is **measured**, never taken from a path, directory or BIDS
entity. Full method, results, quarantine and unresolved issues:
**`space-validation.md`**.

* All 15 pack NIfTIs: **0 `blocked`, 0 `requires_transform`**; 11
  `validated_native`, 4 `validated_transformed`.
* Trusted references: TemplateFlow `MNI152NLin6Asym` res-02 and
  `MNI152NLin2009cAsym` res-02 (each MD5-verified against its S3 ETag), plus
  the FSL MNI152 2 mm mask (sha256-verified against the FSL install).
* `LongevitySchaefer200` is **quarantined**: it lives in a
  `tpl-MNI152NLin2009cAsym` path but is measured on the `MNI152NLin6Asym`
  2 mm grid. A byte-exact prepared copy is staged under
  `atlases/cortical/_quarantine/longevity-schaefer200/` with a name derived
  from the measured geometry. **The live source was not modified.** All
  Schaefer-400 analogues were checked and are space-clean.
* Read-only live audit: 87 files → 30 `validated_native`, 56 `blocked`
  (no trusted reference for their grid), 1 `requires_transform`.

---

## 5. How the pack was assembled

Session-only helpers (git-ignored, under `tmp/scripts/cortical_pack/`). All of
them read their paths from `paths.py`, so none hard-codes a user home or a
live checkout:

| Script | Purpose |
|---|---|
| `paths.py` | reproduction paths (`CORTICAL_PACK_ROOT`, `LIVE_CHECKOUT`, `FSLDIR`); `require_live()` fails with an actionable message when the live checkout is unset |
| `fetch_sources.py` | targeted raw-file downloads from the pinned upstream refs; writes `fetch-manifest.json` |
| `stage_reused.py` | read-only copies from `$LIVE_CHECKOUT`; writes `reuse-manifest.json` |
| `stage_space_provenance.py` | stages the trusted template references (upstream-MD5 verified) and the quarantined derivative; writes `references.json` and the quarantine manifest |
| `stage_balsa_native.py` | extracts **only** the two named native BALSA archive entries into `source/balsa-fslr32k/`; verifies archive sha256, entry CRC32 and extracted sha256; writes `balsa-native-manifest.json` |
| `build_manifests.py` | per-atlas `manifest.json` from the fetch / reuse / BALSA manifests, annotated with space status / mesh / density |
| `provenance_observations.py` | recomputes every cross-file claim; writes `provenance-observations.json` |

```bash
"$PY" tmp/scripts/cortical_pack/fetch_sources.py
LIVE_CHECKOUT=/path/to/longevity "$PY" tmp/scripts/cortical_pack/stage_reused.py
LIVE_CHECKOUT=/path/to/longevity FSLDIR=/path/to/fsl \
    "$PY" tmp/scripts/cortical_pack/stage_space_provenance.py
BALSA_DOWNLOADS=/path/to/downloads \
    "$PY" tmp/scripts/cortical_pack/stage_balsa_native.py
"$PY" tmp/scripts/cortical_pack/build_manifests.py
```

Downloads were targeted `raw.githubusercontent.com` files only — no repository
clones. The authoritative counts and byte totals are in `fetch-manifest.json`
(`n_jobs`, `n_bytes`); they are regenerated, not restated here.

Pinned upstream refs:

| Source | Ref | Licence |
|---|---|---|
| `ThomasYeoLab/CBIG` Schaefer2018_LocalGlobal | tag `v0.33.1-Schaefer2018_add_centroids`, commit `1735ecc7c2e91ceac51f5e3da31d2ef59c8856ae` | MIT |
| `ThomasYeoLab/CBIG` Yan2023_homotopic | tag `v0.29.5-Yan2023-add-centroids`, commit `e629fa17180f1e02cb507e1d852ea7a1aaf23544` | MIT |
| `PennLINC/xcp_d` | tag `0.7.3` | repo BSD 3-Clause; **atlas content licence recorded by XCP-D as "unknown"** |

Upstream READMEs and licence files are staged under `sources/`.

---

## 6. What is blocked

See `blockers.md`. **Nothing is blocked any more** — both original BALSA
blockers were resolved by an authenticated download, and the native fsLR32k
dense labels for Glasser and Gordon are staged and validated.

One item remains deliberately **unmapped** rather than blocked: the native
Glasser file is the `CorticalAreasAndSubRegions_dil` variant and is *not* the
same parcellation as the XCP-D redistribution, so no index map is asserted
between them. The Gordon index map **is** verified — see `blockers.md`.

---

## 7. What is deliberately not done

* No atlas is activated, registered or referenced from any app config.
* No subject data was read; no HPC job was submitted; no analysis was run.
* No commits.
* CAB-NP, Brainnetome, Kong MS-HBM, Yeo 2011 and DiFuMo were **not**
  downloaded — see `non-core-comparison.md` for the metadata-only rationale.
