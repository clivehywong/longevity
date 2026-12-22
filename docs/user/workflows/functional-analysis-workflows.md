# Functional Analysis Task Workflows

This page is the **task-based entry point** for functional analysis. Start here,
find the job you have to do, and follow that workflow end to end.

The **detailed, authoritative reference** is
[`functional-analysis.md`](functional-analysis.md): the normal analysis path,
one procedure for every problem this stage can raise, and the technical
reference. This page does not repeat that material — it assembles it into
complete tasks and links to the exact section you need.

Parameter tables, script flags and configuration keys are **not** duplicated
here. They live in the canonical technical references:
[`connectivity-analysis.md`](connectivity-analysis.md),
[`neuconn-app.md`](neuconn-app.md) and
[`analyst-data-analysis.md`](analyst-data-analysis.md).

## What do you need to do?

| Your goal | Stage | Primary role | Workflow |
|---|---|---|---|
| Confirm XCP-D coverage and that the analysis root is right | before any run | analyst | [1. Confirm readiness and local coverage](#1-confirm-readiness-and-local-coverage) |
| Build seeds and run subject-level seed connectivity | subject level | analyst | [2. Build seeds and run seed connectivity](#2-build-seeds-and-run-seed-connectivity) |
| Follow a seed job, recover it, download it and look at the maps | subject level | analyst | [3. Monitor, recover, download and view seed results](#3-monitor-recover-download-and-view-seed-results) |
| Run network connectivity and interpret a matrix | subject level | analyst | [4. Run network connectivity and interpret the matrix](#4-run-network-connectivity-and-interpret-the-matrix) |
| Run the standard voxel or matrix group analysis | group level | analyst | [5. Run the standard voxel or matrix group analysis](#5-run-the-standard-voxel-or-matrix-group-analysis) |
| Choose between the 2×2 mixed design and the delta contrast | group level | analyst | [6. Choose between the mixed design and the delta contrast](#6-choose-between-the-mixed-design-and-the-delta-contrast) |
| Construct and inspect an exploratory custom voxel specification | group level | analyst | [7. Construct and inspect a custom voxel specification](#7-construct-and-inspect-a-custom-voxel-specification) |
| Report a result so that every claim is traceable | reporting | analyst | [8. Interpret and report a result](#8-interpret-and-report-a-result) |

## Before you start

- **Project.** Every workflow below assumes the **Longevity** project. The
  application code is shared with Loneliness, but Loneliness exposes **no**
  analysis categories at all, so none of these pages exist there, and no
  analysis is configured for it. Do not read a missing page as a permission
  problem.
- **Roles.** **RA** means a project-authorized research assistant; **analyst**
  means an RA-level ingest and QC account that additionally sees the analysis
  categories; **admin** means an administrator. An analyst may submit, monitor,
  cancel and clean up **analysis** jobs through the controls each page renders.
  An analyst may **not** change Settings, manage accounts, apply Data QC
  exclusions, or use any administrator-only override.
- **Preprocessing comes first.** The gate chain is
  `fMRIPrep → fMRIPrep QC → FD → [FD gate] → XCP-D → post-XCP-D QC → [QC gate] →
  subject level → group level`. Follow
  [`functional-preprocessing-workflows.md`](functional-preprocessing-workflows.md)
  first. The FD gate is the one gate the app enforces in code; the QC gate is a
  review obligation, not a hard block on the analysis pages.
- **XCP-D has already regressed confounds.** Do not re-add motion, aCompCor or
  any other noise regressor downstream. The only post-XCP-D processing that is
  allowed is bandpass filtering (when the variant has not already done it),
  spatial smoothing, and the connectivity computation itself.
- **EC is not causal.** `ec` is a connectivity variant with different denoising
  and bandpass settings. It still censors high-motion volumes at a looser FD
  threshold and writes `censored` output. Never describe it as directional or
  causal evidence.
- **The dilated MNI mask is policy, not a hard block.** Whole-brain voxelwise
  work must apply `atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz`. Some scripts
  fall back to another mask, or to no mask, and record what they used. Verify
  the recorded mask; do not claim a control enforced it. The app's read-back is
  stricter than the scripts: the 🎯 Seed Connectivity Viewer never shows a
  fallback-masked map as a policy-compliant whole-brain result, and a group
  report whose input maps are non-compliant is itself reported `NONCOMPLIANT`.
- **The custom voxel model is research only.** Every output of that engine is
  stamped `NOT CALIBRATED` / exploratory, and every MixedLM run requires an
  explicit, default-off research acknowledgement. See workflow 7.
- **Examples.** All examples use the synthetic cast `sub-901`, `sub-902` and
  `sub-957` with sessions `ses-01` and `ses-02`. No real subject appears
  anywhere on this page.
- **Privacy.** Never write the scanner's participant name, participant ID or birth date
  into a note, a ticket, a figure caption or a commit message. Refer to subjects
  by BIDS label only.

![Local Measures Coverage dashboard with the pipeline selector and the coverage metrics](assets/functional-analysis/a01-local-coverage.png)

*Coverage metrics for the selected pipeline. Synthetic demo data.*

![Coverage table listing subject, session, ALFF, ReHo and the atlases present](assets/functional-analysis/a02-local-coverage-table.png)

*Per-subject coverage. Synthetic demo data.*

## Where the screenshots come from

Every screenshot on this page is a **staged, synthetic demonstration** produced
by the opt-in harness
[`tests/e2e/functional_doc_capture.py`](../../../tests/e2e/functional_doc_capture.py).
Subjects are synthetic (`sub-901`, `sub-902`, `sub-957`) and no real project,
cluster, cohort or job is involved.

The harness **stages only**. It never writes into `docs/`; promoting a staged
capture into
[`assets/functional-analysis/`](assets/functional-analysis/) is a separate
manual step, and every promoted file is hash-recorded in
[`assets/functional-analysis/capture-manifest.json`](assets/functional-analysis/capture-manifest.json).

States that would require clicking **Submit**, **Run**, **Approve**, **Cancel**,
**Delete**, **Cleanup**, **Upload**, **Download** or the **FD approval** control
are **staged on disk** and are marked as staged in the manifest. No screenshot
on this page shows a real job, a real cluster or a real analysis result.

---

## 1. Confirm readiness and local coverage

**Use this when:** you are about to start analysis and need to know which
subjects and sessions actually have XCP-D output for the pipeline you intend to
use.

**Starting state:** preprocessing has run; some variants may be complete, some
partial, and the project root may not be the one you assume.

**Role and safety:** analyst. This workflow is read-only — it submits nothing.

**Steps:**

1. Confirm the **project root** the pages will use. The analysis pages resolve it
   through the canonical `neuconn_app.config.get_project_root`. A configured
   project root is used directly; a root is inferred from `paths.bids_dir` —
   only when that directory is named `bids` and carries no unexpanded `${...}` —
   or from `paths.derivatives_dir`, and only when no project root is configured.
   `paths.bids_dir` is never used as the derivatives root itself, and when no
   root can be determined the resolver returns the repository root that contains
   the app. One case is **not** guarded: an explicit project root that still
   contains an unexpanded `${...}` is resolved as a path, so it becomes relative
   to the directory the app was started in. The script `--bids-root` must
   likewise be the **project root**, not the `bids/` subdirectory, because the
   XCP-D derivatives live under the project root.
2. Open **fMRI Analysis → 👤 Subject-Level → 📊 Local Measures Coverage**.
3. Choose the **Pipeline** you will analyse. The coverage table is per pipeline;
   a variant you did not run will report nothing.
4. Read the metrics and the table: which subject/session pairs have an ALFF map,
   a ReHo map and which atlases are present.
5. Confirm the **atlas** you plan to use is in `atlases_present`. The atlas
   selector on the submit pages is discovered from what the selected pipeline
   actually produced.
6. Check the mask. Voxelwise work must use the dilated MNI mask; confirm the
   file exists under the project `atlases/` directory.

**Decision branches:**

- **The pipeline reports no outputs** → you are looking at the wrong variant, or
  XCP-D has not run. See
  [`functional-analysis.md#no-xcp-d-outputs-for-the-selected-pipeline`](functional-analysis.md#no-xcp-d-outputs-for-the-selected-pipeline).
- **The atlas you want is missing** → the variant did not produce it, or the
  atlas dataset is not staged. See
  [`functional-analysis.md#missing-atlas-or-timeseries`](functional-analysis.md#missing-atlas-or-timeseries).
- **A subject is missing a session** → it cannot enter a longitudinal contrast.
  Fix the cause before continuing.
- **The project root is wrong** → the pages resolve the project root canonically
  and fall back to the repository root that contains the app only when no root
  can be determined. An explicit project root that still contains an unexpanded
  `${...}` is resolved as a path, so it becomes relative to the directory the
  app was started in. Either way it is a Settings problem; do not repoint
  `paths.bids_dir` at the project root to work around it.

**Expected final state:** a written note naming the pipeline, the atlas, the
subject/session pairs that will enter the analysis, and the mask file you will
use. Nothing on disk has changed.

**What not to do:** do not assume a subject is usable because it appears in
BIDS; do not analyse a pipeline you did not run; do not skip the mask check; do
not start a run before reading the coverage table. See
[`functional-analysis.md#readiness-and-coverage`](functional-analysis.md#readiness-and-coverage).

---

## 2. Build seeds and run seed connectivity

**Use this when:** you need seed-to-parcel and seed-to-voxel maps for one or
more seeds.

**Starting state:** XCP-D outputs exist for the pipeline; the post-XCP-D QC gate
has been reviewed; no seed job has been submitted for this selection.

**Role and safety:** analyst. Submitting is a real cluster action (or a
synchronous local run). Review pipeline, atlas, seeds, measures, subject list and
output location before you submit.

**Steps:**

1. Open **fMRI Analysis → 👤 Subject-Level → 📤 Submit Seed Connectivity**.
2. Choose **Pipeline** first, then the **Subjects** and **Sessions**. Changing
   the pipeline resets the seed selection, so pick in that order.
3. Build the seed list in **🌱 Seed Builder**. Three sources are available:
   **Atlas parcel** (from the XCP-D atlas catalog), **Custom NIfTI ROI** (a path
   you type) and **Sphere from coordinates** (MNI x, y, z and a radius).

   ![Seed builder with the atlas parcel source selected](assets/functional-analysis/a03-seed-builder.png)

   *Seed builder. Synthetic demo data.*

4. Add at least one seed. A seed list that is empty makes the preflight count
   zero and the submit control refuse.
5. Choose the **Measures** (any subset of the eight) and the **BOLD variant**.
6. Choose the **Output root**.
7. Choose the **Execution target**. **Local (serial, this workstation)** runs
   the subjects one after another and blocks the page; **HPC (SLURM batch)**
   submits a cluster job.
8. Read the **Preflight** arithmetic and make sure the job count is what you
   intend.

   ![Preflight arithmetic for the current selection](assets/functional-analysis/a04-seed-preflight-count.png)

   *Preflight arithmetic. Synthetic demo data.*

9. Run **Run pre-flight checks**. In HPC mode this also checks the cluster; in
   local mode it only checks the local files.

   ![Pre-flight checks with a missing brain mask](assets/functional-analysis/a05-seed-preflight-missing-mask.png)

   *A failing pre-flight: the brain mask is missing. Synthetic demo data.*

10. Read the result. A critical failure blocks an HPC submission.

    ![Pre-flight checks passing with the local brain mask and XCP-D outputs found](assets/functional-analysis/a06-seed-preflight-pass.png)

    *A passing pre-flight. Synthetic demo data.*

11. Submit, and keep the job ID.

**Decision branches:**

- **The preflight fails on the brain mask** → the mask is missing locally. That
  is a project-file problem, not something to work around. See
  [`functional-analysis.md#pre-flight-checks-fail`](functional-analysis.md#pre-flight-checks-fail).
- **The job count is very large** → narrow the subject, session, seed or measure
  selection. A local serial run of hundreds of jobs blocks the page for hours.
- **You selected the wrong pipeline** → the page silently reads a different
  derivative tree. Go back and re-check.
- **The seed catalog is empty** → XCP-D atlas timeseries are missing for that
  pipeline.

**Expected final state:** a submitted job with a recorded ID, a seed list that
matches what you reviewed, and an output root you can find again.

**What not to do:** do not submit without reading the preflight arithmetic; do
not submit an HPC job with failing pre-flight checks; do not re-add motion or
aCompCor regressors after XCP-D; do not hardcode an output path; do not treat a
disabled control as a permission problem. See
[`functional-analysis.md#seed-connectivity`](functional-analysis.md#seed-connectivity).

---

## 3. Monitor, recover, download and view seed results

**Use this when:** a seed job has been submitted, has failed, or has finished and
its outputs have to come back and be inspected.

**Starting state:** a submission exists (or the page state was lost), and the
outputs may be local, remote, or both.

**Role and safety:** analyst. **Cancel** and **Download** are real actions; the
download writes to the project and remote cleanup is irreversible.

**Steps:**

1. Open the **📡 Monitor** tab and read the submission list and the status
   filter. An empty list means nothing has been submitted from this page.

   ![Seed monitor tab with no submissions](assets/functional-analysis/a07-seed-monitor-empty.png)

   *No submissions recorded on this page. Synthetic demo data.*

2. Use the per-submission **🔁 Refresh** control to re-read the cluster state.
   Do not conclude a job failed from a stale view.
3. If a job failed, read its log before you act.
4. Open the **⬇️ Download** tab. The page lists completed HPC jobs and offers a
   per-submission download, plus **🔍 Scan HPC** to find results that were
   submitted outside the UI.
5. After downloading, verify the files on disk: the seed directory, the
   seed-to-parcel TSV, the seed-to-voxel z-map and the `*_meta.json`. The
   metadata records which mask was actually used.
6. Open **fMRI Analysis → 👤 Subject-Level → 🎯 Seed Connectivity Viewer** and
   read the completion dashboard before looking at a single map.

   ![Seed connectivity viewer completion dashboard and seed selection](assets/functional-analysis/a08-seed-viewer-dashboard.png)

   *Completion dashboard and seed selection. Synthetic demo data.*

**Decision branches:**

- **The monitor shows nothing** → the submission state was lost, or the job was
  submitted from a shell. Use **🔍 Scan HPC** to recover it.
- **The download is partial** → do not clean up. Re-run the download for the
  missing seeds.
- **The z-map is missing but the parcel TSV exists** → the voxel branch did not
  complete; check the log.
- **The recorded mask is not the project mask** → re-run with the mask supplied
  explicitly, and do not claim the control enforced it.

**Expected final state:** verified local seed outputs whose metadata records the
mask actually used, and a viewer state you have read.

**What not to do:** do not clean up before downloading and verifying; do not
report a map whose mask you have not checked; do not treat an empty monitor as
proof that nothing ran; do not run a hand-written `scancel` or `rm` to reach
something a disabled control protects. See
[`functional-analysis.md#monitor-recover-and-download`](functional-analysis.md#monitor-recover-and-download).

---

## 4. Run network connectivity and interpret the matrix

**Use this when:** you need parcel × parcel connectivity matrices and want to
read them correctly.

**Starting state:** XCP-D outputs exist for the pipeline and the atlas.

**Role and safety:** analyst. Networks here are **atlas-defined sets of ROIs**,
not individual seeds. Submitting is a real cluster action.

**Steps:**

1. Open **fMRI Analysis → 👤 Subject-Level → 📤 Submit Network Connectivity**.
2. Choose **Pipeline**, then **Subjects** and **Sessions**. The atlas list is
   discovered from what the pipeline produced.
3. Choose the **Atlases** and the **Measures**, then the **Output root**.
4. Read the **Preflight** arithmetic: subjects × sessions × atlases × measures.

   ![Network submit page with the discovered atlas and the preflight arithmetic](assets/functional-analysis/a09-network-preflight.png)

   *Network preflight. Synthetic demo data.*

5. Build the command preview and read it before submitting.
6. Submit and keep the job ID.
7. To read a matrix, open **fMRI Analysis → 👤 Subject-Level → 🕸️ Network
   Viewer**. The page resolves the **project root** through the canonical
   `neuconn_app.config.get_project_root`; it never reads the derivatives from
   `paths.bids_dir` itself, and it falls back to the repository root that
   contains the app only when no root can be determined.

   ![Network viewer reporting no preprocessed subjects](assets/functional-analysis/a10-network-viewer-no-subjects.png)

   *The Network Viewer when the selected pipeline has no XCP-D output under the resolved project root. Synthetic demo data.*

8. When the selected pipeline does have XCP-D output, the page shows the full
   parcel × parcel matrix as a heatmap with the atlas, measure and shape in the
   caption.

   ![Network matrix heatmap for one subject and session](assets/functional-analysis/a11-network-matrix-heatmap.png)

   *Parcel × parcel heatmap. Synthetic demo data.*

9. Read the caption before the colours: it names the pipeline, subject, session,
   atlas, measure and matrix shape. A correlation-type measure is Fisher-z
   transformed; `mutual_information` is not.
10. To check a matrix without the page, read the TSV directly under
    `derivatives/connectivity/<pipeline>/sub-<ID>/ses-<session>/network/atlas-<atlas>/`:
    the first column is the `Node` index and the remaining columns are the
    parcel labels.

**Decision branches:**

- **The Network Viewer reports no preprocessed subjects** → the selected
  pipeline has no XCP-D output under the resolved project root, or the
  configured project root is not the one that holds the derivatives. Read the
  matrix TSVs from disk instead; do **not** repoint `paths.bids_dir` at the
  project root to make the page work. See
  [`functional-analysis.md#network-viewer-finds-no-subjects`](functional-analysis.md#network-viewer-finds-no-subjects).
- **The atlas list is empty** → the pipeline produced no atlas timeseries.
- **The matrix shape is wrong** → the relmat belongs to a different atlas or
  measure than the one selected.

**Expected final state:** submitted network jobs and a matrix you have read with
its caption, or a matrix you have read directly from the TSV on disk.

**What not to do:** do not read a heatmap without its caption; do not treat a
network as a seed; do not describe an `ec` matrix as causal; do not submit
without reading the preflight arithmetic. See
[`functional-analysis.md#network-connectivity`](functional-analysis.md#network-connectivity).

---

## 5. Run the standard voxel or matrix group analysis

**Use this when:** subject-level outputs exist and you need a group result with
the project's standard correction methods.

**Starting state:** subject-level seed and/or network outputs exist; the group
model, covariates and exclusions are decided.

**Role and safety:** analyst. Submitting is a real cluster action. Decide the
covariates **before** looking at results, and state them.

**Steps:**

1. Open **fMRI Analysis → 👥 Group-Level → 📤 Submit Group Statistics**.
2. Choose the **Analysis Template**. **Voxel-level** and **Matrix-level** are
   the standard branches; **Mixed-Design** is workflow 6; **Custom Voxel Model**
   is workflow 7.
3. Choose the **Pipeline**, the `participants.tsv` path and the **Output root**.
4. For the voxel branch, choose the **Measure**, the **Contrast**, the
   **Correction method** and the **Brain mask path**, then read the **Manifest
   preflight**.

   ![Voxel branch settings for measure, contrast, correction and mask](assets/functional-analysis/a12-group-voxel-settings.png)

   *Voxel-level settings. Synthetic demo data.*

   ![Voxel manifest preflight reporting no matching input files](assets/functional-analysis/a12b-group-voxel-preflight.png)

   *The voxel manifest preflight found no matching input files. Synthetic demo data.*

5. For the matrix branch, choose the **Matrix kind**, **Atlas**, **Measure**,
   **Contrast** and **Statistical method**, then read the manifest preflight.

   ![Matrix branch settings for kind, atlas, measure, contrast and method](assets/functional-analysis/a13-group-matrix-settings.png)

   *Matrix-level settings. Synthetic demo data.*

   ![Matrix manifest preflight reporting the files it found](assets/functional-analysis/a13b-group-matrix-preflight.png)

   *The matrix manifest preflight. Synthetic demo data.*

6. Read the manifest preflight **before** submitting. "No matching input files"
   means the pipeline, measure or subject-level outputs do not match the
   selection.
7. Build the command preview, read it, then submit.
8. Read the result in **📊 Results Summary**.

   ![Group results summary with the analysis counts](assets/functional-analysis/a15-group-results-summary.png)

   *Group results summary. Synthetic demo data.*

**Decision branches:**

- **The manifest preflight is empty** → wrong pipeline, wrong measure, or the
  subject-level outputs are not where the page expects them. See
  [`functional-analysis.md#group-manifest-preflight-is-empty`](functional-analysis.md#group-manifest-preflight-is-empty).
- **A group has too few subjects** → the page warns. Do not lower the threshold
  until it passes.
- **The mask path is wrong or missing** → the page warns and the scripts will
  auto-detect. Project policy requires the dilated mask; pass it explicitly.
- **Fewer than 1000 permutations** → the page warns that the p-values are
  unreliable.

**Expected final state:** a submitted group job whose model, covariates,
exclusions, correction method, threshold and permutation count you have written
down.

**What not to do:** do not choose covariates after seeing results; do not report
an uncorrected map as a result; do not run with a mask you have not checked; do
not treat a "no matching input files" warning as something to submit anyway. See
[`functional-analysis.md#standard-group-analysis`](functional-analysis.md#standard-group-analysis).

---

## 6. Choose between the mixed design and the delta contrast

**Use this when:** you have to decide which group model answers your question.

**Starting state:** subject-level maps exist for both sessions of the included
subjects, and the group column is populated.

**Role and safety:** analyst. The two models are **siblings, not alternatives to
blur together**. State which one you used, and why.

**Steps:**

1. Write down the question. **2×2 mixed (group × session)** asks whether the
   pre→post change differs between groups and what the main effects are. **Delta
   (post − pre)** asks what the per-subject change looks like and whether it
   differs by group.
2. Open **fMRI Analysis → 👥 Group-Level → 📤 Submit Group Statistics** and
   choose **Mixed-Design Group Analysis**.

   ![Mixed-design setup section with the analysis description](assets/functional-analysis/a14-group-mixed-design.png)

   *Mixed-design setup. Synthetic demo data.*

3. Choose the **Pipeline**, the **Measure** and the **Map type** (Seed FC, ALFF
   or ReHo).
4. Choose the **Seed source**. **Catalog** lists seeds that already have
   subject-level outputs; **Manual entry** takes a token you type.
5. Set the **Number of permutations** and the **Correction method**. The
   parametric route runs locally in seconds and is useful for exploration and
   for checking sign conventions; it is **not** a substitute for the
   permutation result in a publication claim.
6. Set the **Brain mask** and the **Mean FD cutoff**, then **🔍 Validate Zmaps**
   and **📊 Preview Design**.
7. Read the validation result. If it reports no valid maps, the subject-level
   outputs are missing or the pipeline is wrong.
8. Read the design preview, then submit.

**Decision branches:**

- **The delta contrast** stacks per-subject `ses-02 − ses-01` maps; the mixed
  design keeps both sessions in the model. They are written to sibling folders
  (`2x2_mixed/` and `delta/`), never into one another.
- **A subject is missing a session** → it cannot enter either model. Exclude it
  deliberately and document it.
- **The parametric route disagrees with randomise** → the sign convention or the
  design is wrong. Investigate before reporting anything.
- **The validation reports missing maps** → see
  [`functional-analysis.md#missing-zmap-or-parcel-outputs`](functional-analysis.md#missing-zmap-or-parcel-outputs).

**Expected final state:** a submitted group analysis whose model, contrast,
covariates, exclusions, correction and permutation count are recorded, and a
written statement of which model you used and why.

**What not to do:** do not present a delta result as a mixed-design result; do
not use the parametric fast path as a publication claim; do not apply a second
FWE step on top of a TFCE `corrp` map; do not report an uncorrected map as a
result. See
[`functional-analysis.md#mixed-design-and-delta`](functional-analysis.md#mixed-design-and-delta).

---

## 7. Construct and inspect a custom voxel specification

**Use this when:** you are doing **method development** and need to construct,
validate and inspect an exploratory voxelwise model specification.

**Starting state:** subject-level maps exist; you understand that this path is
research only.

**Role and safety:** analyst. **Every output of this engine is stamped
`NOT CALIBRATED` / exploratory.** Every MixedLM run requires an explicit,
**default-off** research acknowledgement. Ticking that acknowledgement is **not**
an approval: it does not clear the stamp, and it does not make the output
reportable.

**Steps:**

1. Open **fMRI Analysis → 👥 Group-Level → 📤 Submit Group Statistics** and
   choose **Custom Voxel Model (structured builder)**.
2. In **Inputs**, choose the **Pipeline** and the **Map family**. For a seed
   family, type the full seed token and the measure; both are matched exactly.
3. Read **Discovered N map(s)**. Nothing discovered means no run can be offered.
4. Choose the participant metadata table. Declared covariates that cannot be
   joined are reported as missing.
5. In **Model**, choose the **Response unit**, the **Estimator** and the
   **Inference**. MixedLM requires the random subject intercept.
6. Read the **research gate**. For a MixedLM run the acknowledgement checkbox
   appears **unchecked** and the builder refuses to build a plan until it is
   ticked.

   ![Default-off research acknowledgement and the refusal it produces](assets/functional-analysis/a16-custom-voxel-research-gate.png)

   *The acknowledgement is default off, and the builder refuses the plan until it
   is ticked. Synthetic demo data.*

7. Tick the acknowledgement, then press **Validate and preview**. Read the
   cohort and design sections.

   ![Validated preview showing the cohort counts](assets/functional-analysis/a17-custom-voxel-valid-preview.png)

   *A validated preview. Synthetic demo data.*

8. If you change anything after validating, the page tells you the
   configuration changed and the run control is disabled until you validate
   again.

   ![Stale-preview warning with the run control disabled](assets/functional-analysis/a18-custom-voxel-stale.png)

   *A stale preview re-gates the run. Synthetic demo data.*

9. If you choose **pTFCE**, the page reads the external tool paths from the
   application configuration only — it never accepts a typed command — and
   refuses to offer a run while a required key is empty.

   ![pTFCE refused because the external tool keys are empty](assets/functional-analysis/a19-custom-voxel-missing-tools.png)

   *Missing external tools. Synthetic demo data.*

10. Read the **local workload** warning. A local run is **synchronous**: the
    session is blocked until it finishes, it cannot be cancelled from the page,
    and it does not continue in the background. The local route is **not a
    whole-brain analysis route**. A run above the local limit cannot be handed
    to the HPC route: that route is **dry-run only** and **execution is
    disabled**. Reduce the mask to an explicit **exploratory** mask and say so,
    or do not run the model; a reduced mask is not a substitute for the
    project dilated-MNI mask policy.
11. If a run exists, read it in **📊 Results Summary → Custom voxel model runs
    (read-only)**. The panel states the estimator, the statistic, the retained
    asymptotic statistic, the calibration status, the voxel coverage and the
    run-lifecycle classification.

    ![Read-only custom run panel showing the NOT CALIBRATED status](assets/functional-analysis/a20-custom-run-calibration.png)

    *The run panel states the estimator, the statistic, the retained
    asymptotic statistic and the calibration status. Synthetic demo data.*

    ![Read-only custom run panel showing the voxel coverage and exclusions](assets/functional-analysis/a20b-custom-run-voxel-coverage.png)

    *Voxel coverage and the excluded-voxel counts. Synthetic demo data.*

    The lifecycle fields are read from the run itself and are never assumed:
    `lifecycle_classified` names the classified lifecycle and
    `completion_confirmed` is `true` only for a confirmed completed run. A
    `refused`, `partial` or `incomplete` run can never read back as a completed
    one, and a legacy record that says `status = "ok"` without the evidence to
    confirm it keeps its own "completion cannot be confirmed" warning. An
    unknown lifecycle means no usable `status.json` was found, so the run
    carries no completion claim to doubt.

**Decision branches:**

- **Nothing is discovered** → the family, pipeline, seed token or measure does
  not match any file. The seed token must be the full token.
- **The model does not compile** → the page lists the exact errors and offers no
  run. Fix the design; do not work around it.
- **The preview is stale** → validate again. The run control stays disabled.
- **A required pTFCE tool key is empty** → an administrator must set it under
  **Settings → External Tools**.
- **The run is too large for a local session** → the HPC route is dry-run only
  and execution is disabled; reduce the mask to an explicit exploratory mask
  and say so, or do not run it. A reduced-mask local run is not a whole-brain
  analysis and does not replace the project dilated-MNI mask policy.

**Expected final state:** an **exploratory specification** you have constructed,
validated and inspected — not a publishable result. Every output stays stamped
`NOT CALIBRATED`.

**What not to do:** do not use this path for a real cohort result; do not present
one of its outputs as a finding; do not describe the acknowledgement as an
approval; do not run it locally without reading the synchronous-run warning; do
not type an executable path into the page. See
[`functional-analysis.md#custom-voxel-model`](functional-analysis.md#custom-voxel-model).

---

## 8. Interpret and report a result

**Use this when:** you have a group result and have to write it up.

**Starting state:** a result exists; the gates, exclusions and model are
recorded.

**Role and safety:** analyst. Every claim must be traceable to a number.

**Steps:**

1. State the pipeline (`fc`, `fc_gsr`, `ec`), the atlas, the seed or network and
   the measure.
2. State the model (2×2 mixed or delta), the contrast and the covariates.
3. State the sample size per group and per session, and the exclusions applied.
4. State the correction method, the threshold and the number of permutations.
5. State the QC evidence: which gates were approved, and what the QC tables
   showed.
6. State where the files are, so another person can re-open them.
7. Confirm that no `NOT CALIBRATED` output is being reported as a result.
8. Report the sessions you actually analysed. A longitudinal claim needs session
   evidence, not just a group label.

**Decision branches:**

- **A display map is uncorrected** → say so, and do not present it as a result.
- **The `corrp` map is already FWE-controlled** → do not apply a second FWE step.
- **The result comes from the custom voxel engine** → it is exploratory. Do not
  report it as a finding.
- **The claim is causal** → this is an observational longitudinal intervention
  study. Report associations and pre→post differences. In particular, `ec` is
  not causal.

**Expected final state:** a report in which every number, method and file
location can be traced, with no identifying data in it.

**What not to do:** do not report an uncorrected map as a result; do not present
a display map as a corrected result; do not describe `ec` as directional or
causal; do not report a `NOT CALIBRATED` output as a finding; do not put a
participant name, a participant ID or a birth date into a report, a figure
caption, an issue or a commit message. See
[`functional-analysis.md#interpreting-and-reporting`](functional-analysis.md#interpreting-and-reporting).

---

## Related guides

- Detailed analysis reference:
  [`functional-analysis.md`](functional-analysis.md)
- Preprocessing tasks:
  [`functional-preprocessing-workflows.md`](functional-preprocessing-workflows.md)
- Analyst end-to-end guide:
  [`analyst-data-analysis.md`](analyst-data-analysis.md)
- Connectivity analysis: [`connectivity-analysis.md`](connectivity-analysis.md)
- App overview and navigation: [`neuconn-app.md`](neuconn-app.md)
- Submit-page options:
  [`../../../neuconn_app/pages_connectivity_submit/README.md`](../../../neuconn_app/pages_connectivity_submit/README.md)
