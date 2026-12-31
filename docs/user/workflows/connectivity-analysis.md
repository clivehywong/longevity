# Connectivity Analysis

> **Current pipeline:** XCP-D-driven. The self-built DiFuMo256/Schaefer400 pipeline is archived at `script/archive/old_pipeline_pre_xcpd/`. See [`docs/developer/architecture/connectivity-pipeline.md`](../../developer/architecture/connectivity-pipeline.md) for the full technical reference.

The connectivity pipeline reads XCP-D outputs directly. XCP-D produces ALFF, ReHo,
parcellated timeseries and Pearson correlation matrices; the scripts here build on
those to compute additional measures and run group statistics.

Everything below uses synthetic identifiers (`sub-901`) and `<project-root>` as a
placeholder for the project root. Never copy a real participant identifier or an
absolute home path into notes or commands you share.

## Supported XCP-D pipelines

The three variants are defined in the project configuration
(`neuconn_app/config/longevity_config.yaml`, section `xcpd`). The values below are
read from that file, not from this page — check the config, or the pipeline panel
in the app, if a run disagrees.

| Pipeline | Nuisance regressors | FD censoring | Bandpass (Hz) | Smoothing | XCP-D output |
|---|---|---|---|---|---|
| `fc` | `acompcor` (no GSR) | `fd_thresh` 0.3, `min_time` 240 s | 0.01 – 0.08 | 6 mm | `censored` |
| `fc_gsr` | `36P` (global signal regression) | `fd_thresh` 0.3, `min_time` 240 s | 0.01 – 0.08 | 6 mm | `censored` |
| `ec` | `acompcor` (no GSR) | `fd_thresh` 0.5, `min_time` 300 s | 0.01 – 0.10 | none (`0.0`) | `censored` |

All three use `mode: linc`, notch motion filtering (12–18 Hz), despiking,
`min_coverage` 0.5 and a BIDS output layout.

**EC is not a "no scrubbing" pipeline.** It still censors high-motion volumes —
just at a looser FD threshold (0.5 mm) — and XCP-D writes `censored` timeseries,
not interpolated ones. What differs from `fc` is the looser motion threshold, the
wider bandpass and the absence of spatial smoothing.

**EC is not causal.** `ec` is a connectivity variant with different denoising and
bandpass settings. It is not a causal-inference method and must never be described
as directional or causal evidence.

## Atlases

The scripts accept any XCP-D atlas whose parcellated timeseries exist for the
subject. The submission wrapper defaults to the five recommended XCP-D built-in
atlases:

| Atlas | Parcels |
|---|---|
| 4S256Parcels | 256 (Schaefer cortical + 56 subcortical) |
| 4S456Parcels | 456 |
| Glasser | 360 (HCP multi-modal) |
| Gordon | 333 |
| Tian | subcortical |

All are native to XCP-D outputs in `MNI152NLin6Asym` space. The project's own
XCP-D runs (`xcpd.<pipeline>.atlases`) configure these same five built-in
atlases (`4S256Parcels`, `4S456Parcels`, `Glasser`, `Gordon`, `Tian`). In the
app the atlas selector is **discovered
from the available catalog**, not hardcoded, so the list you see reflects what the
selected pipeline actually produced.

## Connectivity measures (8)

Fisher-z transform is applied automatically to correlation-type measures before group statistics.

| Measure | Notes |
|---|---|
| `pearson` | Standard Pearson r — fast, widely used |
| `spearman` | Rank-order correlation — robust to outliers |
| `partial_correlation` | Pairwise correlation controlling for all other parcels |
| `plv` | Phase Locking Value — phase synchrony; bandpass before use |
| `wpli` | Weighted Phase Lag Index — de-biased PLV; robust to volume conduction |
| `coherence` | Spectral coherence in the BOLD band |
| `amplitude_envelope_correlation` | AEC — slow amplitude coupling |
| `mutual_information` | Non-linear dependency; no Fisher-z applied |

