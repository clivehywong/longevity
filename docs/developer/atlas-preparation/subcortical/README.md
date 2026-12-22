# Subcortical selection pack — preparation notes

Prepared 2026-12-19 in the remediation worktree
(`/tmp/opencode/longevity-neuconn-remediation`). **This is a selection and
provenance pack, not an activation.** Nothing here is registered in an app
config, atlas registry, connectivity YAML, QSIRecon atlas store or CI gate, and
nothing was committed.

## What was produced

| Area | Staged under | Status |
|---|---|---|
| Tian / Melbourne Subcortex Atlas, 3T, Scales I–IV | `atlases/subcortical/tian-3t-s{1,2,3,4}/` | official files downloaded + validated |
| 4S256 / 4S456 (CIT168 + HCP thalamus/hippocampus/amygdala + King-10 cerebellum) | `atlases/subcortical/4s256parcels/`, `4s456parcels/` | reused from live XCP-D store + official AtlasPack 0.2.0 copies staged + validated |
| CIT168 probabilistic atlas (1 mm, MNI152 2009c) | `atlases/subcortical/cit168-probabilistic/` | 16 official maps downloaded + validated |
| FastSurfer / FreeSurfer ASEG reference LUTs | `atlases/subcortical/freesurfer-fastsurfer-aseg/` | reference LUTs + licences staged (no toolchain) |
| Brainnetome 246 | `atlases/subcortical/brainnetome246/` | reused from live + validated |
| Header-normalized derivatives of the 20 blocked volumes + the live `Longevity442` copy | `atlases/subcortical/*/normalized/`, `atlases/subcortical/longevity442/` | **21** derivatives, all `validated_transformed`; originals still `blocked` |
| Targeted specialist options (HIPS-THOMAS, HippUnfold, FreeSurfer thalamus, Brainstem Navigator, FOCUS) | this directory only | **metadata only, nothing downloaded** |

Detailed documents:

- [`sources-and-licenses.md`](sources-and-licenses.md) — official URLs, refs, licences, pinned commits/releases
- [`tian-melbourne-subcortex-3t.md`](tian-melbourne-subcortex-3t.md) — Tian 3T S1–S4, exact counts/labels, variants, hierarchy
- [`4s-cit168-hcp-components.md`](4s-cit168-hcp-components.md) — 4S composition, CIT168 merges, AtlasPack provenance, tiny-label survival
- [`cit168-probabilistic.md`](cit168-probabilistic.md) — CIT168 probabilistic maps and what is *not* obtainable
- [`freesurfer-fastsurfer-aseg.md`](freesurfer-fastsurfer-aseg.md) — native-subject anatomy LUTs, compatibility and version caveats
- [`brainnetome246-qsirecon-ext.md`](brainnetome246-qsirecon-ext.md) — Brainnetome reuse and the QSIRecon `Brainnetome246Ext` distinction
- [`targeted-options-metadata-only.md`](targeted-options-metadata-only.md) — metadata-only options and why they are not core
- [`validation-report.md`](validation-report.md) — every check, its result, and how it was run
- [`grid-and-space-validation.md`](grid-and-space-validation.md) — qform/sform/affine/shape/orientation verified against trusted TemplateFlow grids for all 79 NIfTI + 6 CIFTI, with the `validated_native` / `validated_transformed` / `requires_transform` / `blocked` classification and per-target transform status

Machine-readable companions in this directory:

- `fetch-manifest.json`, `fetch-manifest-2.json` — URL + sha256 + bytes for every downloaded file
- `local-reuse-manifest.json` — source path + sha256 for every file copied read-only from the live checkout
- `atlaspack-staged-manifest.json` — AtlasPack 0.2.0 release provenance and per-file checksum verification
- `validation-summary.json` — full validation output (Tian, 4S, CIT168, Brainnetome, FreeSurfer/FastSurfer)
- `atlaspack-validation.json` — AtlasPack res-01 / fsLR validation output
- `grid-validation.json` — grid/orientation/space verification, per-file classification and per-target transform status
- `header-normalization-manifest.json` — source sha256, derivative sha256, the exact normalization operation and per-file status for the 21 normalized derivatives
- `normalized-validation.json` — the eight checks per derivative plus the embedded trusted-reference geometry
- `tests/atlas_preparation/subcortical/test_header_normalization.py` (repo `tests/`, per AGENTS.md) — pytest suite (66 tests) proving old-header quarantine and new-header consistency
- `pack-checksums.sha256` — sha256 of every staged file
- `label-inventories/*.tsv` — exact label inventories with voxel counts and tiny-label flags
- per-atlas `atlases/subcortical/<atlas-id>/validation.json` — content validation **plus a
  `header_status` block** listing every blocked original in that directory (path, sha256,
  `qform_code`/`sform_code`, header severity, reason) and its normalized derivative
  (path, sha256, status). Written for `tian-3t-s1` … `tian-3t-s4` and `longevity442`, so the
  20 blocked originals and the `Longevity442` copy are discoverable without reading any doc.
