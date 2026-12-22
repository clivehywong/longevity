# Atlas selection protocol — XCP-D-side registration

Prepared 2026-12-19 in the remediation worktree
(`/tmp/opencode/longevity-neuconn-remediation`).

**This is an availability registration and a record of selection roles. It is
not an activation, not a default change, and not a validation of any atlas on
this cohort.**

* Registered resources: 8 custom atlas IDs, all space-validated in the prepared
  packs.
* Default atlas selections: **unchanged** (`xcpd.fc/fc_gsr/ec.atlases` in
  `neuconn_app/config/longevity_config.yaml` are still
  `["LongevitySchaefer200", "Tian"]`).
* No XCP-D run, no HPC job, no analysis, no commit, no change to the live
  checkout, no CIFTI/surface analytics were performed.
* A **separate lane** completed QSIRecon BIDS-Atlas packaging for two atlases
  (§3.1). QSIRecon itself was still never run.

Machine-readable single source of truth:
[`neuconn_app/config/atlas_selection.yaml`](../../neuconn_app/config/atlas_selection.yaml).
Loader: `neuconn_app/utils/xcpd_atlases.py`.
Dynamic output discovery: `neuconn_app/utils/xcpd_outputs.py`.

---

## 1. What was registered

Registration makes a resource **selectable and stageable**. It says nothing
about whether it is correct, appropriate or validated for this study.

| Atlas ID | Parcels | Template / res | Space status | Role |
|---|---|---|---|---|
| `Longevity442` | 442 | MNI152NLin6Asym / `res-02` | `validated_transformed` | confirmatory, frozen |
| `Yan2023Yeo7` | 400 | MNI152NLin6Asym / `res-02` | `validated_native` | homotopic / lateralisation only |
| `Yan2023Yeo17` | 400 | MNI152NLin6Asym / `res-02` | `validated_native` | homotopic / lateralisation only |
| `Yan2023Kong17` | 400 | MNI152NLin6Asym / `res-02` | `validated_native` | homotopic / lateralisation only |
| `NettekovenSym32` | 32 | MNI152NLin6Asym / `res-01` | `validated_native` | new functional cerebellar sensitivity |
| `LongevitySchaefer400TianS3` | 450 | MNI152NLin6Asym / `res-02` | `validated_transformed` | targeted follow-up only |
| `LongevitySchaefer400TianS4` | 454 | MNI152NLin6Asym / `res-02` | `validated_transformed` | targeted follow-up only |
| `Brainnetome246` | 246 | MNI152NLin6Asym / `res-02` | `validated_transformed` | alternative cortical/subcortical sensitivity |

Exact relative paths, checksums and per-entry caveats are in the YAML; label
lists are **not** duplicated here — read them from the packs and manifests
listed in §5.

XCP-D built-ins are untouched: `4S156…4S1056Parcels`, `Glasser`, `Gordon`,
`HCP`, `MIDB`, `MyersLabonte`, `Tian`. The historical project custom atlases
(`LongevityDiFuMo256`, `LongevitySchaefer200`, `LongevitySchaefer400`,
`LongevitySchaeferTian200S2`, `LongevitySchaeferTian400S2`) keep their previous
entries and behaviour.

---

## 2. Selection roles (recorded, not applied)

These are the user-approved roles. None of them changes a default.

| Area | Resource | Role |
|---|---|---|
| Whole brain | Longevity442 (Schaefer400 + Tian S2 + King-10) | **confirmatory / frozen**, no default change |
| Cortex | Schaefer 400, both Yeo 7 and Yeo 17 orders | cortical surface / FC **primary candidate** |
| Cortex | Schaefer 200 | scale sensitivity |
| Cortex | Glasser 360, Gordon 333 | alternative cortical sensitivity; **native BALSA and XCP-D variants kept distinct** |
| Cortex | Yan 2023 homotopic 400 | **homotopic / lateralisation only** |
| Subcortex | Tian 3T Scale II | **primary** subcortical scale |
| Subcortex | Tian 3T Scales III / IV | **targeted follow-up only** |
| Subcortex | 4S CIT168 / HCP thalamus-hippocampus-amygdala | targeted nuclei |
| Cross-modal | 4S456Parcels | low-friction cross-modal sensitivity |
| Cerebellum | King 2019 MDTB-10 | **frozen** cerebellar labels |
| Cerebellum | Nettekoven 2024 Sym32 | new functional sensitivity |
| Cerebellum | Buckner 2011 17-network | **blocked** pending space verification |
| Cerebellum | SUIT / Diedrichsen 2009 | anatomical reference |

---

## 3. Space status and caveats