The set is defined once in `script/connectivity_measures.py`; the submission
wrapper passes all eight as the default.

## End-to-end workflow

### Prerequisites

Paths come from the project configuration, not from this page:

- fMRIPrep outputs at `derivatives/preprocessing/fmriprep/`
  (`paths.fmriprep_dir`; the dashboard falls back to the legacy project-root
  `fmriprep/` when that directory is absent)
- XCP-D outputs at `derivatives/preprocessing/xcpd/{fc,fc_gsr,ec}/`
- `bids/participants.tsv` with subject group assignments in tab-separated columns

> **`--bids-root` must be the project root** (for example `<project-root>`), not
> the `bids/` subdirectory — XCP-D derivatives live at
> `<project-root>/derivatives/preprocessing/xcpd/`.

### Step 1: Verify XCP-D coverage

Use the **Local Measures Coverage** dashboard in the app (fMRI Analysis → Subject Level → 📊 Local Measures Coverage). This is a read-only discovery view — it does not submit any jobs.

### Step 2: Run subject-level seed connectivity

The script processes **one subject and one session per invocation**. `--subject`
and `--session` are singular, `--seed` is repeatable, and `--out-root` is required.

```bash
python script/compute_seed_connectivity_xcpd.py \
    --bids-root <project-root> \
    --subject sub-901 \
    --session ses-01 \
    --pipeline fc \
    --seed atlas-4S256Parcels:17 \
    --seed sphere:0,-52,26,r=6,name=seed_example \
    --measures pearson,spearman \
    --out-root <project-root>/derivatives/connectivity
```

Seed spec formats: `atlas-<name>:<parcel>`, `sphere:<x>,<y>,<z>[,r=<mm>][,name=<n>]`,
`nifti:<path>[,name=<n>]`. Other flags: `--bold {denoised,denoisedSmoothed}`
(default `denoisedSmoothed`), `--tr` (default 0.8) and `--force`.

Outputs per subject/session, under the `--out-root` you pass:

```
<out-root>/<pipeline>/sub-901/ses-01/seed/<seed-id>/
    *_atlas-<atlas>_measure-<measure>_seed-to-parcel.tsv
    *_measure-pearson_seed-to-voxel_zmap.nii.gz
    *_meta.json
```

The app submits this stage through the SLURM wrapper
`script/hpc_submit_subject_level.py --analysis seed`, which fans the same flags
out over a subject list (`--subjects`, comma-separated) and repeats `--seed` per
seed.

### Step 3: Run subject-level network connectivity

Also one subject/session per invocation; `--atlas` is repeatable and `--measures`
is a comma-separated list.

```bash
python script/compute_network_connectivity_xcpd.py \
    --bids-root <project-root> \
    --subject sub-901 \
    --session ses-01 \
    --pipeline fc \
    --atlas 4S256Parcels \
    --measures pearson,partial_correlation \
    --out-root <project-root>/derivatives/connectivity
```

Outputs: `<out-root>/<pipeline>/sub-901/ses-01/network/atlas-<atlas>/*_measure-<M>_relmat[-z].tsv`

### Step 4: Group voxel statistics

```bash
python script/group_voxel_stats_xcpd.py \
    --bids-root <project-root> \
    --pipeline fc \
    --measure alff \
    --contrast ses-02_minus_ses-01 \
    --method tfce \
    --group-csv <project-root>/group.csv \
    --out <project-root>/derivatives/connectivity/group/voxel/fc/ses-02_minus_ses-01/alff/tfce \
    --n-permutations 5000
```

`--measure` is `alff`, `reho` or `seed-<seed_id>`; `--contrast` is
`ses-02_minus_ses-01`, `group-walking_minus_control` or `correlation_<col>`.
`--method` is `grf` (Gaussian Random Field cluster-extent), `tfce` (permutation,
≥5000 recommended) or `fdr` (Benjamini-Hochberg).