- `sources/` — upstream READMEs, licence texts, nomenclature PDF, AtlasPack `SHA256SUMS` / `atlaspack.sha256`

## Headline counts (all verified, see `validation-report.md`)

| Atlas | Expected | Found | Space / resolution staged |
|---|---|---|---|
| Tian 3T Scale I | 16 | **16** | 2 mm NLin6, 1 mm NLin6, 2 mm 2009c, CIFTI 32k |
| Tian 3T Scale II | 32 | **32** | same four variants |
| Tian 3T Scale III | 50 | **50** | same four variants |
| Tian 3T Scale IV | 54 | **54** | same four variants |
| 4S256Parcels | 256 (200 cortical + 56 non-cortical) | **256** | 2 mm NLin6 (XCP-D), 1 mm NLin6 + 1 mm 2009c + fsLR 91k (AtlasPack 0.2.0) |
| 4S456Parcels | 456 (400 cortical + 56 non-cortical) | **456** | same four copies |
| CIT168 probabilistic | 16 structures | **16 maps** | 1 mm, MNI152 2009c, one shared grid |
| Brainnetome | 246 (210 cortical + 36 subcortical) | **246** | official 2 mm + project NLin6 2 mm |

7T Tian counts (16 / 34 / 54 / 62) were **not** used and no 7T file was staged.

## Constraints honoured

- No file in `/home/clivewong/proj/longevity` was created, modified or deleted (read-only copies only).
- No real subject data, no HPC, no analyses, no commits, no app config/registry edits.
- No DiFuMo download.
- The existing 442-parcel atlas (`LongevitySchaefer400TianCer`) is **not** treated as a validated
  QSIRecon integration anywhere in this pack — see `brainnetome246-qsirecon-ext.md` §"442 status".
- Validation ran through the shared heavy helper
  (`/tmp/opencode/.test-claims/claim.sh …`) before any validation run.

## Git visibility (important, not changed here)

`.gitignore` line 12 ignores `atlases`, so **everything under `atlases/subcortical/` is
gitignored** and will not be picked up by a plain `git add`. The documentation and manifests in
this directory are *not* ignored and would be. Making the pack committable would require either
force-adding the atlas files or changing the ignore rule — both are repository-level decisions
that this lane did not take.

## Reproduction

The fetch / stage / validate helpers are **session-only** and live in the gitignored
`tmp/scripts/subcortical_pack/`:

```
fetch_sources.py          # Tian + CIT168 label/licence files (GitHub raw, pinned commit)
fetch_sources2.py         # CIT168 probabilistic maps (NeuroVault), FreeSurfer/FastSurfer LUTs
stage_local_assets.py     # read-only copies from the live checkout
validate_pack.py          # main validation + label inventories + QC overlays
validate_atlaspack.py     # AtlasPack 0.2.0 res-01 / fsLR validation
validate_grids.py         # grid / orientation / space verification vs TemplateFlow references
normalize_headers.py      # header-normalized derivatives under normalized/
validate_normalized.py    # independent validation of those derivatives
add_header_status_pointers.py  # header_status block in each per-atlas validation.json
```

They were deliberately **not** promoted into `script/`; promoting them (and deciding whether the
pack itself should ever be committed) needs approval. Every URL, commit, release and checksum
needed to re-fetch the pack is recorded in the manifests, so the pack is reproducible without
those helpers. The pytest suite in `tests/` is self-contained and does not need them.

## Grid / space status (headline)

- 79 NIfTI verified against trusted TemplateFlow grids: 33 `validated_native`,
  25 `validated_transformed` (4 earlier + 21 header-normalized), 0
  `requires_transform` on the primary axis, **21 `blocked`** (the 20 original
  Tian combined cortex-subcortex volumes plus the `Longevity442` source copy).
- The 21 blocked volumes now each have a **header-normalized derivative** under
  `normalized/`; the originals remain `blocked` / provenance-only and were never
  modified. See [`grid-and-space-validation.md`](grid-and-space-validation.md)
  §"Follow-up: header-normalized derivatives".
- 6 CIFTI verified through their embedded BrainModel voxel→mm transformation.
- Per-target transform status is recorded for the FC/EC (NLin6 res-02) and
  QSIRecon (2009c) targets.
- **No file in this pack is QSIRecon-ready** — including the normalized
  derivatives; BIDS-Atlas grid/label packaging requirements are separate.
