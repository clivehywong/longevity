# Validation report

All validation ran in this worktree through the shared heavy helper
(`/tmp/opencode/.test-claims/claim.sh <python> <script>`), so no two lanes
collided on the heavy slot. No test suite of the project was executed — this
lane is data preparation, and running the project's pytest/e2e suites would
have been out of scope and would have touched unrelated state.

## Runs

| # | Script (session-only, `tmp/scripts/subcortical_pack/`) | Result |
|---|---|---|
| 1 | `validate_pack.py` | 43 checks, **42 pass, 1 fail** — the failure is an upstream XCP-D label-name discrepancy, not a staging defect |
| 2 | `validate_atlaspack.py` | 9 checks, **8 pass, 1 fail** — the failure is an upstream AtlasPack 0.2.0 inconsistency between the 4S256 and 4S456 2009c copies |
| 3 | `validate_grids.py` | grid/orientation/space verification of the **pre-follow-up** inventory: 57 NIfTI + 6 CIFTI (see [`grid-and-space-validation.md`](grid-and-space-validation.md)) |
| 4 | `normalize_headers.py` | created **21** header-normalized derivatives under `normalized/` (20 blocked Tian combined volumes + the live `Longevity442` copy); originals and live files untouched |
| 5 | `validate_normalized.py` | 21 derivatives × 8 checks (quarantine, header codes, affine, geometry, voxel bytes, labels, trusted grid, visual QC) — **all pass**, status `validated_transformed` |
| 6 | `pytest tests/atlas_preparation/subcortical/ -q` | **66 passed** — old-header quarantine, new-header consistency, no QSIRecon-ready claim, no derivative inside the live checkout |
| 7 | `validate_grids.py` (re-run) | full inventory re-classified: 79 NIfTI → 33 `validated_native`, 25 `validated_transformed`, 0 `requires_transform`, 21 `blocked` |

Outputs: `validation-summary.json`, `atlaspack-validation.json`,
`grid-validation.json`, `label-inventories/*.tsv`, per-atlas `validation.json`,
and QC PNGs under each atlas directory.

## Run 1 — content validation (43 checks)

Passing, grouped:

- **Tian 3T exact region counts** — 16 / 32 / 50 / 54 in every staged variant
  (2 mm NLin6, 1 mm NLin6, 2 mm 2009c, CIFTI), labels contiguous `1..N`.
- **Tian official nomenclature** — the official `*_label.txt` has exactly N
  names per scale.
- **Tian CIFTI** — label set equals the NIfTI label set and every cortical
  vertex is zero.
- **Tian centres of gravity** — recomputed COG from the 2 mm NLin6 volume agrees
  with the official `*_COG.txt` to within 1.52 mm (max over all labels/scales).
- **Tian hierarchy** — S1→S2, S2→S3, S3→S4: child mask inside parent mask and
  every parent voxel carries a child label (7 984 voxels, 0 uncovered).
- **Tian cortex-subcortex totals** — Schaefer200/400 + S1..S4 = 216/416, 232/432,
  250/450, 254/454 in both templates.
- **Live reuse** — the live checkout's S2 combined volumes and label files are
  byte-identical to the official yetianmed blobs.
- **XCP-D `atlas-Tian` volume** — voxel-identical to official Tian 3T S3
  (0 differing voxels after canonical reorientation).
- **4S256 / 4S456** — 256 and 456 labels in volume and TSV, every TSV index
  survives at 2 mm, TSV indices equal volume labels, and the 56 non-cortical
  labels are voxel-identical between the two atlases in NLin6.
- **CIT168 probabilistic** — 16 maps, one shared grid, all values in `[0, 1]`.
- **Brainnetome** — 246 labels present; all 36 subcortical labels (211–246)
  survive at 2 mm (smallest: 86 voxels).
- **FreeSurfer 7.3.2 LUT** — parses; all expected ASEG subcortical labels present.

**The one failure** — `XCP-D atlas-Tian label names match official S3 names`:

| index | XCP-D TSV | official |
|---|---|---|
| 27 | `HIP-head-l-l` | `HIP-head-l-lh` |
| 28 | `HIP-body-l` | `HIP-body-lh` |
| 37 | `PUT-DA-l` | `PUT-DA-lh` |

The **volume** is identical (0 voxel differences); only three names in XCP-D's
TSV deviate from the official nomenclature. Recorded as an upstream discrepancy;
it is not a defect of the staged pack, and it means label maps must not be built
from the XCP-D TSV without those three corrections.

## Run 2 — AtlasPack 0.2.0 copies (9 checks)

Passing: all 20 staged release files match `atlaspack.sha256`; the tarball
matches its published `SHA256SUMS`; 256/456 labels with all TSV indices present
in both NLin6 and 2009c res-01; fsLR den-91k label tables agree with the TSVs;
4S256 and 4S456 share identical 56 non-cortical labels in NLin6.