`--mask` is **optional**. When it is omitted the script prefers the project
dilated MNI mask `atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz`, then a cached
group mask, and finally derives a mask from the maps themselves. Project policy
requires the dilated MNI mask; the script does not refuse to run without it, so
pass `--mask` explicitly if you need the policy to be guaranteed.

### Step 5: Group matrix statistics

```bash
python script/group_matrix_stats.py \
    --bids-root <project-root> \
    --pipeline fc \
    --kind network \
    --atlas 4S256Parcels \
    --measure pearson \
    --contrast ses-02_minus_ses-01 \
    --method tfnbs \
    --group-csv <project-root>/group.csv \
    --out <project-root>/derivatives/connectivity/group/matrix/fc/network
```

`--kind` is `network` (then `--atlas` is required) or `seed` (then `--seed-id`
**and** `--seed-target-atlas` — or `--atlas` — are required). `--method` accepts
exactly `paired_t_fdr`, `nbs` and `tfnbs` — the threshold-free NBS backend is
spelled **`tfnbs`**, not `tf_nbs`.

## Brain mask policy and what the software enforces

Every whole-brain voxelwise analysis **must** apply the dilated MNI mask
`atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz` before computing maps and before
group statistics. This is project policy.

It is **not** uniformly enforced by the code:

- `compute_seed_connectivity_xcpd.py` resolves the mask from the `--bids-root`
  you pass: `<bids-root>/atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz` first, then
  `$FSLDIR/data/standard/`. It never falls back to the current working
  directory, so running it from an unrelated directory cannot silently mask with
  the wrong file. The log names the **full path** of the mask it loads, because
  both candidates share the same filename. If it finds neither candidate it logs
  a warning naming every path it searched and computes over **all** voxels —
  slower, and with a much larger multiple-comparison burden — and records the
  mask actually used in the `*_meta.json`.
- **Only the project mask satisfies project policy.** The `$FSLDIR` copy is
  retained for legacy behaviour: when the project mask is missing the script
  logs a warning naming the missing path and proceeds with the FSL copy, but a
  map produced that way does **not** meet the project dilated-MNI policy and
  must not be reported as though it did. Re-run with the project mask in place
  before using such a map in a claim.
- `group_voxel_stats_xcpd.py` falls back as described in Step 4.

### How read-back states which mask was used

Every `*_meta.json` written by `compute_seed_connectivity_xcpd.py` records the
mask that was actually loaded, not just that a mask existed:

| Key | Meaning |
|---|---|
| `brain_mask_path` | full path of the mask file that was loaded |
| `brain_mask_source` | `project_dilated_mni`, `fsl_fallback` or `none` |
| `brain_mask_policy_compliant` | `true` **only** for `project_dilated_mni` |

The 🎯 Seed Connectivity Viewer reads those keys and renders one of four
states. A fallback-masked map is **never** shown with the "brain mask applied"
success banner, and the non-compliant states are also shown **above** the map,
not only inside the collapsed provenance expander:

| Read-back state | Rendered as |
|---|---|
| project mask | `✅ Brain mask applied: …` + a `POLICY-COMPLIANT` caption |
| FSL fallback | `❌ NONCOMPLIANT` error |
| mask path cannot be proven to be the project mask | `⚠️ NONCOMPLIANT` warning |
| no mask provenance at all | `⚠️ Brain mask provenance not recorded` warning — **not** a success, and not labelled with the literal `NONCOMPLIANT` text |

Metadata written before `brain_mask_source` existed is classified from the
recorded path, so older outputs are read back without being rewritten. A
recorded `brain_mask_source` of `project_dilated_mni` is accepted **only** when
the recorded path itself classifies as the project mask; a missing, unprovable
or contradicting path is downgraded to non-compliant. A path that positively
identifies the `$FSLDIR` copy always wins over any recorded claim.

