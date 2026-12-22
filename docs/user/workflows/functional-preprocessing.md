# Functional Preprocessing

Functional preprocessing turns committed BIDS sessions into denoised, gated
outputs: fMRIPrep, fMRIPrep QC, the FD gate, XCP-D and post-XCP-D QC.

This page is the canonical, illustrated reference for the whole preprocessing
stage: the normal path first, then one procedure for every problem this stage
can raise, then the technical reference.

## How to use this guide

If you are looking for "how do I do X", start with the task-based entry point
[`functional-preprocessing-workflows.md`](functional-preprocessing-workflows.md):
it assembles the procedures below into complete tasks, with starting state,
decision branches and expected final state. Come back here for the detail.

1. Follow [Normal preprocessing path](#normal-preprocessing-path) for a routine
   run.
2. When the app shows a message, a blocked control or a surprising state, find
   it in the [Quick issue index](#quick-issue-index) and follow that procedure.
3. Use the [Reference](#reference) sections for the gate chain, roles, mask
   policy and state files.

Every issue procedure uses the same five headings — **When you see this**,
**What it means**, **Steps**, **Expected result**, **If still blocked** — and
states the **role** that may act, the **gate** involved, and the **data, backup
and audit** consequences.

Parameter values, script flags and configuration keys are **not** duplicated
here. They live in the canonical technical references:
[`fmriprep-hpc-workflow.md`](fmriprep-hpc-workflow.md),
[`neuconn-app.md`](neuconn-app.md),
[`connectivity-analysis.md`](connectivity-analysis.md) and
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
  [`assets/functional-preprocessing/capture-manifest.json`](assets/functional-preprocessing/capture-manifest.json).
* States that would require clicking **Submit**, **Run**, **Approve**,
  **Cancel**, **Delete**, **Cleanup**, **Upload**, **Download** or the **FD
  approval** control are staged on disk and marked `staged` in the manifest.
  They do **not** show a real job, a real cluster or a real analysis.

## Quick issue index

| Code or symptom | Procedure |
|---|---|
| "HPC is not enabled in your configuration" | [HPC is not enabled](#hpc-is-not-enabled) |
| "BIDS directory not found" / "Please configure BIDS directory in Settings" | [BIDS directory not found](#bids-directory-not-found) |
| "No subjects available for processing" | [No subjects available for processing](#no-subjects-available-for-processing) |
| The selection contains subjects you did not intend | [Subject selection does not match your intent](#subject-selection-does-not-match-your-intent) |
| "All available subjects have already been processed by fMRIPrep" | [Subjects are already processed](#subjects-are-already-processed) |
| "Connection failed", "sinfo query failed", wrong or missing partition | [Connection or partition problems](#connection-or-partition-problems) |
| "❌ All uploads failed", or some subjects failed to upload | [Upload partially failed](#upload-partially-failed) |
| The page shows no job although one ran; state and disk disagree | [Stale workflow state and reconciliation](#stale-workflow-state-and-reconciliation) |
| Job exited with an error, or was killed by the time limit | [Job failed or timed out](#job-failed-or-timed-out) |
| "Last submitted script" is empty; the original script is gone | [The original submission script is missing](#the-original-submission-script-is-missing) |
| `.out` file is 0 bytes; log looks stale or empty | [Empty or stale logs](#empty-or-stale-logs) |
| `EDQUOT`, or files that exist but are 0 bytes | [Quota exceeded](#quota-exceeded) |
| Download finished but subjects are missing locally | [Download partially failed](#download-partially-failed) |
| The page offers cleanup before you have verified anything | [Cleanup policy is stricter than the button](#cleanup-policy-is-stricter-than-the-button) |
| A subject has a report but no MNI-space brain mask | [Missing MNI-space brain mask](#missing-mni-space-brain-mask) |
| The fMRIPrep QC page lists no report for a subject | [Missing fMRIPrep HTML report](#missing-fmriprep-html-report) |
| FD inspection finds no confounds files | [Missing confounds file](#missing-confounds-file) |
| Voxelwise work ran without the dilated MNI mask | [Missing brain mask for voxelwise work](#missing-brain-mask-for-voxelwise-work) |
| "Missing atlas resources", or the atlas you want is not in the catalog | [Missing atlas dataset](#missing-atlas-dataset) |
| "No FD summary yet" / "No confounds files were found" | [No FD summary yet](#no-fd-summary-yet) |
| "⏳ Queued — SLURM job N", or a run is already active | [An XCP-D job is already active](#an-xcp-d-job-is-already-active) |
| "Re-running will overwrite them"; QC approval disappeared after a re-run | [Re-running invalidates the QC approval](#re-running-invalidates-the-qc-approval) |

## Normal preprocessing path

### Readiness and raw QC

Preprocessing starts from committed BIDS data, not from uploaded or pending
data. Confirm the sessions you plan to preprocess are committed, that no
identity or protocol finding is open, and that the raw QC decisions are written
down.

Raw QC and exclusions are documented in
[`analyst-data-analysis.md`](analyst-data-analysis.md) and
[`bids-validation-and-qc.md`](bids-validation-and-qc.md). Applying an exclusion
is administrator-only; an analyst reviews, documents and escalates.

### Submit fMRIPrep

Open **fMRI Analysis → 🔧 Preprocessing → fMRIPrep Submit**. Confirm the tunnel
and connection, choose the session filter and selection method, review the
configuration, read the **SLURM Script Preview**, then upload and submit.

The batch-script alternative and every path/configuration key are documented in
[`fmriprep-hpc-workflow.md`](fmriprep-hpc-workflow.md). Nothing in that workflow
is hardcoded: host, port, user, remote paths, image and SLURM account all come
from the project configuration.

### Monitor, recover and resume

Follow the job in the **Monitor** tab, read the per-task state, and reconcile
from files when the page state and the disk disagree. Recover the original
submission script from the remote project directory rather than writing a
replacement. Retry only the failed tasks.

### Download and cleanup

Download, then **verify locally** — subject directory, root-level report,
confounds TSV with a `framewise_displacement` column, and the MNI-space brain
mask — before reading the QC reports and before any remote cleanup. Remote
cleanup is irreversible.

### FD review and the FD gate

Open **XCP-D Pipeline → FD Inspection**, generate or refresh the summary, read
the distribution and the per-session plots, set the FC FD threshold, the EC
exclusion threshold and the minimum remaining scan time, read the preview
table, and approve.

![XCP-D run panel locked behind the FD gate](assets/functional-preprocessing/p14-xcpd-gate-locked.png)

*Until the gate is approved the run panel renders no run controls. Synthetic demo data.*

**What an approval covers.** The approval records **all eight** values XCP-D and
the exclusion rule will run with — `xcpd.fc`, `xcpd.fc_gsr` and `xcpd.ec`
`fd_thresh` and `min_time`, plus `subject_exclusion.mean_fd_threshold` and
`subject_exclusion.min_scan_time`. The three form inputs edit the FC and
exclusion values; the FC+GSR and EC values are approved exactly as configured.
Approving writes those eight values to the active project's own configuration
file and records the approver, role, project and time in the pipeline state.
The gate covers only those eight fields: the other command-affecting XCP-D
settings — nuisance regressors, motion filter, bandpass, smoothing, atlases and
the rest — are not covered by this approval and stay separate rerun-sensitive
settings changed elsewhere.

**Who may approve.** An administrator, or an analyst assigned to the project.
An RA may read the summary but may never approve: the account is re-read from
the users file at the moment of approval and any other role is refused before
anything is written.

**Re-approval.** The run panel refuses to start whenever the stored approval no
longer covers the values the configuration would run with, and says which case
applies: the gate was never approved; the stored approval predates this
eight-value record, does not name an approver, or was not made by an approver
role; or the approved values no longer match the configured ones, in which case
the changed configuration keys are listed. Re-approve on the **FD Inspection**
tab. Editing the configuration by hand never re-approves anything.

**Malformed approval state.** The gate fails closed on damaged state as well. If
the stored FD gate entry is not an object, or its approved flag is a truthy
non-boolean rather than the JSON boolean `true`, the app reports the entry as
malformed instead of crashing, and the run is refused. Nothing is repaired
automatically: re-approve on the **FD Inspection** tab.

Changing approved thresholds requires re-running XCP-D. The page says so.

### XCP-D variants

Three variants are available: **FC (no GSR)**, **FC+GSR** and **Effective
Connectivity**. Their motion, bandpass and smoothing values are read from the
project configuration (`xcpd.<pipeline>`); read them on the panel or in the
config rather than from memory.

**XCP-D has already regressed confounds.** The denoised BOLD it writes is
already clean. Do **not** re-add motion, aCompCor or any other noise regressor
downstream: the only post-XCP-D processing that is allowed is bandpass filtering
(when the variant has not already done it), spatial smoothing, and the
connectivity computation itself.

**EC is not causal.** It is a connectivity variant with different denoising and
bandpass settings. It still censors high-motion volumes — at a looser FD
threshold — and XCP-D writes `censored` timeseries, not interpolated ones. It is
not a causal-inference method and must never be described as directional or
causal evidence.

The three variants are independent SLURM array jobs. They all read fMRIPrep
derivatives directly and do not need a dependency chain between them.

### Post-XCP-D QC and the QC gate

Open **Post-XCP-D QC**, read the per-variant report counts, the FC motion and
censoring summary, and the EC exclusion preview. Then read the per-session
reports in **XCP-D QC Reports** for the variant you will actually analyse.

Approving the gate unlocks the intended flow. It is **advisory in the app**: the
analysis submit pages do not refuse to dispatch when it is not approved, and the
scripts can be run from a shell. Treat it as a review obligation.

### Re-running a stage

Write down why you are re-running and what will change, check what the re-run
invalidates, check what still references the current outputs, and decide where
the old outputs go. Re-verify afterwards and re-approve every gate the run
invalidated.

Re-running XCP-D after the QC gate is approved **automatically invalidates the
QC approval**. A downstream result produced after a re-run is not comparable
with the previous one unless you say what changed.

## Issue procedures

### HPC is not enabled

**When you see this:** the fMRIPrep submit page shows "HPC is not enabled in
your configuration" together with instructions to enable HPC in Settings.

**What it means:** `hpc.enabled` is false in the project configuration. This is
a configuration state, not a failure and not a permission problem.

![fMRIPrep submit page with HPC disabled](assets/functional-preprocessing/p04-fmriprep-hpc-disabled.png)

*HPC is disabled: a Settings change, not something to work around. Synthetic demo data.*

**Steps:**

1. Do not edit the generated script or a batch script to work around it.
2. Ask an administrator to enable HPC and set the connection details in
   **Settings → HPC**.
3. Confirm the SSH tunnel you already have open is running; the app connects
   through an existing tunnel and does not create or manage one.
4. Re-open the page and use **Test HPC Connection**.

**Expected result:** the submit page renders its tabs and the connection test
reports the remote hostname.

**If still blocked:** the connection values themselves are wrong (host, port,
user, key). That is still a Settings change.

**Role:** administrator for the Settings change; analyst may confirm afterwards.

**Gate:** none — this is upstream of every preprocessing gate.

**Data, backup and audit:** nothing is written. The Settings change is recorded
in the project configuration.

### BIDS directory not found

**When you see this:** "BIDS directory not found: `<path>`" with "Please
configure BIDS directory in Settings".

**What it means:** `paths.bids_dir` points somewhere that does not exist, or the
selected project is not the one you think it is.

**Steps:**

1. Check the sidebar project label.
2. Check that `bids/dataset_description.json` and `bids/participants.tsv` exist.
3. If the path is wrong, ask an administrator to correct it in Settings. Do not
   hardcode a path anywhere.

**Expected result:** the subject selection tab lists the available subjects.

**If still blocked:** the project root itself is wrong; that is a registry
problem, not a page problem.

**Role:** administrator for the path change; analyst may verify.

**Gate:** none.

**Data, backup and audit:** nothing is written.

### No subjects available for processing

**When you see this:** "No subjects available for processing" in **1. Subject
Selection**.

**What it means:** the session filter and the processed-subject set together
leave nothing selectable — usually because every subject that satisfies the
filter already has fMRIPrep output.

**Steps:**

1. Read the **Available** and **Already Processed** metrics.
2. Change the session filter if you only meant one session.
3. If you really intend to re-run processed subjects, untick **Exclude already
   processed subjects** deliberately and record why.
4. Do not submit an empty batch.

**Expected result:** a selection with the subjects you intended.

**If still blocked:** the BIDS tree does not contain the subjects you expect.
Return to the readiness workflow.

**Role:** analyst or admin.

**Gate:** none.

**Data, backup and audit:** nothing is written; the selection lives in the
session only.

### Subject selection does not match your intent

**When you see this:** the summary line names subjects you did not mean to
include, or the batch count is larger than you expected.

**What it means:** **Select all** takes every selectable subject, and the batch
size multiplies the submission.

**Steps:**

1. Read the summary line, not the button label.
2. Use **Select specific subjects** for a deliberate small set.
3. Check the batch size before uploading.

**Expected result:** a selection and batch count that match what you reviewed.

**If still blocked:** widen or narrow the session filter.

**Role:** analyst or admin.

**Gate:** none.

**Data, backup and audit:** nothing is written until you submit.

### Subjects are already processed

**When you see this:** "All available subjects have already been processed by
fMRIPrep."

**What it means:** every subject that satisfies the filter already has a
root-level fMRIPrep report. There is nothing new to run.

**Steps:**

1. Confirm on the fMRI Dashboard, then **🔄 Rescan**.
2. If a subject is missing output, check whether it has a report but no MNI mask
   — that subject is incomplete, not processed.

**Expected result:** a clear picture of which subjects are complete.

**If still blocked:** reconcile the dashboard against the fMRIPrep directory.

**Role:** analyst or admin.

**Gate:** none.

**Data, backup and audit:** nothing is written.

### Connection or partition problems

**When you see this:** "Connection failed", "Connection test failed",
"sinfo query failed" or a partition list that does not contain the partition you
need.

**What it means:** the tunnel, the credentials, the remote host or the SLURM
configuration is wrong. It is not a page bug.

**Steps:**

1. Confirm the SSH tunnel is running and that **Settings → HPC** points at its
   local end (host and forwarded port).
2. Re-run **Test HPC Connection** and read the error.
3. For partitions, use **Fetch Partitions** and choose from what `sinfo`
   actually returned.
4. Never hardcode a host, port, user or partition in a script.

**Expected result:** a successful connection test and a partition that exists on
the cluster.

**If still blocked:** the values are wrong in the project configuration; ask an
administrator.

**Role:** administrator for configuration; analyst may test.

**Gate:** none.

**Data, backup and audit:** nothing is written by a failed connection.

### Upload partially failed

**When you see this:** the upload summary reports fewer subjects than you
selected, or "❌ All uploads failed".

**What it means:** rsync failed for some or all subjects — usually connection,
quota or a path problem.

**Steps:**

1. Read the per-subject result, not only the summary.
2. Fix the cause and upload again for the failed subjects.
3. If you must continue, use the page's own "continue with successful only"
   control and record which subjects were skipped.
4. Do not submit a job whose inputs are incomplete without saying so.

**Expected result:** every selected subject uploaded, or a recorded decision to
proceed with a subset.

**If still blocked:** check quota and the remote path.

**Role:** analyst or admin.

**Gate:** none.

**Data, backup and audit:** remote files are written; a partial upload leaves
the remote tree incomplete.

### Stale workflow state and reconciliation

**When you see this:** the page reports no active job although a job ran, or the
tracked subject list does not match what is on disk.

**What it means:** the persisted workflow state and the filesystem disagree.
State is a cache; the files are authoritative.

![Monitor tab reporting no active job state](assets/functional-preprocessing/p08-fmriprep-monitor-no-job.png)

*No active job state; reconciliation is the documented recovery. Synthetic demo data.*

**Steps:**

1. Open **🔄 Reconcile from Files** in the **Monitor** tab.
2. Reconcile from local files first, then from the remote directory.
3. Re-read the per-subject state after reconciling.

**Expected result:** a state that matches the local and remote fMRIPrep
directories.

**If still blocked:** the remote directory is unreachable; fix the connection
first.

**Role:** analyst or admin.

**Gate:** none.

**Data, backup and audit:** reconciliation rewrites the workflow state file; it
never deletes derivatives.

### Job failed or timed out

**When you see this:** a task reports `failed`, or the job disappeared because
it hit the time limit.

**What it means:** the array task exited with an error, or SLURM killed it.

**Steps:**

1. Read the task log before you act. An empty `.out` during a run is normal.
2. If it timed out, raise the time limit in **2. Configuration** and resubmit.
3. Use the page's own retry/restart control for the failed tasks only.
4. Do not hand-write a replacement script, and do not `scancel` by hand.

**Expected result:** the failed tasks are retried with a configuration you can
defend.

**If still blocked:** the failure is in the input data. Return to the fMRIPrep
QC review.

**Role:** analyst or admin.

**Gate:** none.

**Data, backup and audit:** a retry re-submits cluster work; remote outputs from
the failed attempt remain until cleanup.

### The original submission script is missing

**When you see this:** **📂 Last submitted script (read-only)** is empty, or the
state has no original script.

**What it means:** the script was not stored in the state file. The page
recovers it from the remote project directory.

**Steps:**

1. Let the page recover it; do not hand-write a replacement.
2. If recovery fails, the remote directory is unreachable — fix the connection.
3. Read the recovered script before you retry anything.

**Expected result:** the original submission script is readable again.

**If still blocked:** the remote script was removed by cleanup. Re-generate it
from the same configuration and record that it is a reconstruction.

**Role:** analyst or admin.

**Gate:** none.

**Data, backup and audit:** nothing is written locally by recovery.

### Empty or stale logs

**When you see this:** a `.out` file is 0 bytes, or the log you are reading is
older than the run you are looking at.

**What it means:** during a run the real log is written on the compute node and
copied back to NFS by the task's cleanup trap, so a 0-byte `.out` is **normal**
while the task is running.

**Steps:**

1. Check whether the task has actually exited before concluding anything.
2. After exit, look for the `.log` file next to `.out`/`.err`.
3. Use the page's log-fetch control for HPC logs rather than guessing a path.

**Expected result:** a log that belongs to the task you are investigating.

**If still blocked:** fetch the per-task logs again after the task has exited.

**Role:** analyst or admin.

**Gate:** none.

**Data, backup and audit:** nothing is written locally except the fetched log
copy.

### Quota exceeded

**When you see this:** `EDQUOT`, or files that exist but are 0 bytes.

**What it means:** the home-directory quota is exhausted. Under quota
exhaustion file creation can succeed while writes produce 0-byte files, so
existence alone proves nothing.

**Steps:**

1. Check sizes, not just existence.
2. Download and verify what you still need, then clean up the pipeline you have
   finished with.
3. Check usage with `lfs quota` or `quota -s` on the login node.
4. Do not run three variants concurrently when quota does not allow it.

**Expected result:** free space, and outputs whose sizes you have actually
checked.

**If still blocked:** ask an administrator about the quota; do not delete
another pipeline's outputs to make room.

**Role:** analyst or admin.

**Gate:** none.

**Data, backup and audit:** cleanup removes remote output, work, script and log
files for that pipeline; it cannot be undone.

### Download partially failed

**When you see this:** the download reports fewer subjects than the job
completed, or a subject directory exists but is incomplete.

**What it means:** rsync failed for some subjects.

**Steps:**

1. Re-run the download for the missing subjects.
2. Verify locally again: subject directory, root-level report, confounds TSV
   with a `framewise_displacement` column, and the MNI-space brain mask.
3. Do **not** clean up until verification passes.

**Expected result:** complete, verified local derivatives.

**If still blocked:** the remote output is incomplete; reconcile the job state.

**Role:** analyst or admin.

**Gate:** none.

**Data, backup and audit:** local files are written; a partial download leaves
the local tree incomplete.

### Cleanup policy is stricter than the button

**When you see this:** the page offers **🗑️ Clean up HPC files** (or the
equivalent) although you have not downloaded and verified that pipeline's
outputs.

**What it means:** the UI does not enforce the project policy. Cleanup removes
the output directory, work directory, SLURM script and logs, and it cannot be
undone.

**Steps:**

1. Download first.
2. Verify locally.
3. Only then clean up, and only for the pipeline you have finished with.

**Expected result:** remote space freed only after the local copy is verified.

**If still blocked:** quota pressure is not a reason to skip verification.

**Role:** analyst or admin.

**Gate:** none.

**Data, backup and audit:** irreversible remote deletion.

### Missing MNI-space brain mask

**When you see this:** a subject has an fMRIPrep report but no
`*_space-MNI152NLin6Asym_*_desc-brain_mask.nii.gz` under its top-level `anat/`.

**What it means:** the subject is not complete enough for XCP-D in NIfTI mode.
The XCP-D page excludes such subjects and tells you it did.

**Steps:**

1. Confirm on the fMRIPrep QC report what failed.
2. Either fix the fMRIPrep run for that subject or exclude it deliberately and
   document the decision.
3. Do not submit XCP-D and hope the subject is skipped silently.

**Expected result:** a subject list that contains only subjects XCP-D can
process.

**If still blocked:** escalate; this is an fMRIPrep failure, not an XCP-D one.

**Role:** analyst or admin.

**Gate:** fMRIPrep QC review.

**Data, backup and audit:** nothing is written by the check itself.

### Missing fMRIPrep HTML report

**When you see this:** the fMRIPrep QC page lists no report for a subject.

**What it means:** the root-level `sub-<ID>.html` report is absent, so the
subject is not complete even if its directory exists.

**Steps:**

1. Read the dashboard status for that subject.
2. Check the per-subject logs for the failure.
3. Re-run fMRIPrep for that subject, or exclude it deliberately.

**Expected result:** a report you can read before the subject moves on.

**If still blocked:** the run failed; follow [Job failed or timed
out](#job-failed-or-timed-out).

**Role:** analyst or admin.

**Gate:** fMRIPrep QC review.

**Data, backup and audit:** nothing is written by the check.

### Missing confounds file

**When you see this:** FD inspection reports that no confounds files were found
under the configured fMRIPrep directory.

**What it means:** the confounds TSVs are missing, or the fMRIPrep directory
that the app reads is not the one that holds them.

**Steps:**

1. Confirm `paths.fmriprep_dir` points at the directory that contains
   `sub-*/ses-*/func/*_desc-confounds_timeseries.tsv`.
2. Confirm each file has a `framewise_displacement` column.
3. If the files exist elsewhere, that is a Settings change — ask an
   administrator.

**Expected result:** FD inspection can build a summary.

**If still blocked:** the fMRIPrep run did not produce confounds for those
sessions.

**Role:** analyst or admin.

**Gate:** FD inspection.

**Data, backup and audit:** nothing is written by the check.

### Missing brain mask for voxelwise work

**When you see this:** a voxelwise map or group result was produced without the
dilated MNI mask, or the recorded mask is not the project mask.

**What it means:** the mask is **project policy, not a hard block**. The seed
script looks for the mask under `<project-root>/atlases/` and then under
`$FSLDIR/data/standard/`, and if it finds neither it logs a warning and computes
over **all** voxels, recording what it used. The group voxel script prefers the
project mask, then a cached group mask, then a mask derived from the maps.

**Steps:**

1. Read the `*_meta.json` of the map and the group run metadata to see which
   mask was actually used.
2. If it is not the project mask, re-run with the mask supplied explicitly.
3. Do not claim in a write-up that a control enforced the mask.

**What the app shows you:** the 🎯 Seed Connectivity Viewer classifies the
recorded provenance and never presents a fallback-masked map as a
policy-compliant whole-brain result. `brain_mask_source: "fsl_fallback"` renders
a `NONCOMPLIANT` error, a mask path that cannot be proven to be the project mask
renders a `NONCOMPLIANT` warning, and a sidecar with no mask provenance renders
"Brain mask provenance not recorded" — never a success banner. That is read-back
labelling; it does not stop a script from computing the map.

**Expected result:** a result whose recorded mask is the dilated MNI mask.

**If still blocked:** the mask file is missing from the project; ask an
administrator.

**Role:** analyst or admin.

**Gate:** none — this is policy, not a block.

**Data, backup and audit:** a re-run overwrites the previous outputs unless you
keep them deliberately.

### Missing atlas dataset

**When you see this:** "Missing atlas resources", or the atlas you want is not
in the catalog.

**What it means:** the atlas selection is discovered from what the selected
pipeline actually produced, and a custom project atlas needs its BIDS derivative
dataset staged. The catalog is configuration-driven.

**Steps:**

1. Open the **Atlas reference** expander and read what is available.
2. Confirm the pipeline you selected actually produced that atlas.
3. For a custom project atlas, ask an administrator to stage the dataset.

**Expected result:** an atlas list that reflects the selected pipeline.

**If still blocked:** the atlas is not configured for this project.

**Role:** administrator for a new dataset; analyst may read the catalog.

**Gate:** none.

**Data, backup and audit:** nothing is written by reading the catalog.

### No FD summary yet

**When you see this:** "No FD summary yet. Generate it first."

**What it means:** no FD summary has been generated for the configured fMRIPrep
directory. The gate cannot be approved without it.

![FD inspection tab before any summary exists](assets/functional-preprocessing/p11-fd-no-summary.png)

*No FD summary yet. Synthetic demo data.*

**Steps:**

1. Use **Generate / Refresh FD Summary**.
2. Read the metrics, the distribution and the per-session plots.
3. Set defensible thresholds and approve.

**Expected result:** a summary you can read, and an approved gate with recorded
thresholds.

**If still blocked:** the confounds files are missing — follow [Missing
confounds file](#missing-confounds-file).

**Role:** analyst.

**Gate:** FD gate.

**Data, backup and audit:** the summary and its plots are written under the
configured FD inspection directory; approving writes the eight gate values to
the active project configuration (timestamped backup, conflict-safe write),
records the approval in the pipeline state and audits the intent, the success
and any failure.

### An XCP-D job is already active

**When you see this:** a run panel shows "⏳ Queued — SLURM job N" or a run is
already running.

**What it means:** a job for that variant already exists. Starting another one
would contend for the same output directory.

**Steps:**

1. Read the job ID and the state before doing anything.
2. If you must stop it, use the panel's own cancel control and check what
   depends on it first.
3. Do not hand-write a `scancel`.

**Expected result:** one job per variant, with a state you understand.

**If still blocked:** the state is stale — reconcile it.

**Role:** analyst or admin.

**Gate:** FD gate.

**Data, backup and audit:** cancelling is a real cluster action; downstream
dependents may be affected.

### Re-running invalidates the QC approval

**When you see this:** the QC gate is no longer approved after a re-run, or the
panel warns that re-running will overwrite existing outputs.

**What it means:** re-running a completed pipeline after the QC gate is
approved automatically invalidates the QC approval. You must re-review QC.

**Steps:**

1. Record why you are re-running and what changed.
2. Re-read the post-XCP-D QC tables and the per-session reports.
3. Re-approve the gate.
4. Mark every downstream result as not comparable with the previous run.

**Expected result:** a re-reviewed, re-approved gate and a recorded change.

**If still blocked:** the re-run has not completed; do not approve on the
strength of the previous run.

**Role:** analyst.

**Gate:** QC gate.

**Data, backup and audit:** re-running overwrites the pipeline's local outputs;
the QC approval is cleared.

## Reference

### Policy versus enforcement

| Control | What the software actually does |
|---|---|
| **FD gate** | **Hard block.** Until a current approval covers all eight configured values, the XCP-D run panel does not render its run controls at all; it shows the reason (never approved, a stored approval that predates the eight-value record or names no approver, or the configuration keys whose values changed) and the run start itself is refused before any artifact, work directory, process or cluster connection exists. A malformed stored entry is reported as malformed and also fails closed. Only an administrator or an analyst assigned to the project may approve. |
| **fMRIPrep QC review** | **Not enforced.** The reports are available to read; nothing stops you submitting XCP-D without having looked at them. |
| **Post-XCP-D QC gate** | **Advisory.** Approving unlocks the intended flow, but the analysis submit pages do not refuse to dispatch when it is not approved, and the scripts can be run from a shell. |
| **Brain mask** | **Policy, not a block.** Some scripts fall back to another mask, or to no mask, and record what they used. |
| **Custom voxelwise group model** | **Gated in code** — every MixedLM run requires an explicit research acknowledgement and every output is stamped `NOT CALIBRATED`. See [`functional-analysis.md`](functional-analysis.md). |

Never describe an advisory gate as if it were enforced, and never work around a
locked control by running a script that bypasses the app's approval state
without telling your supervisor.

### Gate chain

```
fMRIPrep → fMRIPrep QC → FD inspection → [FD gate] → XCP-D fc / fc_gsr / ec → post-XCP-D QC → [QC gate] → subject level → group level
```

Do not skip a stage. Reading the fMRIPrep QC reports before the FD inspection is
part of the chain: an fMRIPrep failure that is not caught there becomes an XCP-D
failure later.

### Roles

| Role | Preprocessing |
|---|---|
| `admin` | everything, plus Settings and administrator-only overrides |
| `analyst` | submit, monitor, cancel and clean up **analysis** jobs through the controls each page renders; may approve the FD gate for an assigned project; no Settings, no administrator-only overrides |
| `ra` | Data Ingest and Data QC only — no analysis categories, and may read but never approve the FD gate |

An analyst is an RA-level ingest and QC account **plus** the analysis
categories. It is not an administrator.

### Brain mask policy

Every whole-brain voxelwise analysis **must** apply the dilated MNI mask
`atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz` before computing maps and before
group statistics. This is project policy and it is **not** uniformly enforced by
the code — see [Missing brain mask for voxelwise
work](#missing-brain-mask-for-voxelwise-work).

### State files

| Path | Contents |
|---|---|
| `<bids parent>/.neuconn/hpc_workflow_state.json` | fMRIPrep workflow state |
| `<bids parent>/.neuconn/xcpd_pipeline_state.json` | pipeline step statuses, gate approvals, run metadata |
| `<bids parent>/.neuconn/connectivity_workflow_state.json` | connectivity submission state |
| `derivatives/preprocessing/fmriprep/` | fMRIPrep outputs |
| `derivatives/preprocessing/xcpd/{fc,fc_gsr,ec}/` | XCP-D outputs |
| `derivatives/qc/fd_inspection/` | FD summary and plots |
| `derivatives/pipeline_runs/` | SLURM scripts, run manifests, log references |

Every path is derived from the project configuration. Do not hardcode one.

### Administrator resource configuration

An administrator configures which scheduler partitions this project may use in
**Settings → HPC Settings → Resource Discovery and Planning**. That section is
administrator-only.

- Pressing **Discover Partitions** runs one read-only query and shows the
  result in a read-only table. Nothing is queried when the page loads.
- The table reports partition metadata only. It is **not** proof that a
  resource is free, that the account or the QOS is valid, or that a job would
  be accepted at all; the scheduler decides placement.
- The requested wall time is **not** compared with the partition time limit
  shown in that table. A request longer than the limit is refused by the
  scheduler when the job is submitted, not by the app.
- The GPU and CPU partition selectors are ordered, and several partitions of the
  same kind are emitted as one comma-separated partition list. That order is
  the configured order: it is **not** a scheduler placement priority, and SLURM
  may place the job on any partition in the list.
- The device mode is `gpu`, `cpu` or `auto`, and CPU fallback is a separate
  checkbox. `auto` prefers a GPU partition and only produces a CPU plan when
  CPU fallback is enabled **and** a successful query shows that no configured
  GPU partition is usable. A failed or missing query never triggers a fallback,
  and there is no automatic rerun if a GPU job fails.
- A partition is treated as GPU-capable only when the scheduler's own generic
  resource field reports a GPU; a partition name is never used to guess.

The section changes the configuration held in the session; **Save
Configuration** writes it to the active project's own configuration file.
Partition names are project configuration and are never hardcoded in
application code.

**What that section does not do.** It edits configuration and shows a read-only
query result. It does not plan a workload, does not generate a script and does
not submit anything, so no job — FastSurfer or otherwise — is created from it.

**Where CPU fallback actually lives.** The `auto` → CPU fallback rule is
implemented in the resource-planning library
[`neuconn_app/utils/hpc_resources.py`](../../../neuconn_app/utils/hpc_resources.py).
The only thing in this repository that uses it to produce scripts is the
untracked legacy helper `script/hpc/run_batch.py`, which still hardcodes study
values and must not be committed or run unchanged. There is no FastSurfer page
in the app: nothing here plans, submits, monitors, downloads or retries a
FastSurfer segmentation or surface job. Do not describe the app as having a
FastSurfer workflow.

**There is no orchestrator.** The app has no unified dependency graph, no
persistent health state and no automatic per-stage retry. The retry and restart
controls and the persisted state files of the fMRIPrep and XCP-D workflows are
separate, manual, per-workflow features.

**FastSurfer versions.** A CPU FastSurfer plan needs a `--device cpu` flag that
is verified against the pinned image. An unknown or unverified version is
refused for **both** the segmentation and the surface workload, before anything
is written. The project stays on its currently pinned image and no newer
version is supported. Moving to a newer FastSurfer release is a separate,
controlled change: it needs support tests, new output roots, and a triage of the
existing surface and `VentricleChoroidVol` outputs before any cross-version
comparison.

**`fastsurfer.longitudinal` is declarative only.** Nothing reads that key, and
no longitudinal FastSurfer run is produced anywhere; the existing helpers are
cross-sectional.

## Related guides

- Preprocessing tasks:
  [`functional-preprocessing-workflows.md`](functional-preprocessing-workflows.md)
- Analysis reference: [`functional-analysis.md`](functional-analysis.md)
- Analysis tasks:
  [`functional-analysis-workflows.md`](functional-analysis-workflows.md)
- Analyst end-to-end guide:
  [`analyst-data-analysis.md`](analyst-data-analysis.md)
- fMRIPrep on HPC: [`fmriprep-hpc-workflow.md`](fmriprep-hpc-workflow.md)
- App overview: [`neuconn-app.md`](neuconn-app.md)
- Connectivity analysis: [`connectivity-analysis.md`](connectivity-analysis.md)