* **Longevity442** is registered from the **header-normalized derivative**
  (`atlases/subcortical/longevity442/normalized/…_normalized.nii.gz`). The
  original source volume keeps an ambiguous header (qform contradicts sform) and
  stays `blocked` / provenance-only. The label table was staged as a **read-only
  copy** of the live checkout file
  (`atlases/tian/LongevitySchaefer400TianCer_label.txt`, sha256
  `9ecee80e…7717`); the live file was not modified. **Licence caveat:** the
  embedded King 2019 MDTB cerebellar component (parcels 433–442) carries an
  **unresolved CC BY vs CC BY-ND conflict** — the upstream collection README at
  the pinned commit says CC BY, the 4S/AtlasPack metadata used when the block
  was packaged says CC BY-ND. CC BY allows redistribution with attribution;
  CC BY-ND forbids distributing derivatives. The registration is availability
  only and **the atlas must not be redistributed or shared** until the conflict
  is resolved with the upstream authors. The conflict is recorded, not resolved,
  and this lane changed no role, default or registration because of it.
* **Tian S3 / S4** are likewise registered from the normalized derivatives; the
  20 blocked combined cortex-subcortex originals are not registered.
* **Yan 2023** MNI volumes are `validated_native` on the official
  `FSLMNI152_2mm` grid. The three released network orders cover identical parcel
  geometry and differ only in naming. Not all parcel names join to the official
  Yeo 2011 glossary; unmatched names are kept verbatim with **no inferred
  mapping**. Surface assets (fsLR 32k, fsaverage) are staged for provenance
  only.
* **Nettekoven Sym32** — the on-disk grid is the cerebellum crop
  `tpl-MNI152NLin6AsymC` (153×103×84, 1 mm), verified by the cerebellar pack as a
  voxel-aligned crop of the full-brain MNI152NLin6Asym 1 mm grid. The declared
  template is therefore the **world space, not the voxel grid**, and XCP-D
  resampling of this crop onto the BOLD grid has **not** been exercised. In
  asymmetric MNI anatomy the symmetric solution is only ~75 % mirrored; use
  `space-MNISym` for genuinely symmetric lateralisation work. The background
  row (index 0) of the official LUT table is excluded. Cross-reference: the
  QSIRecon packaging lane (§3.1) resampled this **cerebellar crop** onto the
  **whole-brain** `MNI152NLin2009cAsym` 1 mm QSIRecon grid, so the packaged
  volume is a whole-brain atlas while the registered XCP-D-side source stays the
  crop — the two are not interchangeable.
* **Brainnetome 246** — the project volume is a reorientation of the official
  2 mm volume onto the NLin6 res-02 grid (qform_code 0 / sform_code 2 with
  qform == sform). It is **not** the QSIRecon `Brainnetome246Ext` option.
* **Native vs redistribution**: for Glasser and Gordon the native BALSA assets
  and the XCP-D redistributions remain separate artefacts; neither is registered
  as a custom atlas, and the XCP-D built-ins are not replaced.

### Not registered (and why)

| Resource | Reason |
|---|---|
| Buckner 2011 17-network (`space-MNI`) | `blocked`: declared MNI anatomy unverifiable; the only candidate independent rendering disagrees on 13.6 % of overlapping voxels |
| Buckner 7 confidence maps | `blocked`: the MNI and SUIT files are byte-identical, so at least one space token is wrong; map type undeclared |
| Ji 2019 / CAB-NP 10 | `blocked` (anatomy unverifiable) **and** non-commercial licence with reproduction/transfer restrictions |
| Glasser native BALSA | kept distinct from the XCP-D redistribution; a custom entry could be mistaken for a replacement of the built-in |
| Quarantined `LongevitySchaefer200` copy | `requires_transform`: the volume is the official CBIG file on the 91×109×91 grid while the project declares MNI152NLin2009cAsym res-02 |
| 20 blocked Tian originals + Longevity442 source | ambiguous headers; only the normalized derivatives are registered |
| fsLR 32k / fsaverage / dlabel / annot assets | staged for provenance; **no CIFTI or surface analytics are activated** |
| QSIRecon atlas store / BIDS-Atlas packaging | out of scope for this lane; a separate lane packaged two atlases (§3.1) and **no registered resource is claimed to be QSIRecon-ready** |

### 3.1 QSIRecon packaging status (another lane, completed)

`script/atlas_preparation/package_qsirecon_atlas.py` (generic, no project or
live paths) packaged two BIDS-Atlas datasets under the gitignored
`atlases/qsirecon/`:

| atlas | source | method | parcels |
|---|---|---|---|
| `LongevitySchaefer400TianCer` | the header-normalized 442 derivative | `ants-nearest-neighbor` | 442 |
| `NettekovenSym32` | the official `space-MNI` volume (no normalized derivative exists for the cerebellar pack) | `ants-nearest-neighbor` | 32 |

Both outputs were re-read and validated for shape, affine, qform/sform,
orientation, dtype and label set. **QSIRecon was never run**: every manifest
carries `qsirecon_execution_validated: false`, and whether QSIRecon accepts the
layout, loads the TSV or produces the expected node names is unverified. The
declared `qsirecon.version` (`1.2.0`) also disagrees with the version in the
actual outputs (`1.2.1.dev0+…`).

Consequences for this lane:

* nothing in `atlas_selection.yaml` claims QSIRecon readiness, and every
  registered resource is still `qsirecon_ready: false` in its own pack report;
* the XCP-D-side registrations are unrelated to that packaging and remain
  availability-only;
* the packaging outputs live under `atlases/`, which is gitignored.

Full detail: [`atlas-preparation/qsirecon-packaging.md`](atlas-preparation/qsirecon-packaging.md).

---

## 4. What the code does

### 4.1 Dynamic XCP-D output discovery (`utils/xcpd_outputs.py`)

`_atlas_dict` no longer iterates a hardcoded atlas list. It globs
`*_space-<space>_atlas-*_stat-<stat>_<suffix>.tsv`, parses the atlas ID out of
each filename, and returns every ID present in that space/stat/suffix slot.
`XcpdOutputs.list_atlases()` and `parcel_labels()` therefore work for custom and
newly registered IDs.

* Files in another space, another stat/suffix slot, or a non-`.tsv` extension
  are ignored.
* If more than one file matches a single `(atlas, stat, suffix)` slot, discovery
  **raises `AmbiguousXcpdAtlasOutputError`** instead of silently picking one.
  Because `XcpdDiscovery.get()` builds every slot, one ambiguous slot fails that
  subject's discovery loudly rather than returning a path that depends on
  filesystem ordering.
* Verified read-only against the live checkout: 382 subject/session/pipeline
  directories, **0** ambiguous slots; discovery now also reports
  `LongevitySchaefer200`, which the hardcoded list could never see. The five
  built-in IDs and the existing `parcel_labels` behaviour are unchanged.

### 4.2 Registration and staging (`utils/xcpd_atlases.py`)

* `neuconn_app/config/atlas_selection.yaml` is the single source of truth;
  it is resolved relative to the module, so no user path is hardcoded. All
  `source_relpath` / `label_relpath` values are relative to
  `paths.atlases_dir` and may not escape it.
* `registered_custom_atlas_specs()` refuses an ID that collides with a built-in
  or a legacy project atlas, so a registration can never shadow an existing
  entry.
* Label formats: `pairs` (legacy), `index_name`, and `tsv` (with optional
  variant column and minimum index). The legacy `_load_labels` parser is
  unchanged.

**Validation — everything first, then writes.** `ensure_xcpd_atlas_dataset()`
resolves and validates **every** selected resource before the dataset root is
created or any file is written, so a failure on the second atlas leaves no
first-atlas output behind. Per resource:

* the `source_sha256` / `label_sha256` declared in the registration provenance
  are **recomputed** and compared; a mismatch is refused (nothing is staged);
* the label table parses; indices are unique and contiguous; the count equals
  the declared `n_parcels`;
* the volume header is not ambiguous (qform must not contradict sform) when
  `require_consistent_header` is set — this is what excludes the blocked
  originals;
* the volume grid equals the declared `grid_fingerprint` (shape + affine) when
  one is declared — a robust space check on top of the checksum and the pack's
  own space validation;
* the volume's non-zero label set equals the label table's index set.

**Staging — content, not mtime.** The image is written to a temporary file and
compared by sha256 with the existing staged file; the staged file is replaced
when the bytes differ and left alone when they match. A stale staged image is
therefore repaired even when its mtime is newer than the source's, and a source
rewritten with a preserved old mtime is still re-staged. A `.nii.gz` source is
staged by byte-exact copy so a validated header is not rewritten; other sources
are re-saved as `.nii.gz`.

**Pruning.** Before staging, every dataset file that belongs to a *selected*
atlas ID but is not one of the expected outputs is deleted (including a
directory left empty by the prune). A template or resolution change can
therefore no longer leave a second image for the same atlas. Files of other
atlases are untouched, and the ID match requires a delimiter so
`…S3` never matches `…S30`.