Conservative edge case: when the z-map already exists and only the `*_meta.json`
sidecar is rewritten by a meta-only recompute, the script records
`brain_mask_source: "none"` — it did not load a mask in that
run, so it cannot claim one. Such a sidecar reads back as *provenance not
recorded*, not as a success. Re-run with the mask actually applied if you need
the provenance to be positive.

`group_voxel_stats_xcpd.py` writes a `mask_policy` block into `report.json`.
Its `source` and `path` fields describe the **group mask** the run applied
(`explicit_argument`, `project_dilated_mni`, `cached_group_mask` or
`derived_from_maps`, with `path_classification` naming what that path proves).
Overall compliance is `policy_compliant` on the block, which is the group mask
**and** the `input_maps` sub-block: for `seed-*` measures that sub-block counts
the input maps whose own sidecar is not policy-compliant, and any such map makes
the whole run `NONCOMPLIANT`. ALFF / ReHo inputs carry no sidecar and are
reported `NOT-APPLICABLE`. A non-compliant run also logs a `NONCOMPLIANT`
warning. Resolution itself is unchanged: nothing refuses to run.

So verify the mask actually used before you trust a map. The app's seed
submission page syncs the mask file to the cluster, but that only makes it
available; it does not prove a given map used it.

## Submit from the app {#submit-from-the-app}

The NeuConn app exposes the connectivity stages as interactive pages under **fMRI Analysis**:

### Subject Level

| Page | What it does |
|---|---|
| 📊 Local Measures Coverage | Read-only dashboard — ALFF / ReHo / fALFF coverage per subject/session |
| 📤 Submit Seed Connectivity | Pipeline + atlas + seed multi-select; 8 measures; submits seed-to-parcel + seed-to-voxel |
| 📤 Submit Network Connectivity | Pipeline + atlas + 8 measures; submits parcel × parcel relmat |

### Group Level

| Page | What it does |
|---|---|
| 📤 Submit Group Stats | **Voxel** kind: GRF/TFCE/FDR on ALFF/ReHo/seed-to-voxel; **Matrix** kind: paired_t_fdr/NBS/TF-NBS |

See [`neuconn_app/pages_connectivity_submit/README.md`](../../../neuconn_app/pages_connectivity_submit/README.md) for per-page option details.

### Viewer pages and the project root

The viewer pages under **fMRI Analysis** — 🎯 Seed Connectivity Viewer, 🕸️
Network Viewer and 📊 Results Summary — resolve their root through the
canonical `neuconn_app.config.get_project_root`. The configured project root is
used directly; a root is inferred from `paths.bids_dir` / `paths.derivatives_dir`
only when no project root is configured.

Those pages read `<project-root>/derivatives/...`, so `paths.bids_dir` — which
names the BIDS directory — must never be used as their derivatives root, and
they never fall back to the directory the app was started in. Do not repoint
`paths.bids_dir` at the project root to make a viewer work: other pages and
scripts depend on that key meaning exactly the BIDS directory.

When a viewer still reports nothing, read the TSV directly:

```
<project-root>/derivatives/connectivity/<pipeline>/sub-<ID>/ses-<session>/network/atlas-<atlas>/
    <subject>_<session>_atlas-<atlas>_measure-<measure>_relmat[-z].tsv
```

The first column is the `Node` index; the remaining columns are the parcel
labels.

## Deprecated: self-built DiFuMo/Schaefer pipeline

The previous pipeline (`compute_local_measures.py`, `compute_network_connectivity.py`, DiFuMo256/Schaefer400 atlases) is archived at `script/archive/old_pipeline_pre_xcpd/`. The master workflow script (`script/master_full_connectivity_workflow.sh`) targets the legacy pipeline and is no longer the primary entrypoint.

See [`script/archive/old_pipeline_pre_xcpd/README.md`](../../../script/archive/old_pipeline_pre_xcpd/README.md) for what was archived and what replaced it.
