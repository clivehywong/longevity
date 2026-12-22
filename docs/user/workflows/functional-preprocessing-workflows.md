# Functional Preprocessing Task Workflows

This page is the **task-based entry point** for functional preprocessing. Start
here, find the job you have to do, and follow that workflow end to end.

The **detailed, authoritative reference** is
[`functional-preprocessing.md`](functional-preprocessing.md): the normal
preprocessing path, one procedure for every problem this stage can raise, and
the technical reference. This page does not repeat that material — it assembles
it into complete tasks and links to the exact section you need.

Parameter tables, script flags and configuration keys are **not** duplicated
here. They live in the canonical technical references:
[`fmriprep-hpc-workflow.md`](fmriprep-hpc-workflow.md),
[`neuconn-app.md`](neuconn-app.md) and
[`analyst-data-analysis.md`](analyst-data-analysis.md).

## What do you need to do?

| Your goal | Stage | Primary role | Workflow |
|---|---|---|---|
| Decide whether the raw data is ready for fMRIPrep | before fMRIPrep | analyst or RA | [1. Confirm readiness and review raw QC](#1-confirm-readiness-and-review-raw-qc) |
| Start fMRIPrep for new or incomplete subjects | fMRIPrep | analyst or admin | [2. Submit fMRIPrep for new or incomplete subjects](#2-submit-fmriprep-for-new-or-incomplete-subjects) |
| Follow a submitted job, recover a failure, resume a partial run | fMRIPrep | analyst or admin | [3. Monitor, recover and resume an fMRIPrep job](#3-monitor-recover-and-resume-an-fmriprep-job) |
| Bring results back, verify them and free remote space | fMRIPrep | analyst or admin | [4. Download, verify and clean up fMRIPrep output](#4-download-verify-and-clean-up-fmriprep-output) |
| Review head motion and approve the FD thresholds | FD gate | analyst or admin | [5. Review FD and approve the FD gate](#5-review-fd-and-approve-the-fd-gate) |
| Choose and run the right XCP-D variant | XCP-D | analyst | [6. Choose and run an XCP-D variant](#6-choose-and-run-an-xcp-d-variant) |
| Review XCP-D QC and approve the QC gate | post-XCP-D QC | analyst | [7. Review post-XCP-D QC and approve the QC gate](#7-review-post-xcp-d-qc-and-approve-the-qc-gate) |
| Re-run a stage without destroying evidence or state | any | analyst, admin for deletion | [8. Re-run a stage safely](#8-re-run-a-stage-safely) |

## Before you start

- **Project.** Every workflow below assumes the **Longevity** project. The
  application code is shared with Loneliness, but Loneliness exposes **no**
  analysis categories at all, so none of these pages exist there. Do not read a
  missing page as a permission problem.
- **Roles.** **RA** means a project-authorized research assistant; **analyst**
  means an RA-level ingest and QC account that additionally sees the analysis
  categories; **admin** means an administrator. An analyst may submit, monitor,
  cancel and clean up **analysis** jobs through the controls each page renders.
  An analyst may **not** change Settings, manage accounts, apply Data QC
  exclusions, or use any administrator-only override.
- **The gate chain.** Preprocessing is gated, in this order:

  ```
  fMRIPrep → fMRIPrep QC → FD inspection → [FD gate] → XCP-D → post-XCP-D QC → [QC gate]
  ```

  The **FD gate is the one gate the app enforces in code**: until the thresholds
  are approved **and the stored approval still covers every value the active
  project configuration would run with**, the XCP-D run panel does not render
  its run controls at all. It shows the exact reason instead: the gate was never
  approved, the stored approval predates the reviewed approval record, or it
  names the configuration keys whose values changed since the approval. In every
  one of those cases the action is the same — **re-approve the gate on the FD
  Inspection tab**; nothing else unlocks the run panel. The
  fMRIPrep QC review and the post-XCP-D QC gate are **review obligations, not
  hard blocks** — nothing in the code stops you from skipping them, and nothing
  stops the analysis scripts from running from a shell. Never describe an
  advisory gate as if it were enforced. See
  [`functional-preprocessing.md#policy-versus-enforcement`](functional-preprocessing.md#policy-versus-enforcement).
- **XCP-D has already regressed confounds.** The denoised BOLD that XCP-D
  writes is already clean. The only post-XCP-D processing that is allowed is
  bandpass filtering (when the variant has not already done it), spatial
  smoothing, and the connectivity computation itself. Never re-add motion,
  aCompCor or any other noise regressor downstream — that double-denoises the
  data and invalidates the result.
- **EC is not causal.** The `ec` variant is a connectivity variant with
  different denoising and bandpass settings. It still censors high-motion
  volumes (at a looser threshold) and writes `censored` output. It is **not** a
  causal-inference method and must never be described as directional or causal
  evidence.
- **The dilated MNI mask is policy, not a hard block.** Whole-brain voxelwise
  work must apply `atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz`. Some scripts
  fall back to another mask, or to no mask at all, and record what they used.
  Verify the recorded mask; do not claim a control enforced it. The app's
  read-back is stricter than the scripts: the 🎯 Seed Connectivity Viewer never
  shows a fallback-masked map as a policy-compliant whole-brain result, so a
  `NONCOMPLIANT` banner means the map does not meet the project mask policy.
- **Examples.** All examples use the synthetic cast `sub-901`, `sub-902` and
  `sub-957` with sessions `ses-01` and `ses-02`. No real subject appears
  anywhere on this page.
- **Privacy.** Never write the scanner's participant name, participant ID or birth date
  into a note, a ticket, a figure caption or a commit message. Refer to subjects
  by BIDS label only.

![fMRI preprocessing dashboard header with the status legend and the per-step completion metrics](assets/functional-preprocessing/p01-dashboard-status.png)

*Dashboard legend and completion metrics. Synthetic demo data.*

![Per-subject traffic-light table with fMRIPrep and XCP-D columns](assets/functional-preprocessing/p02-dashboard-table.png)

*Per-subject status table. Synthetic demo data.*

## Where the screenshots come from

Every screenshot on this page is a **staged, synthetic demonstration** produced
by the opt-in harness
[`tests/e2e/functional_doc_capture.py`](../../../tests/e2e/functional_doc_capture.py).
Subjects are synthetic (`sub-901`, `sub-902`, `sub-957`) and no real project,
cluster, cohort or job is involved.

The harness **stages only**. It never writes into `docs/`; promoting a staged
capture into
[`assets/functional-preprocessing/`](assets/functional-preprocessing/) is a
separate manual step, and every promoted file is hash-recorded in
[`assets/functional-preprocessing/capture-manifest.json`](assets/functional-preprocessing/capture-manifest.json).

States that would require clicking **Submit**, **Run**, **Approve**, **Cancel**,
**Delete**, **Cleanup**, **Upload**, **Download** or the **FD approval** control
are **staged on disk** and are marked as staged in the manifest. No screenshot
on this page shows a real job, a real cluster or a real analysis.

---

## 1. Confirm readiness and review raw QC

**Use this when:** you are about to start or extend preprocessing and need to
know whether the raw data is ready.

**Starting state:** sessions have been ingested; some may be committed, some
pending review. No fMRIPrep run has been started for the subjects you care
about, or a previous run exists for only part of the cohort.

**Role and safety:** analyst or RA for the review itself. Applying an exclusion
is **administrator-only** — an analyst reviews, documents and escalates. Nothing
in this workflow writes to BIDS.

**Steps:**

1. Read `bids/dataset_description.json` and `bids/participants.tsv`. Confirm the
   `group` column and which sessions exist. A subject without a group cannot
   enter a group contrast later.
2. Open **Data Ingest → Dashboard** and confirm every session you plan to
   preprocess is **committed**, not merely uploaded or pending review. Follow
   [`dicom-ingest-workflows.md`](dicom-ingest-workflows.md) for anything that is
   not.
3. Work through **Data QC** per modality — 🧠 Anatomical, 🎯 Functional,
   🗺️ Field Maps — and record what you saw.
4. Document each exclusion decision: which modality, which run, what you saw,
   and why the scan should not enter the analysis. A later reader must be able
   to reproduce the decision.
5. Escalate the decision to an administrator. **🗑️ Move Selected to Excluded**
   and **↩️ Restore** are administrator-only; do not move files into
   `bids_excluded` from a shell or edit `participants.tsv` by hand.
6. Open **fMRI Analysis → 🔧 Preprocessing → 📊 fMRI Dashboard** and click
   **🔄 Rescan**. Read the per-subject table.

   ![The dashboard's scanned-directory list, showing which output roots exist](assets/functional-preprocessing/p03-dashboard-scanned-dirs.png)

   *Scanned output roots. Synthetic demo data.*

7. Read the fMRIPrep column: ⚪ not started, 🔄 in progress or incomplete,
   ✅ completed, ❌ failed. Note which subjects are genuinely new.

**Decision branches:**

- **A session is not committed** → stop. Fix ingest first; preprocessing on an
  uncommitted session is not reproducible.
- **An identity or protocol finding is open** → resolve it, or accept it with a
  documented reason, before the data enters preprocessing.
- **A scan should be excluded** → document it and escalate; preprocessing of the
  excluded scan is not the fix.
- **The dashboard looks stale** → use **🔄 Rescan**. Dashboards cache by design
  and do not re-scan on every rerun.

**Expected final state:** a written readiness note naming the subjects and
sessions that will enter preprocessing, the exclusions you documented, and the
exclusions an administrator still has to apply. Nothing on disk has changed.

**What not to do:** do not start fMRIPrep on data with an open identity finding;
do not apply an exclusion yourself; do not edit `participants.tsv` by hand; do
not treat "present in BIDS" as "usable"; do not copy a participant name, a
participant ID or a birth date into the note. See
[`functional-preprocessing.md#readiness-and-raw-qc`](functional-preprocessing.md#readiness-and-raw-qc).

---

## 2. Submit fMRIPrep for new or incomplete subjects

**Use this when:** subjects are committed and ready, and you need fMRIPrep
output for them.

**Starting state:** the BIDS tree contains the subjects; the fMRIPrep output
directory may be absent, partial, or complete for a different set of subjects.

**Role and safety:** analyst or admin. Submission is a real cluster action. The
subject list, batch size, output spaces and remote paths must be reviewed before
the job is submitted. Every host, port, remote path and image comes from the
project configuration — never hardcode one, and never edit a generated script by
hand to reach something a disabled control protects.

**Steps:**

1. Open **fMRI Analysis → 🔧 Preprocessing → fMRIPrep Submit**. If the page
   shows **HPC is not enabled in your configuration**, stop: that is a
   **Settings** change and needs an administrator.

   ![fMRIPrep submit page with HPC disabled, showing the administrator guidance](assets/functional-preprocessing/p04-fmriprep-hpc-disabled.png)

   *HPC is disabled: a Settings change, not something to work around. Synthetic demo data.*

2. Confirm the SSH tunnel you already have open is running. The app connects
   **through an existing tunnel**; it does not create or manage one. Use the
   **Test HPC Connection** expander to confirm.
3. In **1. Subject Selection**, choose the session filter and read the
   **Available** and **Already Processed** metrics.
4. Choose a selection method. **Select incomplete** picks subjects present in
   BIDS that have no fMRIPrep output yet — that is the right choice after a
   partial run. **Select specific subjects** is the right choice for a small,
   deliberate set.
5. Read the summary line. If it says **No subjects available for processing**,
   the filter and the processed set disagree — do not submit an empty batch.

   ![Subject selection with every longitudinal subject already processed](assets/functional-preprocessing/p05-fmriprep-no-subjects.png)

   *Nothing left to submit under the current filter. Synthetic demo data.*

6. In **2. Configuration**, review CPUs, memory, time limit, concurrency,
   partition, output spaces and flags. Open **Connection Settings** and confirm
   the host, user, remote base and image are the configured ones.

   ![HPC configuration panel with connection settings and SLURM resources](assets/functional-preprocessing/p06-fmriprep-configuration.png)

   *Configuration panel. Synthetic demo data.*

7. Read the **SLURM Script Preview** in full before submitting. It is the exact
   script that will be submitted.

   ![Generated SLURM array script header with the job, array and resource directives](assets/functional-preprocessing/p07-fmriprep-script-header.png)

   *The head of the generated submission script. Synthetic demo data.*

   ![Generated SLURM script checks for a complete fMRIPrep run](assets/functional-preprocessing/p07b-fmriprep-script-checks.png)

   *The completion checks the script applies to its own outputs. Synthetic demo data.*

8. In **3. Upload & Submit**, run the upload, read the per-subject result, then
   submit. Keep the job ID.

**Decision branches:**

- **HPC is disabled or the connection fails** → administrator / tunnel problem,
  not a page problem. See
  [`functional-preprocessing.md#hpc-is-not-enabled`](functional-preprocessing.md#hpc-is-not-enabled)
  and
  [`functional-preprocessing.md#connection-or-partition-problems`](functional-preprocessing.md#connection-or-partition-problems).
- **The selection is empty** → widen the session filter, or untick **Exclude
  already processed subjects** if you really intend to re-run.
- **Some uploads failed** → do not submit a partial batch silently. Fix the
  failed subjects and upload again, or use the page's own "continue with
  successful only" control and record which subjects were skipped.
- **Output spaces are wrong** → the space list is a Settings/configuration
  concern. Do not patch the generated script.

**Expected final state:** a submitted SLURM job with a recorded job ID, a
subject list that matches what you reviewed, and a remote fMRIPrep directory
that contains the uploaded inputs.

**What not to do:** do not submit before reading the script preview; do not
hardcode a host, port, user or path; do not submit an empty batch; do not edit
the generated SLURM script by hand; do not treat a disabled control as a
permission problem. See
[`functional-preprocessing.md#submit-fmriprep`](functional-preprocessing.md#submit-fmriprep).

---

## 3. Monitor, recover and resume an fMRIPrep job

**Use this when:** a job is queued or running, has failed, or has timed out, or
the page state no longer matches what is on disk.

**Starting state:** a job ID exists (or a previous state file does), and you
need to know what actually happened.

**Role and safety:** analyst or admin. **Cancel** is a real cluster action and
is not restricted by job state — cancel only a job you submitted and only when
you understand what depends on it. Never run a hand-written `scancel`.

**Steps:**

1. Open **4. Monitor** and read the job ID, the subject count and the per-task
   state.
2. If the page says there is no active job but you know one ran, open
   **🔄 Reconcile from Files**. Reconciliation rebuilds state from the local and
   remote fMRIPrep directories; it does not invent a job.

   ![Monitor tab with no active job and the reconcile controls](assets/functional-preprocessing/p08-fmriprep-monitor-no-job.png)

   *No active job; reconciliation is the documented recovery. Synthetic demo data.*

3. Use **🔄 Refresh Status** to re-read the queue. Do not conclude a run failed
   from a stale view.
4. When a task has failed, read its log before you act. A `.out` file that is
   0 bytes during a run is **normal**: the real log is written on the compute
   node and copied back by the task's cleanup trap. An empty `.out` is not
   evidence of failure; a missing `.log` after the task has exited is.
5. If the original submission script is missing from the state, the page
   recovers it from the remote project directory. Do not hand-write a
   replacement script.
6. Use the page's own retry / restart controls for the failed tasks. Restarting
   re-submits only the tasks you select.

**Decision branches:**

- **The job is queued and you want to stop it** → use the page's cancel control,
  and check what depends on it first.
- **The job timed out** → raise the time limit in **2. Configuration** and
  resubmit; do not silently re-run with the same limit.
- **State and disk disagree** → reconcile, then read the files. The files win.
- **Logs are empty or stale** → check the task has actually exited before
  concluding anything. See
  [`functional-preprocessing.md#empty-or-stale-logs`](functional-preprocessing.md#empty-or-stale-logs).
- **Quota errors (`EDQUOT`)** → free remote space first. Under quota exhaustion
  file creation can succeed while writes produce 0-byte files, so check sizes,
  not just existence.

**Expected final state:** an accurate picture of which subjects completed, which
failed and why, and either a reconciled state, a retry that is running, or a
recorded decision not to retry.

**What not to do:** do not kill a running job that is not yours; do not
hand-write a replacement SLURM script; do not treat a 0-byte `.out` during a run
as a failure; do not delete remote outputs to make a stale view look consistent;
do not bypass a disabled control with a shell command.

---

## 4. Download, verify and clean up fMRIPrep output

**Use this when:** a job has completed and the results have to come back to the
project before the next stage.

**Starting state:** fMRIPrep output exists on the cluster; the local fMRIPrep
directory may be empty or partial.

**Role and safety:** analyst or admin. **Remote cleanup is irreversible.** The
project's cleanup policy is **stricter than the button**: download and verify
first, and never clean up a pipeline whose outputs you have not confirmed
locally.

**Steps:**

1. Open **5. Download & Cleanup** and read the guard at the top. If the page says
   there is no workflow state, or that processing is not complete, do not force
   it.

   ![Download and cleanup tab with the no-state guard](assets/functional-preprocessing/p09-fmriprep-download-guards.png)

   *The download guard. Synthetic demo data.*

2. Download the results for the successful subjects. The download excludes
   `*_space-fsnative_*` files to save space; that is expected.
3. Verify locally before you do anything else: the subject directory exists, the
   root-level `sub-<ID>.html` report exists, the confounds TSV exists and has a
   `framewise_displacement` column, and the MNI-space brain mask exists under
   `anat/`.
4. Open **fMRIPrep QC Reports** and read the per-subject reports.

   ![fMRIPrep QC reports viewer with the per-subject report selector](assets/functional-preprocessing/p10-fmriprep-qc-reports.png)

   *Per-subject fMRIPrep reports. Synthetic demo data.*

5. Only after verification, use the page's cleanup control for that pipeline.
   Cleanup removes the output directory, work directory, SLURM script and logs.

**Decision branches:**

- **The download is partial** → do not clean up. Re-run the download for the
  missing subjects, then verify again.
- **A subject has a report but no MNI mask** → that subject is not complete
  enough for XCP-D; the XCP-D page will exclude it. Fix or exclude it
  deliberately.
- **The page offers a "force enable download" control** → that is a deliberate
  escape hatch for a state mismatch, not a normal path. Reconcile first.
- **Cleanup policy versus the button** → the UI will happily let you clean up a
  pipeline whose outputs you never downloaded. The project policy is stricter:
  verify first.

**Expected final state:** complete, verified fMRIPrep derivatives locally for the
subjects you intend to continue with, and — only if you chose to — remote space
freed for that pipeline.

**What not to do:** do not clean up before downloading and verifying; do not
force-enable the download step to skip reconciliation; do not assume a file that
exists has content; do not treat remote cleanup as reversible. See
[`functional-preprocessing.md#download-and-cleanup`](functional-preprocessing.md#download-and-cleanup).

---

## 5. Review FD and approve the FD gate

**Use this when:** fMRIPrep is complete and verified, and you need to decide the
motion thresholds that gate XCP-D.

**Starting state:** confounds TSVs exist under the configured fMRIPrep
directory. No FD summary may exist yet.

**Role and safety:** analyst or admin, and only for a project the account is
assigned to. An **RA may read the summary but may never approve** — the app
re-reads the account from the users file at the moment of approval and refuses
any role other than analyst or admin before anything is written. Approving the
gate is a real state change: it unlocks the XCP-D run panel, and a later
threshold change requires re-running XCP-D.

**Steps:**

1. Open **fMRI Analysis → 🔧 Preprocessing → XCP-D Pipeline → FD Inspection**.
2. If the tab shows **No FD summary yet**, generate it. If it shows that no
   confounds files were found, the fMRIPrep directory or the confounds files are
   wrong — fix that first.

   ![FD inspection tab before any summary exists](assets/functional-preprocessing/p11-fd-no-summary.png)

   *No FD summary yet. Synthetic demo data.*

3. Read the metrics: number of subject-session runs, mean of mean FD, and runs
   above 0.5 mm.
4. Read the distribution and the per-session plots.

   ![FD summary metrics, threshold inputs and the per-run preview table](assets/functional-preprocessing/p12-fd-summary.png)

   *FD summary metrics and the threshold preview table. Synthetic demo data.*

   ![Mean FD distribution across the staged runs](assets/functional-preprocessing/p12b-fd-distribution.png)

   *The mean-FD distribution. Synthetic demo data.*

5. Set the **FC Pipeline FD Threshold**, the **EC Pipeline Exclusion Threshold**
   and the **Minimum Remaining Scan Time**. Choose values you can defend in
   writing, and state them.

   ![Mean FD by session for the staged runs](assets/functional-preprocessing/p13-fd-session-plot.png)

   *Mean FD by session. Synthetic demo data.*

   ![The FD approval control and what approving it changes](assets/functional-preprocessing/p13b-fd-approve-gate.png)

   *The approval control. Synthetic demo data.*

6. Read the preview table: per-run remaining seconds and the coarse risk label.
7. Read the **Values this approval covers** table. It lists **all eight**
   configuration keys the gate covers — the FC, FC+GSR and EC `fd_thresh` and
   `min_time` values plus the exclusion rule's `mean_fd_threshold` and
   `min_scan_time` — and marks which of them your three inputs edit. The
   FC+GSR and EC values are approved exactly as configured, so read them before
   you approve: the approval covers the values shown, not the values you typed.
   The gate covers only those eight fields: the other command-affecting XCP-D
   settings — nuisance regressors, motion filter, bandpass, smoothing, atlases
   and the rest — are not covered by this approval and stay separate
   rerun-sensitive settings changed elsewhere.
8. Select **Approve Thresholds and Proceed**. The approval writes all eight
   values to the active project's own configuration file and records who
   approved them, when, and for which project in the pipeline state.

**Decision branches:**

- **A subject has almost no low-motion data** → it cannot survive censoring.
  Exclude it deliberately and document it, rather than lowering the threshold
  until it passes.
- **The thresholds are already approved and you change them** → the page tells
  you that updating them requires re-running XCP-D. Plan for that.
- **The run panel says the approval no longer matches the configured values** →
  it names the configuration keys that changed. Change them back, or re-approve
  on this tab so the recorded approval covers what XCP-D will really run with.
  Editing the configuration file by hand does not re-approve anything.
- **The run panel says the stored approval predates the reviewed record, does
  not record who approved it, or was not made by an approver role** → the old
  record cannot be verified against the current values. Re-approve the gate; an
  approval written before the eight-value record existed is never accepted.
- **You are not the person who owns the gate** → do not approve on someone
  else's behalf.

**Expected final state:** an approved FD gate whose record covers all eight
configured values, with recorded, defensible thresholds, and a documented list of
subjects excluded for motion.

**What not to do:** do not approve thresholds you cannot defend; do not lower a
threshold to rescue a subject; do not skip the fMRIPrep QC review because the FD
gate exists — an fMRIPrep failure that is not caught there becomes an XCP-D
failure later. See
[`functional-preprocessing.md#fd-review-and-the-fd-gate`](functional-preprocessing.md#fd-review-and-the-fd-gate).

---

## 6. Choose and run an XCP-D variant

**Use this when:** the FD gate is approved and you need denoised outputs for one
or more of the three variants.

**Starting state:** fMRIPrep derivatives are local and verified; the FD gate is
approved; no XCP-D run exists for the variant you need.

**Role and safety:** analyst. Starting a run is a real cluster action. The three
variants are independent SLURM array jobs and do **not** depend on each other.

**Steps:**

1. Open **XCP-D Runs**. If the tab shows a warning instead of the run controls,
   the gate is not current — go back to workflow 5 and re-approve. The warning
   states which case applies: the FD gate is not approved, the stored approval
   predates the reviewed record or does not name an approver, or the approved
   values no longer match the configured ones, in which case it lists the
   configuration keys that changed. This block is enforced in code; it is not a
   permission problem, and no run is started, no work directory is created and
   no cluster connection is opened while it applies.

   ![XCP-D run panel locked behind the FD gate](assets/functional-preprocessing/p14-xcpd-gate-locked.png)

   *The FD gate block. Synthetic demo data.*

2. Choose the variant you actually need. The motion, bandpass and smoothing
   values are read from the project configuration — read them on the panel or in
   the config, not from memory.

   ![The three XCP-D variant panels with their configured settings](assets/functional-preprocessing/p15-xcpd-variants.png)

   *The three variants. Synthetic demo data.*

3. Select subjects and sessions. Use the per-variant **incomplete** button to
   select only subjects that have not completed that variant, and **↩ Reset** to
   restore the full list.
4. Open **⚙️ SLURM Resources** and check `nprocs`, `omp_nthreads` and
   **Max concurrent jobs**. Total CPUs must stay inside the cluster QOS limit.
5. Open **🔍 Preview script with current settings** and read the generated array
   script before starting.
6. Start the run and keep the job ID.
7. Expand **📋 Subject Completion Status** and use **🔄 Rescan** to see which
   subjects finished.

   ![Per-subject XCP-D completion status for the selected pipeline](assets/functional-preprocessing/p16-xcpd-subject-completion.png)

   *Per-subject completion. Synthetic demo data.*

**Decision branches:**

- **You need FC and EC** → run both; they are independent and can be submitted
  together when quota allows.
- **Quota is tight** → submit one variant, download it, clean up, then submit
  the next. Running all three concurrently can accumulate 1–2 TB of work
  directories.
- **A subject shows an fMRIPrep problem** → the page skips it and tells you. Fix
  the fMRIPrep output or exclude the subject deliberately.
- **The atlas you want is missing** → the atlas catalog is configuration-driven.
  A custom project atlas needs its dataset staged; that is an administrator
  change.

**Expected final state:** a running or completed XCP-D run for the variant you
chose, with a recorded job ID and a subject list that matches what you selected.

**What not to do:** do not run XCP-D before the FD gate is approved; do not
re-regress confounds after XCP-D; do not describe `ec` as causal or as
"no scrubbing"; do not start a run without reading the script preview; do not
hardcode an image path. See
[`functional-preprocessing.md#xcp-d-variants`](functional-preprocessing.md#xcp-d-variants).

---

## 7. Review post-XCP-D QC and approve the QC gate

**Use this when:** at least one XCP-D variant has completed and you need to move
on to subject-level analysis.

**Starting state:** XCP-D outputs exist locally for one or more variants; the QC
gate is not approved.

**Role and safety:** analyst. Approving the gate unlocks the intended flow, but
it is **advisory in the app**: the connectivity and group-statistics submit
pages do not refuse to dispatch when it is not approved, and the scripts can be
run from a shell. Treat it as a review obligation, not as a safety net.

**Steps:**

1. Open **Post-XCP-D QC** and read the report counts for FC, FC+GSR and EC.

   ![Post-XCP-D QC tab with the per-variant report counts](assets/functional-preprocessing/p17-post-xcpd-qc.png)

   *Post-XCP-D QC. Synthetic demo data.*

2. Read the **FC Motion / Censoring Summary**: `n_censored` and `pct_retained`
   per subject.
3. Read the **EC Exclusion Preview** and confirm it matches the subjects you
   documented as motion exclusions.
4. Open **fMRI Analysis → 🔧 Preprocessing → XCP-D QC Reports** and read the
   per-session reports for the variant you will analyse.

   ![XCP-D session report viewer with the per-session selector](assets/functional-preprocessing/p18-xcpd-qc-reports.png)

   *Per-session XCP-D reports. Synthetic demo data.*

5. Confirm that the exclusions you documented earlier are consistent with what
   the QC tables show.
6. Approve the gate.

**Decision branches:**

- **A variant you need has no reports** → it has not completed. Do not approve
  on the strength of the other variants.
- **Retention is far below what you expected** → revisit the FD thresholds or
  the subject selection; do not approve and hope.
- **The QC tables disagree with your documented exclusions** → resolve the
  disagreement before approving.

**Expected final state:** an approved QC gate, a recorded set of exclusions, and
a variant whose outputs you have actually read.

**What not to do:** do not approve a gate for a variant you did not run; do not
describe the QC gate as enforced; do not treat an approved gate as evidence that
the data is good; do not move on to analysis with an unresolved disagreement
between the QC tables and your notes. See
[`functional-preprocessing.md#post-xcp-d-qc-and-the-qc-gate`](functional-preprocessing.md#post-xcp-d-qc-and-the-qc-gate).

---

## 8. Re-run a stage safely

**Use this when:** you need to repeat a stage — after a parameter change, a
failed run, or a corrected input.

**Starting state:** outputs and possibly an approved gate already exist for the
stage you want to repeat.

**Role and safety:** analyst for re-running; **administrator-only** for anything
that deletes local outputs. Deleting derivatives to get around a safeguard is
never acceptable.

**Steps:**

1. Write down **why** you are re-running and **what** will change.
2. Check what the re-run invalidates. Re-running XCP-D after the QC gate is
   approved **automatically invalidates the QC approval**, and you must re-review
   QC.
3. Check what still references the current outputs. Uncommit and migration are
   blocked while derivatives or an active HPC workflow reference a session; that
   safeguard is intentional.
4. Decide where the old outputs go. Prefer a deliberate, documented removal
   through the page's own control over a hand-written `rm`.
5. Re-run, then re-verify: re-read the reports, re-check the mask actually used,
   and re-approve any gate the run invalidated.

**Decision branches:**

- **Only one subject is wrong** → re-run that subject, not the cohort.
- **A parameter changed** → the FD gate and the QC gate both need re-review, and
  downstream results are no longer comparable.
- **The page refuses the re-run** → a safeguard is blocking it. Read the message
  and resolve the cause; do not delete derivatives to unblock it.
- **Remote cleanup is required first** → download and verify what you still
  need, then clean up.

**Expected final state:** a re-run whose reason, scope and consequences are
recorded, with every invalidated gate re-reviewed and every downstream result
marked as not comparable to the previous one.

**What not to do:** do not delete derivatives to bypass a guard; do not re-run a
stage and keep the old QC approval; do not re-run a cohort to fix one subject; do
not present a re-run result as comparable with the previous one without saying
what changed. See
[`functional-preprocessing.md#re-running-a-stage`](functional-preprocessing.md#re-running-a-stage).

---

## HPC resource pools, CPU fallback and FastSurfer

This page is about fMRIPrep, the FD gate and XCP-D. The scheduler-partition
settings you may see in **Settings** belong to a separate, administrator-only
section, and it is worth knowing what they do and do not do before you rely on
them.

**The Settings section edits configuration only.** It runs one read-only
partition query when an administrator presses **Discover Partitions**, shows the
result in a read-only table, and edits the configured GPU and CPU partition
pools, the device mode and the CPU-fallback checkbox. It does not plan a
workload, does not generate a script and does not submit a job. The detail is in
[`functional-preprocessing.md#administrator-resource-configuration`](functional-preprocessing.md#administrator-resource-configuration).

**What the query does not prove.** The table reports partition metadata only. It
does not prove that capacity is free, that the account or the QOS is valid, or
that a job would be accepted at all, and the requested wall time is not
compared with the partition time limit. The configured partition order is
emitted as one comma-separated list and is **not** a scheduler placement
priority — SLURM decides where the job actually lands.

**CPU fallback lives in a library, not in the app.** The `auto` → CPU fallback
rule is implemented in `neuconn_app/utils/hpc_resources.py`. The only thing in
this repository that uses it to write scripts is an untracked legacy helper
(`script/hpc/run_batch.py`) that still hardcodes study values; it must not be
committed or run unchanged. There is no FastSurfer page in the app, so nothing
here plans, submits, monitors, downloads or retries a FastSurfer job.

**No orchestrator.** There is no unified dependency graph, no persistent health
state and no automatic per-stage retry. The retry and restart controls and the
persisted state files described in workflow 3 are manual, per-workflow features
for fMRIPrep and XCP-D only.

**FastSurfer versions and longitudinal mode.** An unknown or unverified
FastSurfer version is refused for both the segmentation and the surface
workload, before anything is written; the project stays on its currently pinned
image, and moving to a newer release is a separate, controlled change that needs
support tests, new output roots and a triage of the existing surface and
`VentricleChoroidVol` outputs. The `fastsurfer.longitudinal` configuration key
is declarative only — nothing reads it, and the existing helpers are
cross-sectional.

---

## Related guides

- Detailed preprocessing reference:
  [`functional-preprocessing.md`](functional-preprocessing.md)
- Functional analysis tasks:
  [`functional-analysis-workflows.md`](functional-analysis-workflows.md)
- Analyst end-to-end guide:
  [`analyst-data-analysis.md`](analyst-data-analysis.md)
- fMRIPrep on HPC:
  [`fmriprep-hpc-workflow.md`](fmriprep-hpc-workflow.md)
- App overview and navigation: [`neuconn-app.md`](neuconn-app.md)
- Connectivity analysis: [`connectivity-analysis.md`](connectivity-analysis.md)
- Ingest tasks: [`dicom-ingest-workflows.md`](dicom-ingest-workflows.md)
- BIDS validation and QC:
  [`bids-validation-and-qc.md`](bids-validation-and-qc.md)