* Sidecars additionally record template, resolution, space status, role,
  provenance, caveats and parcel count when the registration declares them.
* Strict checks apply only to registrations that declare `n_parcels`, so the
  historical project atlases keep their previous behaviour.

### 4.3 Remote sync (`utils/xcpd.py`)

The atlas-dataset rsync now uses `--delete`, but **only** when both ends are the
dedicated `atlases/xcpd_project_atlases` directory (`build_atlas_dataset_rsync_command`
/ `atlas_dataset_rsync_delete_is_safe`). Any wider or shared destination — the
`atlases/` parent, a different directory name, the remote base itself — keeps
the previous behaviour without `--delete`. This mirrors the local prune so the
remote copy cannot keep a duplicate image after a template or resolution
change. No rsync was executed in this lane.

### 4.4 Submit pages (`pages_connectivity_submit/`)

`03_submit_network_connectivity.py` and `04_submit_group_stats.py` no longer
fall back to the hardcoded `KNOWN_ATLASES` list. They list the atlas IDs
actually discovered in XCP-D outputs (`discover_atlas_ids`), and when there are
none they show an explicit "no XCP-D atlas outputs were found" state with
manual entry instead of offering atlases that have no data behind them.
`KNOWN_ATLASES` itself still exists in `utils/xcpd_outputs.py` for legacy
callers and for the real-data test.

### 4.5 Known residual — whole-subject ambiguity

An ambiguous `(atlas, stat, suffix)` slot still fails that subject's whole
discovery, because `XcpdDiscovery.get()` builds every slot and the fail-loud
behaviour was deliberately not weakened. A small, safe fix would require an
explicit run-selection rule, which is an analysis decision rather than a
discovery one; it remains a documented residual. The current live tree has 0
ambiguous slots.

---

## 5. Provenance — read the manifests, not this file

| Pack | Manifest / report |
|---|---|
| Longevity442, Tian S1–S4, 4S, CIT168, Brainnetome | `atlases/subcortical/<atlas-id>/validation.json`, `docs/developer/atlas-preparation/subcortical/{README.md,validation-report.md,grid-and-space-validation.md,grid-validation.json,header-normalization-manifest.json,normalized-validation.json,local-reuse-manifest.json,validation-summary.json}` |
| Yan 2023, Schaefer 200/400, Glasser, Gordon | `atlases/cortical/<atlas-id>/manifest.json`, `docs/developer/atlas-preparation/cortical/{README.md,selection-matrix.md,space-validation.md,blockers.md,validation-report.json,fetch-manifest.json,reuse-manifest.json,balsa-native-manifest.json}` |
| Nettekoven, King, Buckner, Ji, Diedrichsen | `atlases/cerebellum/<atlas-id>/validation.json`, `atlases/cerebellum/manifest.json`, `docs/developer/atlas-preparation/cerebellar/{README.md,selection-pack.md,grid-and-readiness.md,grid_verification.json,validation_summary.json,sources-and-licenses.md,qsirecon_readiness.json}` |

Per-entry `source_sha256` / `label_sha256` and `grid_fingerprint` values in the
YAML are checked against the files by
`tests/atlas_preparation/test_registered_atlas_resources.py`, and enforced at
staging time by `ensure_xcpd_atlas_dataset()`.

---

## 6. Explicit non-claims

* **No real cohort validation.** Nothing here was run on study data.
* **No activation.** No pipeline, config default or CI gate was changed.
* **No QSIRecon-ready claim.** Every registered resource is
  `qsirecon_ready: false` in its own pack report. The separate packaging lane
  (§3.1) validated format/grid/labels only and never ran QSIRecon.
* **No full CIFTI activation.** Surface assets remain provenance-only and no
  CIFTI analytics were implemented or enabled.
* **No live-checkout change.** The Longevity442 label table was copied
  read-only; the live file is byte-identical before and after.
* **No HPC execution.** The `--delete` rsync change is covered by command-level
  tests only; no rsync, ssh or cluster call was made.

---

## 7. Tests

```
python -m pytest tests/test_xcpd_outputs_dynamic_atlases.py -q
python -m pytest tests/test_xcpd_atlas_selection.py -q
python -m pytest tests/test_xcpd_atlas_dataset_rsync.py -q
python -m pytest tests/test_submit_pages_atlas_discovery.py -q
python -m pytest tests/atlas_preparation/test_registered_atlas_resources.py -q
python -m pytest tests/atlas_preparation -q
python -m pytest tests/test_network_viewer_paths.py tests/test_seed_mask_resolution.py -q
```

`tests/test_xcpd_outputs.py` needs real XCP-D derivatives and was **not** run
here.