**The one failure** — in `tpl-MNI152NLin2009cAsym` res-01, 9 of the 56
non-cortical labels differ between 4S256 and 4S456:

| label | symmetric difference (voxels) |
|---|---|
| `LH-Ca` | 1 |
| `RH_Hippocampus` | 3 |
| `RH_Amygdala` | 3 |
| `Cerebellar_Region1` | 1 |
| `Cerebellar_Region2` | 7 |
| `Cerebellar_Region3` | 4 |
| `Cerebellar_Region4` | 2 |
| `Cerebellar_Region7` | 2 |
| `Cerebellar_Region8` | 1 |

24 voxels in total out of 267 706 non-cortical voxels (~0.009 %). Verified
reproducibly from the release tarball, so it is an upstream property of
AtlasPack 0.2.0. Consequence: 4S256 and 4S456 in 2009c are not node-for-node
identical in the non-cortical block.

## Run 3 — grid / orientation / space (pre-follow-up inventory, 57 NIfTI)

Full detail in [`grid-and-space-validation.md`](grid-and-space-validation.md).
Summary of that first run: 33 `validated_native`, 4 `validated_transformed`, 0
`requires_transform` on the primary axis, **20 `blocked`** (ambiguous headers in
the Tian combined cortex-subcortex volumes, the same defect the project's
existing 442 atlas has). Per-target transform status is recorded for the FC/EC
(NLin6 res-02) and QSIRecon (2009c) targets. **No file is QSIRecon-ready.**

The **current** inventory after run 7 is 79 NIfTI: 33 `validated_native`,
25 `validated_transformed`, 0 `requires_transform`, 21 `blocked`.

## Run 4–7 — header normalization follow-up

Full detail in [`grid-and-space-validation.md`](grid-and-space-validation.md)
§"Follow-up: header-normalized derivatives".

- 21 derivatives created under `normalized/`; the operation is
  "copy header, set `sform = qform` = the validated source sform affine with
  `qform_code = sform_code = 4`"; nothing else changed.
- All 21: qform-vs-sform deviation **0.0**, derivative affine vs source sform
  **0.0**, voxel bytes **byte-identical**, labels identical, canonical grid equal
  to the trusted reference with **0.0** deviation, visual QC rendered.
- Status `validated_transformed` was granted **only** because every check passed;
  the manifest records source sha256, derivative sha256 and the exact operation.
- Originals remain `blocked` / provenance-only: still `qform_code = 0`,
  `sform_code = 1`, qform contradicting sform, sha256 unchanged.
- The live `..._resampled.nii.gz` 442 variant was checked and is already
  consistent, so no derivative was created for it.
- The pytest suite (66 tests) proves the quarantine and the new-header
  consistency; a negative control confirmed the assertions fail on a
  deliberately re-broken copy.
- Every blocked original is discoverable **without the docs**: each of
  `tian-3t-s1` … `tian-3t-s4` and `longevity442` has a `validation.json` with a
  `header_status` block (original path/sha256/qform/sform/severity/reason plus
  its normalized derivative path/sha256/status). `validate_pack.py` preserves an
  existing `header_status` key if it is re-run.
- **Nothing is marked QSIRecon-ready** — the BIDS-Atlas grid/label requirements
  are separate.

## QC artefacts

| Atlas | Files |
|---|---|
| Tian S1–S4 | `qc/tian_s{1,2,3,4}_subcortex_{2mm_NLin6,1mm_NLin6,2mm_2009c}_ortho.png` (12 files, ~51–54 KB each) |
| 4S256 / 4S456 | `qc/subcortical_and_cerebellar_56_ortho.png` (XCP-D 2 mm) and `qc/atlaspack_*_res-01_*_noncortical56_ortho.png` (AtlasPack 1 mm, both templates) |
| CIT168 probabilistic | `qc/cit168_prob_argmax_1mm_ortho.png` (argmax over the 16 maps) |
| Brainnetome | `qc/brainnetome_subcortical_211_246_ortho.png` (36 labels) |

All are small ortho overlays on the project's read-only MNI templates. The 4S
and Brainnetome overlays mask the cortical parcels out so the subcortical block
is actually visible.

## What is *not* validated

- No subject data, no real derivative output, no HPC, no analysis.
- No FreeSurfer/FastSurfer execution: the LUT compatibility findings are static
  comparisons of staged text files.
- No claim that any existing derivative output is correct, version-consistent or
  produced by the pinned images.
- The QSIRecon `Brainnetome246Ext` node composition was not verified (atlas set
  distributed as a Box archive; not downloaded).
- The official NITRC Tian release archive was not fetched (bot interstitial), so
  the GitHub repository at a pinned commit is the provenance of record.
- Nothing was activated: no app config, atlas registry, connectivity YAML,
  QSIRecon atlas store or CI gate was touched, and nothing was committed.
