# Functional Analysis

Functional analysis turns XCP-D outputs into subject-level connectivity maps
and group-level statistics: local measures coverage, seed connectivity, network
connectivity, group voxel and matrix statistics, the mixed design and the delta
contrast, and the research-only custom voxel model.

This page is the canonical, illustrated reference for the whole analysis stage:
the normal path first, then one procedure for every problem this stage can
raise, then the technical reference.

## How to use this guide

If you are looking for "how do I do X", start with the task-based entry point
[`functional-analysis-workflows.md`](functional-analysis-workflows.md): it
assembles the procedures below into complete tasks, with starting state,
decision branches and expected final state. Come back here for the detail.

1. Follow [Normal analysis path](#normal-analysis-path) for a routine run.
2. When the app shows a message, a blocked control or a surprising state, find
   it in the [Quick issue index](#quick-issue-index) and follow that procedure.
3. Use the [Reference](#reference) sections for the output layout, the
   correction methods, the mask policy and the custom voxel restrictions.

Every issue procedure uses the same five headings — **When you see this**,
**What it means**, **Steps**, **Expected result**, **If still blocked** — and
states the **role** that may act, the **gate** involved, and the **data, backup
and audit** consequences.

Parameter values, script flags and configuration keys are **not** duplicated
here. They live in the canonical technical references:
[`connectivity-analysis.md`](connectivity-analysis.md),
[`neuconn-app.md`](neuconn-app.md) and
[`analyst-data-analysis.md`](analyst-data-analysis.md). If a run disagrees with
those pages, read the project configuration — it is the source of truth.

## About the screenshots

All screenshots on this page are **staged, synthetic demonstrations**.

* They were produced by the opt-in harness
  [`tests/e2e/functional_doc_capture.py`](../../../tests/e2e/functional_doc_capture.py),
  which reuses the isolated synthetic lane: a from-scratch project, a dynamic
  port, controlled `HOME`/`XDG_*` roots, headless Chromium at 1920×1080.
* Every subject is synthetic (`sub-901`, `sub-902`, `sub-957`) and every
  identifier in the staged data is synthetic.
* Absolute paths visible inside a few screenshots belong to the harness staging
  root, not to a real project.
* Captures are taken with the main content column constrained to this guide's
  presentation width (900px), so the text in a screenshot is the size the reader
  actually sees; each capture is then cropped to its own content extent.
* The harness **stages only**. It never writes into `docs/`; promoting a staged
  capture into this folder is a separate manual step, and every promoted file is
  hash-recorded in
  [`assets/functional-analysis/capture-manifest.json`](assets/functional-analysis/capture-manifest.json).
* States that would require clicking **Submit**, **Run**, **Approve**,
  **Cancel**, **Delete**, **Cleanup**, **Upload**, **Download** or the **FD
  approval** control are staged on disk and marked `staged` in the manifest.
  They do **not** show a real job, a real cluster or a real analysis result.
* The synthetic app server runs with a controlled `HOME`, so the harness passes
  the real user site-packages directory through `PYTHONPATH`. Without it the
  optional visualisation packages would disappear and the pages that need them
  would render their "not available" branch instead of the state this guide
  documents. Nothing else about the isolated environment changes.

## Quick issue index

| Code or symptom | Procedure |
|---|---|
| "No XCP-D outputs found for pipeline …" / the coverage table is empty | [No XCP-D outputs for the selected pipeline](#no-xcp-d-outputs-for-the-selected-pipeline) |
| The atlas you want is not in the catalog; "No atlas parcels discovered" | [Missing atlas or timeseries](#missing-atlas-or-timeseries) |
| The analysis pages read the wrong tree; `--bids-root` confusion | [Wrong project root or pipeline](#wrong-project-root-or-pipeline) |
| "No seed catalog available (XCP-D outputs not found)" | [The seed catalog is empty](#the-seed-catalog-is-empty) |
| A custom NIfTI ROI or a sphere seed is refused | [Custom NIfTI ROI or sphere seed refused](#custom-nifti-roi-or-sphere-seed-refused) |
| "Viewer error: No module named 'nilearn'" | [The nilearn viewer is unavailable](#the-nilearn-viewer-is-unavailable) |
| "Add at least one seed before submitting" | [No seed selected](#no-seed-selected) |
| "⚠️ Large submission (>500 jobs)" / "Local serial execution will take a long time" | [The job count is larger than you intended](#the-job-count-is-larger-than-you-intended) |
| "Run **pre-flight checks** before submitting to HPC" | [Pre-flight checks have not been run](#pre-flight-checks-have-not-been-run) |
| "Settings changed — please re-run pre-flight checks" | [The pre-flight result is stale](#the-pre-flight-result-is-stale) |
| "Brain mask (local) — Not found" / "Compute script (local) — Not found" | [Pre-flight checks fail](#pre-flight-checks-fail) |
| No job ID, or "No seed connectivity submissions yet" | [No submission is recorded on the page](#no-submission-is-recorded-on-the-page) |
| A job failed and the page shows no recovery path | [Recovering a job submitted outside the page](#recovering-a-job-submitted-outside-the-page) |
| "Seed-to-voxel z-map not yet computed" | [Missing zmap or parcel outputs](#missing-zmap-or-parcel-outputs) |
| "No preprocessed subjects found for pipeline …" in the Network Viewer | [Network viewer finds no subjects](#network-viewer-finds-no-subjects) |
| "Relmat file not found for …" | [Missing matrix outputs](#missing-matrix-outputs) |
| "⚠️ No matching input files found. Verify subject-level outputs exist." | [Group manifest preflight is empty](#group-manifest-preflight-is-empty) |
| "⛔ Both groups must have subjects" / fewer than two per group | [Group metadata or covariates are wrong](#group-metadata-or-covariates-are-wrong) |
| "⚠️ Fewer than 2 subjects per group" | [The sample size is too small](#the-sample-size-is-too-small) |
| "⚠️ <1000 permutations gives unreliable p-values" | [Too few permutations](#too-few-permutations) |
| "⚠️ No mask provided" / "Mask file not found on this machine" | [No mask for the group analysis](#no-mask-for-the-group-analysis) |
| The matrix branch refuses a contrast | [The matrix branch only accepts a paired contrast](#the-matrix-branch-only-accepts-a-paired-contrast) |
| `tf_nbs` is not accepted | [The matrix backend is spelled `tfnbs`](#the-matrix-backend-is-spelled-tfnbs) |
| "This configuration does not compile; no run can be offered" | [The custom model does not compile](#the-custom-model-does-not-compile) |
| "The configuration changed since the last validated preview" | [The custom preview is stale](#the-custom-preview-is-stale) |
| "requires an explicit research acknowledgement" | [The research acknowledgement is required](#the-research-acknowledgement-is-required) |
| "pTFCE cannot run: the following application configuration keys are empty" | [A required external tool is not configured](#a-required-external-tool-is-not-configured) |
| "This run is too large for a local session" | [The custom run exceeds the local workload limit](#the-custom-run-exceeds-the-local-workload-limit) |
| A large fraction of voxels is excluded | [The invalid-voxel fraction is high](#the-invalid-voxel-fraction-is-high) |
| A result shows no corrected map | [Missing corrected outputs](#missing-corrected-outputs) |
| An uncorrected or display map is being reported | [Display maps are not results](#display-maps-are-not-results) |
| A correlation map is compared without Fisher-z | [Fisher-z is applied automatically](#fisher-z-is-applied-automatically) |
| "Top N edges" is read as a result | [Top edges are a display aid](#top-edges-are-a-display-aid) |
| An `ec` result is described as directional | [EC is not causal](#ec-is-not-causal) |

## Normal analysis path

### Readiness and coverage

Open **fMRI Analysis → 👤 Subject-Level → 📊 Local Measures Coverage**, choose
the pipeline, and read which subject/session pairs have an ALFF map, a ReHo map
and which atlases are present. This page is read-only and submits nothing.

The analysis pages resolve their root through the canonical
`neuconn_app.config.get_project_root`. A configured project root is used
directly; a root is inferred from `paths.bids_dir` — only when that directory is
named `bids` and carries no unexpanded `${...}` — or from
`paths.derivatives_dir`, and only when no project root is configured.
`paths.bids_dir` is never used as the derivatives root itself. When no root can
be determined at all, the resolver returns the repository root that contains the
app, not the process working directory.

One case is **not** guarded: an explicit project root that still contains an
unexpanded `${...}` is resolved as a path, so it becomes relative to the
directory the app was started in and the page reads a tree that does not exist.
`load_config` expands templates, so this only happens when expansion fails — for
example a missing environment variable. That is a Settings problem.

The script `--bids-root` must likewise be the **project root**, not the `bids/`
subdirectory, because the XCP-D derivatives live under the project root.

### Seed connectivity

Open **📤 Submit Seed Connectivity**, choose the pipeline first, then subjects
and sessions, then build the seed list, the measures, the BOLD variant and the
output root. Read the preflight arithmetic, run the pre-flight checks, then
submit.

Seed spec formats are `atlas-<name>:<parcel>`, `sphere:<x>,<y>,<z>[,r=<mm>][,name=<n>]`
and `nifti:<path>[,name=<n>]`. The script processes one subject and one session
per invocation; the SLURM wrapper fans the same flags out over a subject list.
See [`connectivity-analysis.md`](connectivity-analysis.md) for the exact flags.

### Monitor, recover and download

Follow the job in the **📡 Monitor** tab, refresh before concluding anything,
read the log when a job fails, then download in the **⬇️ Download** tab and
verify the files on disk. **🔍 Scan HPC** recovers results that were submitted
outside the UI.

### Network connectivity

Open **📤 Submit Network Connectivity**, choose pipeline, subjects, sessions,
atlases and measures, read the preflight arithmetic, preview the command, then
submit. Networks here are **atlas-defined sets of ROIs**, not individual seeds.

### Standard group analysis

Open **📤 Submit Group Statistics** and choose **Voxel-level** or
**Matrix-level**. Choose the pipeline, the `participants.tsv` path and the
output root, then the branch-specific settings, and read the **Manifest
preflight** before submitting.

### Mixed design and delta

**2×2 mixed (group × session)** keeps both sessions in the model; **delta
(post − pre)** stacks per-subject `ses-02 − ses-01` maps. They are siblings, not
alternatives to blur together, and they are written to sibling folders
(`2x2_mixed/` and `delta/`).

The parametric route runs locally in seconds and is useful for exploration and
for checking sign conventions against `randomise`. It is **not** a substitute
for the permutation result in a publication claim.

### Custom voxel model

The structured custom voxelwise group model is a **research path**. Every output
of that engine — every estimator, every inference method — is stamped
`NOT CALIBRATED` / `exploratory`. Every MixedLM run requires an explicit,
**default-off** research acknowledgement; the acknowledgement is **not** an
approval and does not clear the stamp.

The statistic behind a MixedLM map is a Wald ratio referenced to a documented
approximate **between-within** degrees-of-freedom correction. The pre-registered
**C4** criterion is **not met** — for MixedLM or for any other estimator that
can be evaluated — and no real-cohort validation exists. The synthetic
real-cohort-like calibration study (`CAL-VOXEL-2026-12-22`) covers a bounded
subvolume of the project dilated 2 mm MNI mask, so whole-brain dilated-mask
calibration remains outstanding. pTFCE is an analytic, one-sided, within-map
step; it is **not** an empirical permutation correction and it applies **no
joint correction** across maps. Voxels that are not finite in-mask are excluded
and counted. The preview re-gates the run whenever the configuration changes. A
local run is synchronous and bounded (50 000 in-mask voxels or 900 estimated
seconds). External tool paths come from the application configuration only.
Custom results are never rendered as a randomise `corrp` report.

Frame the work as **constructing, validating and inspecting an exploratory
specification** — not as producing a publishable result.

### Interpreting and reporting

Every claim must be traceable to a number: pipeline, atlas, seed or network,
measure, model, contrast, covariates, sample size per group and per session,
exclusions, correction method, threshold, permutation count, QC evidence and
file locations.

## Issue procedures

### No XCP-D outputs for the selected pipeline

**When you see this:** "No XCP-D outputs found for pipeline **`<name>`** under
`<path>`. Run XCP-D first."

**What it means:** the selected variant has no output directory under
`derivatives/preprocessing/xcpd/`, or the project root the page reads is not the
one that holds them.

**Steps:**

1. Confirm the pipeline you selected is the one you ran.
2. Confirm the project root. The pages resolve it with
   `neuconn_app.config.get_project_root`, which uses a configured project root
   directly and infers one from `paths.bids_dir` / `paths.derivatives_dir` only
   when no project root is configured. An explicit project root that still
   contains an unexpanded `${...}` is resolved as a path, so it becomes relative
   to the directory the app was started in.
3. Check the coverage dashboard for the other variants.

**Expected result:** a coverage table for the variant you actually ran.

**If still blocked:** the XCP-D run did not complete. Return to
[`functional-preprocessing-workflows.md`](functional-preprocessing-workflows.md).

**Role:** analyst.

**Gate:** post-XCP-D QC gate (advisory in the app).

**Data, backup and audit:** nothing is written by the coverage page.

### Missing atlas or timeseries

**When you see this:** the atlas you want is not in the selector, or
"No atlas parcels discovered".

**What it means:** the atlas list is **discovered from what the selected
pipeline actually produced**, and the seed catalog is built from the atlas
timeseries TSVs of a probe subject. A missing atlas means the timeseries are not
there.

**Steps:**

1. Read `atlases_present` in the coverage table for that pipeline.
2. Open the XCP-D **Atlas reference** expander and read the catalog.
3. For a custom project atlas, ask an administrator to stage its BIDS derivative
   dataset.

**Expected result:** an atlas list that reflects the selected pipeline.

**If still blocked:** the variant was run without that atlas.

**Role:** administrator for a new dataset; analyst may read the catalog.

**Gate:** none.

**Data, backup and audit:** nothing is written by reading the catalog.

### Wrong project root or pipeline

**When you see this:** a page finds nothing although the files exist, or the
results come from a different variant than you expected.

**What it means:** the page resolves its root with
`neuconn_app.config.get_project_root`. A configured project root is used
directly; a root is inferred from `paths.bids_dir` — only when that directory is
named `bids` and carries no unexpanded `${...}` — or from
`paths.derivatives_dir`, and only when no project root is configured. When
neither yields a root, the resolver returns the repository root that contains
the app. An explicit project root that still contains an unexpanded `${...}` is
**not** guarded: it is resolved as a path, so it becomes relative to the
directory the app was started in and the page reads a tree that does not exist.
A wrong pipeline silently reads a different derivative tree.

**Steps:**

1. Read the path the page shows in its caption or warning.
2. Confirm the configured project root is the real project root, and that it
   contains no unexpanded `${...}`.
3. Confirm the pipeline selector matches the variant you intend.
4. For a script, pass `--bids-root` as the **project root**, not `bids/`.
5. Do not repoint `paths.bids_dir` at the project root to make a page work:
   that key names the BIDS directory, and other pages and scripts depend on it
   meaning exactly that.

**Expected result:** a page that reads the tree you intended.

**If still blocked:** the configuration contains an unexpanded `${...}`; that is
a Settings problem.

**Role:** administrator for the configuration; analyst may verify.

**Gate:** none.

**Data, backup and audit:** nothing is written by reading.

### The seed catalog is empty

**When you see this:** "No seed catalog available (XCP-D outputs not found)" or
"No atlas parcels discovered".

**What it means:** the catalog is built from `*_stat-mean_timeseries.tsv` files
under the selected pipeline. No file means no catalog.

**Steps:**

1. Confirm the pipeline and the project root.
2. Confirm at least one subject has an atlas timeseries TSV for that pipeline.
3. Re-open the page after the XCP-D output is in place.

**Expected result:** a catalog with the atlas parcels of that pipeline.

**If still blocked:** the atlas was not selected for that XCP-D run.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written.

### Custom NIfTI ROI or sphere seed refused

**When you see this:** "Please enter a NIfTI path", "Please enter a sphere
name", or the added seed does not appear.

**What it means:** a custom NIfTI ROI needs an existing path, and a sphere needs
a name and MNI coordinates. The page validates before adding.

**Steps:**

1. For a NIfTI ROI, give a path that exists and is readable.
2. For a sphere, give MNI x, y, z, a radius in millimetres and a name.
3. Read the seed list after adding; an empty list means nothing was added.

**Expected result:** a seed list that contains what you added.

**If still blocked:** the file is not readable from the page's process.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written until a job runs.

### The nilearn viewer is unavailable

**When you see this:** "Viewer error: No module named 'nilearn'" in the seed
viewer.

**What it means:** the optional visualisation dependency is not importable in
the app's environment. The page degrades to a message instead of failing.

**Steps:**

1. Read the completion dashboard, which does not need nilearn.
2. Read the parcel bar chart, which does not need nilearn either.
3. Ask an administrator to install the optional visualisation dependencies in
   the app environment.

**Expected result:** the dashboard and the parcel chart remain usable.

**If still blocked:** open the z-map in an external viewer.

**Role:** administrator for the environment; analyst may read the dashboard.

**Gate:** none.

**Data, backup and audit:** nothing is written.

### No seed selected

**When you see this:** "Add at least one seed before submitting."

**What it means:** the seed list is empty, so the preflight count is zero and
the submit control refuses.

**Steps:**

1. Add at least one seed in **🌱 Seed Builder**.
2. Re-read the preflight arithmetic.

**Expected result:** a non-zero job count and an enabled submit control.

**If still blocked:** the catalog is empty — see
[The seed catalog is empty](#the-seed-catalog-is-empty).

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written.

### The job count is larger than you intended

**When you see this:** "⚠️ Large submission (>500 jobs)" or "⚠️ Local serial
execution will take a long time for this workload."

**What it means:** the preflight arithmetic multiplies subjects × sessions ×
seeds (or atlases) × measures. A local run is serial and blocks the page.

**Steps:**

1. Read the arithmetic, not the button.
2. Narrow the subject, session, seed, atlas or measure selection.
3. Do not hand a large workload to the HPC route: that route is **dry-run
   only** and **execution is disabled** — it resolves and prints a plan and
   never connects, uploads or submits a job. Reduce the work to an explicit
   exploratory scope, or do not run it.

**Expected result:** a job count you intended.

**If still blocked:** split the work into several deliberate submissions.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written until a job runs.

### Pre-flight checks have not been run

**When you see this:** "⚠️ Run **pre-flight checks** before submitting to HPC."

**What it means:** an HPC submission is refused until at least one pre-flight has
run and passed. In local mode the checks are optional.

**Steps:**

1. Press **Run pre-flight checks**.
2. Read every line, including the warnings.
3. Fix the critical failures and re-run.

**Expected result:** a passing pre-flight and an enabled submit control.

**If still blocked:** see [Pre-flight checks fail](#pre-flight-checks-fail).

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written by the checks.

### The pre-flight result is stale

**When you see this:** "Settings changed — please re-run pre-flight checks."

**What it means:** the cached result belongs to a different pipeline or execution
mode. The page discards it rather than showing a result that no longer applies.

**Steps:**

1. Re-run the pre-flight checks after you finish changing settings.
2. Read the new result before submitting.

**Expected result:** a result that matches the current selection.

**If still blocked:** the settings keep changing between runs; settle them
first.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written.

### Pre-flight checks fail

**When you see this:** "❌ Brain mask (local) — Not found: …", "⚠️ Compute
script (local) — Not found locally", or "N critical check(s) failed — resolve
before submitting."

**What it means:** the local mask, the compute script or the XCP-D subject
directories are missing. In HPC mode the same checks run against the cluster.

![Pre-flight checks with a missing brain mask](assets/functional-analysis/a05-seed-preflight-missing-mask.png)

*A failing pre-flight. Synthetic demo data.*

**Steps:**

1. Read which check failed and whether it is `fail` or `warn`.
2. For the brain mask, restore `atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz`
   under the project root. Project policy requires that mask.
3. For a missing compute script, the HPC copy will be used; confirm the remote
   copy exists.
4. For missing XCP-D subjects, fix the XCP-D run rather than narrowing the
   selection silently.

**Expected result:** "All critical checks passed".

**If still blocked:** the failure is in the project files, not in the page.

**Role:** analyst; administrator for a missing project file.

**Gate:** none.

**Data, backup and audit:** nothing is written by the checks.

### No submission is recorded on the page

**When you see this:** "No seed connectivity submissions yet", or a job with no
ID.

**What it means:** the submission state lives in
`<bids parent>/.neuconn/connectivity_workflow_state.json`. A submission made
from a shell, or a lost state file, leaves the page empty.

**Steps:**

1. Use **🔍 Scan HPC** on the **⬇️ Download** tab to find results submitted
   outside the UI.
2. Confirm the state file exists and is readable.
3. Do not re-submit blindly; recover first.

**Expected result:** the results are found and downloadable.

**If still blocked:** the remote directory is unreachable; fix the connection.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** a scan is read-only; nothing on the cluster changes.

### Recovering a job submitted outside the page

**When you see this:** results exist on the cluster but the page knows nothing
about them.

**What it means:** the job was submitted from a shell or the state was lost.

**Steps:**

1. Use **🔍 Scan HPC** and choose the pipeline to scan.
2. Download what the scan finds.
3. Verify the files locally, including the `*_meta.json` mask record.
4. Record how the job was submitted, because the page will not have its
   parameters.

**Expected result:** local, verified outputs.

**If still blocked:** the remote path is wrong in the configuration.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** local files are written by the download.

### Missing zmap or parcel outputs

**When you see this:** "Seed-to-voxel z-map not yet computed for this
selection", or a seed directory without the expected files.

**What it means:** the voxel branch or the parcel branch did not complete.

**Steps:**

1. Read the seed directory: `*_atlas-<atlas>_measure-<measure>_seed-to-parcel.tsv`,
   `*_measure-<measure>_seed-to-voxel_zmap.nii.gz` and `*_meta.json`.
2. Read the job log for the missing branch.
3. Re-run only that seed and subject.

**Expected result:** all three files per seed and subject.

**If still blocked:** the input timeseries or the mask was missing.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** a re-run overwrites the previous outputs for that
seed.

### Network viewer finds no subjects

**When you see this:** "No preprocessed subjects found for pipeline `<name>`."
in the Network Viewer.

**What it means:** the viewer resolves its root through the canonical
`neuconn_app.config.get_project_root`, and never from `paths.bids_dir` as a
derivatives root. When no root can be determined the resolver returns the
repository root that contains the app; the only way the directory the app was
started in can enter is an explicit project root that still contains an
unexpanded `${...}`. This message therefore means the selected pipeline has no
XCP-D output directory under `<project-root>/derivatives/preprocessing/xcpd/`,
or the configured project root is not the one that holds them.

**Steps:**

1. Confirm the pipeline you selected is the one you ran.
2. Confirm the project root the app resolved: read `project_root` in the project
   configuration. Do **not** repoint `paths.bids_dir` at the project root to
   make this page work — that key names the BIDS directory and other pages and
   scripts depend on it meaning exactly that.
3. Read the matrix TSVs from disk instead:
   `derivatives/connectivity/<pipeline>/sub-<ID>/ses-<session>/network/atlas-<atlas>/`.
4. Do not read the empty page as evidence that the network job failed.

**Expected result:** a matrix you can read, from the files on disk.

**If still blocked:** the network job did not run for that pipeline.

**Role:** administrator for the configuration; analyst may read the files.

**Gate:** none.

**Data, backup and audit:** nothing is written by reading the page.

### Missing matrix outputs

**When you see this:** "Relmat file not found for `<subject>/<session>/<pipeline>`
— atlas=…, measure=…".

**What it means:** the expected relmat file does not exist. The viewer expects
`<subject>_<session>_atlas-<atlas>_measure-<measure>_relmat[-z].tsv` with a
`Node` index column; correlation-type measures carry the `-z` suffix.

![Network viewer reporting no preprocessed subjects](assets/functional-analysis/a10-network-viewer-no-subjects.png)

*The Network Viewer when the selected pipeline has no XCP-D output under the resolved project root. Synthetic demo data.*

**Steps:**

1. Confirm the subject, session, pipeline, atlas and measure in the message.
2. Confirm the network directory exists under
   `derivatives/connectivity/<pipeline>/<subject>/<session>/network/atlas-<atlas>/`.
3. If the file exists with a different name, the measure or the Fisher-z suffix
   does not match the selection.
4. Read the TSV directly while you check: it is a tab-separated matrix whose
   first column is the `Node` index and whose remaining columns are the parcel
   labels, so any spreadsheet or `pandas.read_csv(..., sep="\t", index_col=0)`
   will show the same numbers the heatmap would.

**Expected result:** a matrix that loads with the expected shape.

**If still blocked:** the network job did not produce that measure.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written by the check.

### Group manifest preflight is empty

**When you see this:** "⚠️ No matching input files found. Verify subject-level
outputs exist."

**What it means:** the selected pipeline, measure or contrast does not match any
subject-level output the page can find.

**Steps:**

1. Confirm the pipeline matches the variant that produced the maps.
2. Confirm the measure: `alff`, `reho` or `seed-<seed_id>`.
3. Confirm the subject-level outputs exist under
   `derivatives/connectivity/<pipeline>/sub-*/ses-*/…`.
4. For the matrix branch, confirm the matrix kind, atlas and measure.

**Expected result:** a manifest preflight that reports the files it found.

**If still blocked:** the subject-level stage did not run for that selection.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written by the preflight.

### Group metadata or covariates are wrong

**When you see this:** "⛔ Both groups must have subjects", a missing group
column, or a covariate that is reported as missing.

**What it means:** the participant table does not carry the columns the design
needs, or a declared covariate cannot be joined.

**Steps:**

1. Read `bids/participants.tsv` and confirm the `group` column and both
   sessions.
2. Confirm the group levels you typed match the values in the table exactly.
3. Confirm every declared covariate exists as a column.
4. Decide the covariates **before** looking at results, and state them.

**Expected result:** a design that compiles with the intended groups and
covariates.

**If still blocked:** a subject without a group cannot enter a group contrast.

**Role:** analyst; administrator for participant metadata edits.

**Gate:** none.

**Data, backup and audit:** nothing is written by reading the table.

### The sample size is too small

**When you see this:** "⚠️ Fewer than 2 subjects per group (N ctrl, M walk).
Results may be unreliable."

**What it means:** the design has too few observations per cell for a defensible
result.

**Steps:**

1. Read the per-group counts.
2. Widen the selection deliberately, or accept the limitation and state it.
3. Do not lower a threshold until the warning disappears.

**Expected result:** a recorded sample size and a stated limitation.

**If still blocked:** the cohort genuinely does not support the contrast.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written.

### Too few permutations

**When you see this:** "⚠️ <1000 permutations gives unreliable p-values".

**What it means:** the permutation count is below what the project treats as
defensible. The project default for a publication analysis is 5000.

**Steps:**

1. Raise the permutation count.
2. Record the number you used.

**Expected result:** a permutation count you can report.

**If still blocked:** the run time is the constraint; state the count you used
and the limitation.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written until the analysis runs.

### No mask for the group analysis

**When you see this:** "⚠️ No mask provided — scripts will auto-detect, but
dilated mask is required." or "⚠️ Mask file not found on this machine".

**What it means:** the mask is **project policy, not a hard block**. The scripts
prefer the project dilated mask, then a cached group mask, then a mask derived
from the maps themselves.

**Steps:**

1. Pass the dilated MNI mask explicitly.
2. Read the run metadata afterwards to confirm which mask was used.
3. Do not claim in a write-up that a control enforced the mask.

**What the app shows you:** resolution is unchanged — nothing refuses to run —
but read-back is strict. The 🎯 Seed Connectivity Viewer never presents a
fallback-masked map as a policy-compliant whole-brain result, and a group run
whose `input_maps` include a non-compliant sidecar is reported `NONCOMPLIANT`
as a whole.

**Expected result:** a result whose recorded mask is the dilated MNI mask.

**If still blocked:** the mask file is missing from the project.

**Role:** analyst; administrator for a missing project file.

**Gate:** none.

**Data, backup and audit:** nothing is written by the check.

### The matrix branch only accepts a paired contrast

**When you see this:** the matrix branch refuses a contrast you selected.

**What it means:** the matrix backend compares paired subject-level matrices, so
it only supports a paired contrast.

**Steps:**

1. Use `ses-02_minus_ses-01` for the matrix branch.
2. For a between-group question, use the voxel branch or the mixed design.

**Expected result:** a matrix analysis with a supported contrast.

**If still blocked:** the design needs a different branch.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written.

### The matrix backend is spelled `tfnbs`

**When you see this:** `tf_nbs` is not accepted by the script or the page.

**What it means:** the threshold-free NBS backend is spelled **`tfnbs`**, not
`tf_nbs`.

**Steps:**

1. Use `paired_t_fdr`, `nbs` or `tfnbs`.
2. Record which backend you used.

**Expected result:** a matrix analysis with an accepted backend.

**If still blocked:** the backend is not available in this environment.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written.

### The custom model does not compile

**When you see this:** "This configuration does not compile; no run can be
offered:" followed by coded errors.

**What it means:** the builder compiles the model with the same strict compiler
the run would use, and withholds both the preview and the run control when it
fails.

**Steps:**

1. Read every error code and message.
2. Fix the design: group levels, session pair, random intercept, covariate
   scopes or contrast definitions.
3. Do not work around a compile error by running the script directly.

**Expected result:** a configuration that compiles.

**If still blocked:** the cohort does not support the design.

**Role:** analyst.

**Gate:** research gate.

**Data, backup and audit:** nothing is written.

### The custom preview is stale

**When you see this:** "The configuration changed since the last validated
preview. Validate again before running."

**What it means:** the fingerprint of the validated preview no longer matches
the current configuration, so the run control is disabled.

**Steps:**

1. Press **Validate and preview** again.
2. Read the new preview before running.

**Expected result:** a fresh preview and an enabled run control.

**If still blocked:** the configuration keeps changing between renders.

**Role:** analyst.

**Gate:** research gate.

**Data, backup and audit:** nothing is written by validating.

### The research acknowledgement is required

**When you see this:** "… is gated as RESEARCH ONLY / NOT CALIBRATED and
requires an explicit research acknowledgement."

**What it means:** every MixedLM run — uncorrected, FDR-corrected or pTFCE —
requires the acknowledgement, because the MixedLM statistic itself is the
uncalibrated quantity. The acknowledgement is **default off**.

**Steps:**

1. Read the exact text you are asked to acknowledge.
2. Tick the checkbox only if you understand that the path is research only and
   not calibrated.
3. Remember that the acknowledgement is **not** an approval: it does not clear
   the `NOT CALIBRATED` stamp and does not make the output reportable.

**Expected result:** a plan that builds, with the stamp still in place.

**If still blocked:** the estimator you chose is not offered for this design.

**Role:** analyst.

**Gate:** research gate (gated in code).

**Data, backup and audit:** nothing is written by the acknowledgement.

### A required external tool is not configured

**When you see this:** "pTFCE cannot run: the following application
configuration keys are empty: ptfce_rscript, ptfce_smoothest."

**What it means:** executable paths are read from the application configuration
only; the page never accepts a typed command. An empty key means no pTFCE run
can be offered.

![pTFCE refused because the external tool keys are empty](assets/functional-analysis/a19-custom-voxel-missing-tools.png)

*Missing external tools. Synthetic demo data.*

**Steps:**

1. Ask an administrator to set the keys under **Settings → External Tools**.
2. Do not type an executable path into the page; there is no field for one.

**Expected result:** a pTFCE run that can be offered.

**If still blocked:** the tool is not installed on the target.

**Role:** administrator.

**Gate:** research gate.

**Data, backup and audit:** nothing is written.

### The custom run exceeds the local workload limit

**When you see this:** "This run is too large for a local session (limit: 50000
in-mask voxels or 15 estimated minutes)."

**What it means:** a local run is synchronous: the session is blocked until it
finishes, it cannot be cancelled from the page and it does not continue in the
background. The local route is **not a whole-brain analysis route**: it is
capped at 50 000 in-mask voxels and 15 estimated minutes, so a whole-brain
dilated-MNI mask cannot run there.

**Steps:**

1. Do not hand the run to the HPC route: that route is **dry-run only** and
   **execution is disabled** — it never connects, uploads or submits a job, so
   it cannot run this workload for you.
2. Reduce the mask to an explicit **exploratory** mask and say so, or do not
   run the model at all.
3. Do not treat the smaller mask as a substitute for the project mask policy:
   whole-brain voxelwise work must still use
   `atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz`, and a reduced-mask local run
   is **not** a whole-brain analysis.
4. This path stays research only: every output is stamped `NOT CALIBRATED` and
   no real-cohort result may be produced or reported with it.

**Expected result:** a run that fits the route you chose, or no run at all.

**If still blocked:** the mask could not be read, so no estimate is shown.

**Role:** analyst.

**Gate:** research gate.

**Data, backup and audit:** nothing is written until the run starts.

### The invalid-voxel fraction is high

**When you see this:** the run panel reports a large `n_excluded_voxels` or a
high `exclusion_fraction`.

**What it means:** voxels that are not finite in-mask are excluded and counted.
A high fraction usually means the maps and the mask do not agree.

**Steps:**

1. Read `n_voxels`, `n_valid_voxels`, `n_excluded_voxels` and
   `exclusion_fraction`.
2. Check that the mask is the one the maps were computed with.
3. Read `failure_counts` for the reason.

**Expected result:** an exclusion fraction you can explain.

**If still blocked:** the maps and the mask belong to different spaces.

**Role:** analyst.

**Gate:** research gate.

**Data, backup and audit:** nothing is written by reading the panel.

### Missing corrected outputs

**When you see this:** a result row shows a t-statistic but no corrected map.

**What it means:** the correction step did not produce a `corrp` map, so the
result is not corrected.

**Steps:**

1. Read the result card for which correction was requested.
2. Look for the corrected file next to the statistic.
3. If it is missing, the correction step failed; read its log.

**Expected result:** a corrected map you can report.

**If still blocked:** re-run the correction step; do not report the uncorrected
statistic.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** a re-run overwrites the previous outputs for that
contrast.

### Display maps are not results

**When you see this:** an uncorrected or thresholded display map is being
presented as a finding.

**What it means:** a display map is for looking at, not for claiming. A TFCE
`corrp` output is already FWE-controlled; applying a second FWE step on top of it
is wrong.

**Steps:**

1. State the correction method, the threshold and the permutation count.
2. Present the corrected map as the result and the display map as an
   illustration.
3. Never report an uncorrected map as a result.

**Expected result:** a claim that names its correction.

**If still blocked:** the correction did not run; see
[Missing corrected outputs](#missing-corrected-outputs).

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written.

### Fisher-z is applied automatically

**When you see this:** a correlation map is compared across subjects without a
Fisher-z transform.

**What it means:** correlation-type measures are Fisher-z transformed before
group statistics. `mutual_information` is excluded from that transform.

**Steps:**

1. Confirm which measure produced the map.
2. Confirm the transform was applied before the group step.
3. Do not apply it twice.

**Expected result:** a group statistic computed on the transformed maps.

**If still blocked:** the map came from a measure that is not transformed.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written.

### Top edges are a display aid

**When you see this:** a "Top N edges" table is quoted as a result.

**What it means:** the top-edge table ranks edges by magnitude for inspection.
It is not a corrected inference.

**Steps:**

1. Read the corrected result first.
2. Use the top-edge table only to describe what the corrected result contains.

**Expected result:** a claim that rests on the corrected result.

**If still blocked:** there is no corrected result; see
[Missing corrected outputs](#missing-corrected-outputs).

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written.

### EC is not causal

**When you see this:** an `ec` result is described as directional or causal.

**What it means:** `ec` is a connectivity variant with different denoising and
bandpass settings. It still censors high-motion volumes at a looser FD threshold
and writes `censored` output. It is **not** a causal-inference method.

**Steps:**

1. Describe `ec` as a connectivity variant.
2. Report associations and pre→post differences only.
3. Never write that an `ec` result shows "A drives B".

**Expected result:** a claim that does not overstate direction or cause.

**If still blocked:** the study is observational; causality is not available.

**Role:** analyst.

**Gate:** none.

**Data, backup and audit:** nothing is written.

## Reference

### Output layout

```
derivatives/connectivity/<pipeline>/sub-<ID>/ses-<session>/seed/<seed-id>/
    *_atlas-<atlas>_measure-<measure>_seed-to-parcel.tsv
    *_measure-<measure>_seed-to-voxel_zmap.nii.gz
    *_meta.json

derivatives/connectivity/<pipeline>/sub-<ID>/ses-<session>/network/atlas-<atlas>/
    <subject>_<session>_atlas-<atlas>_measure-<measure>_relmat[-z].tsv
```

Group outputs add a **model** layer so different statistical approaches live in
sibling folders:

```
derivatives/connectivity/<pipeline>/group/seed/<seed>/measure-<measure>/
├── 2x2_mixed/
│   ├── randomise_outputs/
│   └── lmm_outputs/
└── delta/
    ├── delta_maps/
    └── randomise_outputs/
```

`<seed-id>` is the filesystem-safe identifier derived from the seed spec. Every
path is derived from the project configuration; do not hardcode one.

### Correction methods

- **Voxel branch** — GRF (cluster extent), TFCE (permutation) or FDR
  (Benjamini-Hochberg).
- **Matrix branch** — `paired_t_fdr`, `nbs` or `tfnbs`. The threshold-free NBS
  backend is spelled **`tfnbs`**.
- **Permutations** — 5000 is the project default for a publication analysis.
- **TFCE `corrp`** — already FWE-controlled; do not apply a second FWE step.

### Mask policy

Every whole-brain voxelwise analysis **must** apply
`atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz`. This is project policy and it is
**not** uniformly enforced by the code — see
[No mask for the group analysis](#no-mask-for-the-group-analysis).

### Policy versus enforcement

| Control | What the software actually does |
|---|---|
| **FD gate** | **Hard block.** Until the thresholds are approved, the XCP-D run panel does not render its run controls. |
| **Post-XCP-D QC gate** | **Advisory.** The analysis submit pages do not refuse to dispatch when it is not approved. |
| **HPC pre-flight** | **Enforced for HPC submission.** The page refuses an HPC submit until a pre-flight has run and passed. |
| **Brain mask** | **Policy, not a block.** Scripts fall back and record what they used. |
| **Custom voxel research gate** | **Gated in code.** A MixedLM plan is refused without the acknowledgement, and every output is stamped `NOT CALIBRATED`. |

### Roles

| Role | Analysis |
|---|---|
| `admin` | everything, plus Settings and administrator-only overrides |
| `analyst` | submit, monitor, cancel and clean up **analysis** jobs through the controls each page renders; no Settings |
| `ra` | Data Ingest and Data QC only — no analysis categories |

### State files

| Path | Contents |
|---|---|
| `<bids parent>/.neuconn/connectivity_workflow_state.json` | connectivity submission state |
| `<bids parent>/.neuconn/xcpd_pipeline_state.json` | pipeline step statuses and gate approvals |
| `derivatives/pipeline_runs/` | SLURM scripts, run manifests, log references |

## Related guides

- Analysis tasks:
  [`functional-analysis-workflows.md`](functional-analysis-workflows.md)
- Preprocessing reference:
  [`functional-preprocessing.md`](functional-preprocessing.md)
- Preprocessing tasks:
  [`functional-preprocessing-workflows.md`](functional-preprocessing-workflows.md)
- Analyst end-to-end guide:
  [`analyst-data-analysis.md`](analyst-data-analysis.md)
- Connectivity analysis: [`connectivity-analysis.md`](connectivity-analysis.md)
- App overview: [`neuconn-app.md`](neuconn-app.md)
