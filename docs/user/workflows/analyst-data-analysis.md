# Analyst data analysis guide

This guide is for a new analyst or postdoc who has to take a dataset from raw
sessions to a defensible group result. It assumes you have an **analyst**
account on the NeuConn app.

Two rules that shape everything below:

- **The app orchestrates; the scripts decide.** The app builds, submits and
  monitors jobs. The files written by `script/` are the authoritative results.
  If the app view and the files on disk disagree, the files win — rescan, then
  check the script outputs and logs.
- **The app never invents an analysis that the project does not have.** If a
  page is not there, the capability is not configured for that project. Do not
  enable a pipeline just to make a page appear.

---

## 1. Sign in, choose a project, and know your permissions

1. Open the app URL your administrator gave you.
2. On the sign-in page choose **Project** first — only projects assigned to
   your account are accepted — then enter your username and password.
3. If you are assigned to more than one project, switch projects with the
   sidebar **Project** selector. Switching clears page state; it never mixes
   data between projects.
4. The sidebar shows your account and role. **Sign out** when you finish.

### What an analyst may do

| Area | Analyst |
|---|---|
| Data Ingest (upload, review, commit, uncommit, migration, protocol acceptance) | yes |
| Data QC (dataset overview, subject data, anat/func/dwi/fmap visual QC) | yes — read and review; see the admin-only QC controls below |
| fMRI Analysis (preprocessing, subject level, group level) | yes, in projects that expose it |
| Analysis job control: HPC submission, cancelling a queued or running job, remote cleanup of that pipeline's outputs | yes, where the page offers it — see the safeguards below |
| dMRI Analysis and Comparison categories | visible where the project exposes them |
| Settings, user management, Pipeline Builder | no |
| Administrator overrides (committing despite unresolved identity cases, recovery, not-expected/restore, exclusion-rule management, cancel/re-ingest/retry of an **ingest** job) | no |
| Confirming a strong identity conflict, adopting a stored identity key, or committing with an explicit audited override for duplicate-session/failed/unavailable T1 or failed DICOM `data_checks` | only with the explicit `identity_confirm` capability — the analyst role alone is not enough |
| Data QC **Move Selected to Excluded** / **Restore**, and editing participant metadata | no — administrator-only |

An analyst is an RA-level ingest/QC account **plus** the analysis categories.
It is not an administrator: `is_admin` is false, and every administrator-only
control stays hidden or disabled for you.

### The `identity_confirm` capability

Confirming a **strong** identity conflict and updating a subject's **stored
identity key** are open to an administrator, or to a valid, enabled `ra` or
`analyst` account that an administrator has explicitly granted the
`identity_confirm` capability:

```bash
python script/neuconn_users.py set-permissions --username <name> --permissions identity_confirm
```

- Your role alone never grants it. Ask an administrator for the grant, then sign
  out and sign back in.
- The grant is re-checked against your current account when the change is
  applied. If the account was disabled, deleted or stripped of the capability
  after the page opened, the action is refused.
- It grants nothing else: Settings, user management, BIDS recovery, ingest-job
  cancel/re-ingest/retry and committing despite unresolved identity cases
  remain administrator-only.

Overriding a **duplicate session** (`identity_duplicate_session`, NMI ≥ 1.98
matching another session), a **failed or unavailable** T1 identity check
(`identity_t1_low` / `identity_t1_unavailable`; when T1 is missing/unavailable,
the key-update panel is not shown for anyone — authorized identity reviewers use
the commit-area T1-unavailable override instead), or failing DICOM `data_checks`
(for example, `PatientID` mismatch) is open to administrators **and** valid,
enabled accounts granted `identity_confirm`, with an explicit confirmation
checkbox and non-PHI reason (audited in `commit_overrides.jsonl`,
`manifest.json`, and `auth.jsonl`). Detection is never weakened:
duplicate-session and low-NMI failures remain active. Plain RAs and analysts
**without** `identity_confirm` remain strictly blocked on both UI and backend.
Committing despite unresolved identity cases (**Administrator override: commit
despite unresolved identity cases**) remains strictly administrator-only, even
with `identity_confirm`.

### Analysis job control and its safeguards

Opening the analysis categories also gives you the job controls those pages
expose: submitting HPC jobs (fMRIPrep, XCP-D, connectivity, group statistics),
cancelling a queued or running analysis job, and cleaning up that pipeline's remote
files after you have downloaded its outputs. These were previously reachable
only by administrators.

This does **not** widen remote permissions beyond what each page already does:
you can only act through the controls the page renders, on the targets the page
builds from project configuration. Before you submit, cancel or clean up:

- review the subject/session list, pipeline, atlas and output paths in the
  page's preview before confirming;
- follow the project's HPC procedures (queue limits, quota, shared scratch);
- download outputs **before** cleanup — remote cleanup is irreversible;
- never edit or run a remote command by hand to bypass a disabled control.

Pipeline gates, derivative references and HPC-workflow references still block
the actions they have always blocked. A locked gate is not a permission problem.

### When to escalate to an administrator

Ask an administrator when you need any of the following. Do not try to work
around them:

- changing project paths, HPC connection settings or software images (Settings);
- creating or editing accounts, roles and project assignments;
- committing despite unresolved identity cases (administrator-only even with
  `identity_confirm`);
- granting the `identity_confirm` capability, or overriding duplicate/failed/
  unavailable T1 checks, failing DICOM `data_checks`, or adopting a stored
  identity key when your account does not carry that capability;
- BIDS recovery, marking a session not-expected, restoring an expected session;
- editing ingest exclusion rules;
- cancelling, re-ingesting or retrying an **ingest** job;
- moving scans to `bids_excluded`, restoring them, or editing participant
  metadata in **Data QC**.

### Project differences you must respect

| | Longevity | Loneliness |
|---|---|---|
| Analysis categories in the app | fMRI Analysis, dMRI Analysis, Comparison | none — Data Ingest and Data QC only |
| Resting-state BOLD | 1 run, 480 volumes | 1 run, 750 volumes |
| Task fMRI | not configured | 1 run, 750 volumes |
| DWI | 5 runs, gradients required | no DWI sequence configured |
| Field maps | `dir-AP_epi` and `dir-PA_epi` | `dir-PA_epi` only |

Loneliness currently exposes **no** analysis categories, even to
administrators, because no analysis configuration exists for it. Do not read
the absence of a page as a permission problem. Today the dMRI Analysis and
Comparison categories in Longevity are placeholders: they open, but the
underlying pages are not implemented yet, so do not plan work around them.

---

## 2. Orient yourself in the dataset

Before touching any analysis, confirm the shape of the data you were given.

1. Read `bids/dataset_description.json` and `bids/participants.tsv`.
2. Check the **group** and **session** columns in `participants.tsv`. A subject
   without a group cannot enter a group contrast, and a subject missing a
   session cannot enter a longitudinal contrast.
3. Confirm the longitudinal design: which sessions exist (`ses-01`, `ses-02`)
   and what each one means (baseline vs follow-up).
4. Open **Data QC → 📊 Dataset Overview** for the modality breakdown, then
   **Data QC → 📋 Subject Data** for the participant table.
5. Note the difference between *present in BIDS* and *usable*: a committed
   session can still be excluded for QC reasons later.

Privacy rules that apply to everything you write:

- Never copy **PatientName**, **PatientID** or a birth date into notes, commit
  messages, tickets, reports or slides.
- Refer to subjects by BIDS label only (for example `sub-901`).
- Keep notes about participants free of identifying details; describe the
  evidence, not the person.

---

## 3. Confirm ingest and coverage

Analysis is only as good as the ingest underneath it.

1. Read the task-based ingest guide first:
   [`dicom-ingest-workflows.md`](dicom-ingest-workflows.md). The detailed
   reference is [`dicom-ingest.md`](dicom-ingest.md).
2. Open **Data Ingest → Dashboard** and check the four work queues: missing
   sessions, identity mismatch, protocol mismatch, data integrity.
3. Confirm every subject/session you plan to analyse is **committed**, not
   merely uploaded or pending review.
4. Do **not** upload to an unregistered target, and do not bypass review. If a
   session is assigned to the wrong subject, use the documented task workflow
   rather than a shortcut.
5. Record what you found. An unresolved identity or protocol finding must be
   resolved (or explicitly accepted with a documented reason) before the data
   enters an analysis.

---

## 4. Raw QC and exclusions

Raw QC happens before preprocessing and decides what enters the pipeline.

1. Work through **Data QC** per modality:
   - 🧠 Anatomical — T1w visual check, dimension table
   - 🎯 Functional — EPI visual check, dimension table
   - 🔗 Diffusion — DWI visual check
   - 🗺️ Field maps — fieldmap visual check
2. Also run the repository validators when you need a scripted check:
   [`bids-validation-and-qc.md`](bids-validation-and-qc.md).
3. Review and **document** each exclusion decision: which modality, which run,
   what you saw, and why the scan should not enter the analysis. A later reader
   must be able to reproduce the decision.
4. Keep exclusions and "not analysed" separate in your notes. A session can be
   committed and valid but still excluded from a particular analysis.

**You cannot apply exclusions yourself.** In **Data QC** the controls that
change data are administrator-only and are disabled for an analyst:

- **🗑️ Move Selected to Excluded** and **↩️ Restore** in the Exclusion Manager;
- editing participant metadata in **📋 Subject Data** (read-only for you).

Your job is to review, document and escalate: record the decision with its
evidence, then ask an administrator to apply it. Never work around a disabled
control — for example by moving files into `bids_excluded` from a shell, or by
editing `bids/participants.tsv` by hand. Excluded scans keep their original
structure and are auditable; an out-of-band move is not.

Exclusion-rule management (the ingest rules that decide which series are
dropped from BIDS) is also administrator-only. Ask an administrator to change it.

---

## 5. Preprocessing: fMRIPrep → FD gate → XCP-D → QC gate

The pipeline is gated. Each stage must be approved before the next unlocks.

```
fMRIPrep → fMRIPrep QC reports → FD inspection → [FD gate] → XCP-D fc / fc_gsr / ec → post-XCP-D QC → [QC gate] → subject level → group level
```

Do not skip a stage. Reviewing the fMRIPrep QC reports before the FD inspection is
part of the chain, not an optional detour: an fMRIPrep failure that is not caught
there becomes an XCP-D failure later.

### 5.0 Project policy versus software enforcement

This distinction matters, so read it before you rely on a control:

| Control | What the software actually does |
|---|---|
| **FD gate** | **Hard block.** Until the thresholds are approved, the XCP-D run panel in the app refuses to render the run controls at all. This is the one gate the app enforces in code. |
| **fMRIPrep QC review** | **Not enforced.** The reports are available to read; nothing stops you submitting XCP-D without having looked at them. |
| **Post-XCP-D QC gate** | **Advisory in the app, not a hard block on the analysis pages.** Approving it unlocks the intended flow, but the connectivity and group-statistics submit pages do not refuse to dispatch when it is not approved, and the scripts can be run directly from a shell. |
| **Brain mask** | **Policy, not a block.** See section 6. |
| **Custom voxelwise group model** | **Gated in code** — every MixedLM run requires an explicit research acknowledgement and every output is stamped `NOT CALIBRATED`. See section 9.5. |

A locked or disabled control is a deliberate safety check. Never work around one by
running scripts that bypass the app's approval state without telling your supervisor
— and never describe an advisory gate as if it were enforced.

### 5.1 fMRIPrep

1. **fMRI Analysis → 🔧 Preprocessing → 📊 fMRI Dashboard** shows per-subject
   status. Click **🔄 Rescan** after anything changes on disk.
2. **fMRI Analysis → 🔧 Preprocessing → fMRIPrep Submit** submits to the
   cluster; **fMRIPrep QC Reports** shows the per-subject HTML reports.
3. Read the script-side workflow too:
   [`fmriprep-hpc-workflow.md`](fmriprep-hpc-workflow.md).

### 5.2 HPC configuration

Every host, port, remote path, image and license path comes from the project
YAML (`neuconn_app/config/longevity_config.yaml` over
`neuconn_app/config/default_config.yaml`). Nothing is hardcoded, and you must
not hardcode a host, user or path in a script or notebook either. If an HPC
value is wrong, that is a **Settings** change — ask an administrator.

See [`../troubleshooting/hpc-and-path-issues.md`](../troubleshooting/hpc-and-path-issues.md)
for path and connection failures.

### 5.3 FD review and the FD gate

1. **fMRI Analysis → 🔧 Preprocessing → XCP-D Pipeline → FD Inspection**.
2. Generate or refresh the FD summary, review the mean-FD distribution and the
   projected retention, then set the thresholds you can defend.
3. Approve the thresholds. Until the FD gate is approved, the XCP-D run panel
   stays locked.

### 5.4 XCP-D variants

The values are read from `neuconn_app/config/longevity_config.yaml` (section
`xcpd`); check the config or the pipeline panel if a run disagrees with this page.

| Pipeline | Nuisance strategy | Motion / bandpass / smoothing | Use |
|---|---|---|---|
| `fc` | acompcor, no GSR | FD censoring at 0.3 mm, 0.01–0.08 Hz, 6 mm smoothing | primary functional connectivity |
| `fc_gsr` | 36P with global signal regression | FD censoring at 0.3 mm, 0.01–0.08 Hz, 6 mm smoothing | GSR comparison |
| `ec` | acompcor, no GSR | FD censoring at **0.5 mm**, 0.01–0.10 Hz, **no smoothing** | effective-connectivity variant — **not causal**; do not describe it as directional or causal evidence |

All three write `censored` XCP-D output. **EC is not a "no scrubbing" pipeline** —
it censors at a looser FD threshold, and the output is censored rather than
interpolated.

All three read fMRIPrep derivatives directly and run as independent SLURM array
jobs. Monitor with **🔄 Refresh status**; fetch per-task logs before you
conclude a run failed.

**Do not re-regress confounds after XCP-D.** The denoised BOLD from XCP-D is
already clean. The only post-XCP-D processing that is allowed is bandpass
filtering (when the variant has not already done it), spatial smoothing, and
the connectivity computation itself. Re-adding motion, aCompCor or any other
noise regressors double-denoises the data and invalidates the result.

### 5.5 Post-XCP-D QC and the QC gate

1. **XCP-D Pipeline → Post-XCP-D QC**: check report counts for fc / fc_gsr /
   ec, the FC motion/censoring summary, and the EC exclusion preview.
2. Confirm the exclusions you documented in step 4 are consistent with what
   the QC tables show.
3. Approve the gate to unlock subject-level and group-level analysis.

Gate state is shown in the sidebar (**fMRI gates** / **dMRI gates**). A locked
gate is a deliberate safety check — never work around it by running scripts
that bypass the app's approval state without telling your supervisor.

### 5.6 Submitting, cancelling and cleaning up analysis jobs

The analysis pages let an analyst submit HPC jobs, cancel queued or running
analysis jobs, and clean up that pipeline's remote files. The Cancel Job control
is not restricted by job state; these are real cluster actions:

- **Review before you act.** Check the subject/session selection, pipeline,
  atlas, measures and output paths in the page's preview, and use
  **🔍 Preview script with current settings** where it is offered.
- **Cancel** only the queued job you submitted, and only when you understand
  the dependency it may cascade to. A running job is not yours to kill.
- **Clean up only after downloading.** Remote cleanup removes the output
  directory, work directory, SLURM script and logs for that pipeline, and it
  cannot be undone.
- Follow the project's HPC procedures for queue limits and quota; the pages do
  not lift them.
- Do not extend these actions beyond the page: no hand-written remote
  `scancel`, `rm` or `sbatch` to reach something a disabled control protects.

---

## 6. Subject level: local measures and coverage

1. **fMRI Analysis → 👤 Subject-Level → 📊 Local Measures Coverage** is a
   read-only dashboard of ALFF / fALFF / ReHo coverage per subject and session,
   read from XCP-D outputs. It submits nothing.
2. Use it to answer: which subjects and sessions exist for each pipeline, and
   which are missing.
3. If a subject is missing, fix the cause (incomplete XCP-D, wrong pipeline,
   uncommitted session) before continuing.

**Mask requirement (policy, not a hard block).** Every whole-brain voxelwise
analysis must apply the dilated MNI brain mask
`atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz` before computing maps and before
group statistics. Without it you compute over far more voxels than the brain and
inflate both runtime and multiple-comparison burden.

The scripts do **not** all refuse to run without it:

- the seed script looks for the mask in `<project-root>/atlases/` and then under
  `$FSLDIR/data/standard/`, and if it finds neither it logs a warning and computes
  over **all** voxels, recording which mask it actually used in the `*_meta.json`;
- the group voxel script prefers the project dilated mask, then a cached group
  mask, and finally derives a mask from the maps themselves.

So check the recorded mask before you trust a map. Do not claim in a write-up that
a control enforced the mask — verify it.

**The app's read-back does refuse to call a fallback map compliant.** The
scripts still resolve and record whatever mask they found, but the 🎯 Seed
Connectivity Viewer classifies the recorded provenance and never shows a
fallback-masked map as a policy-compliant whole-brain result: a map masked with
the `$FSLDIR` copy renders a `NONCOMPLIANT` error, a mask path that cannot be
proven to be the project mask renders a `NONCOMPLIANT` warning, and a sidecar
with no mask provenance at all renders "Brain mask provenance not recorded" —
never a success banner. `brain_mask_policy_compliant` is `true` **only** for
`project_dilated_mni`, and a recorded claim is downgraded whenever the recorded
path does not classify as the project mask. This is read-back labelling, not
execution enforcement: nothing refuses to *compute* a map.

**Fisher-z.** Correlation-type measures are Fisher-z transformed before group
statistics. `mutual_information` is excluded from that transform. See
[`connectivity-analysis.md`](connectivity-analysis.md) for the eight measures.

---

## 7. Seed connectivity

1. **fMRI Analysis → 👤 Subject-Level → 📤 Submit Seed Connectivity**.
2. Choose **pipeline** (`fc`, `fc_gsr`, `ec`), then **atlas**, then one or more
   **seeds**. Changing pipeline or atlas resets the seed selection, so pick in
   that order.
3. Choose the **measures** (any subset of the eight).
4. Choose subjects/sessions. The default selection is the first few pairs —
   widen it deliberately.
5. **Review before you submit.** Check pipeline, atlas, seeds, measures,
   subject list and the output location. A wrong pipeline silently reads the
   wrong derivative tree.
6. Submit, then follow the job status. Read the logs when a job fails; the
   output files are the authoritative result.

Outputs, per subject and session (the runtime layout the scripts actually write):

```
derivatives/connectivity/<pipeline>/sub-<ID>/ses-<session>/seed/<seed-id>/
    *_atlas-<atlas>_measure-<measure>_seed-to-parcel.tsv
    *_measure-pearson_seed-to-voxel_zmap.nii.gz
    *_meta.json
```

`<seed-id>` is the filesystem-safe identifier derived from the seed spec
(`atlas-<atlas>:<parcel>`, `sphere:…` or `nifti:…`).

Run manifests and log references live under `derivatives/pipeline_runs/`.

---

## 8. Network connectivity

Networks here are **atlas-defined sets of ROIs**, not individual seeds.

1. **fMRI Analysis → 👤 Subject-Level → 📤 Submit Network Connectivity**.
2. Choose pipeline, atlas and measures, then the subjects/sessions.
3. Review before submitting, as above.

Outputs (the runtime layout the scripts actually write):

```
derivatives/connectivity/<pipeline>/sub-<ID>/ses-<session>/network/atlas-<atlas>/
    *_measure-<M>_relmat[-z].tsv
```

Group-level network outputs live under
`derivatives/connectivity/<pipeline>/<atlas>/network/group/`.

---

## 9. Group analysis

### 9.1 Choose the model deliberately

| Model | Question it answers | Output folder |
|---|---|---|
| **2×2 mixed** (group × session) | does the pre→post change differ between groups, and what are the main effects? | `<model dir>/2x2_mixed/` |
| **Delta** (post − pre) | what does the per-subject change look like, and does it differ by group? | `<model dir>/delta/` |

They are siblings, not alternatives to blur together: a delta contrast stacks
per-subject `ses-02 − ses-01` maps, while the mixed design keeps both sessions
in the model. State which one you used, and why.

Before you run anything:

- confirm the group column and both sessions exist for every included subject;
- decide the covariates **before** looking at results, and state them;
- confirm the exclusions you documented are actually applied;
- record the exact sample size per group and per session.

### 9.2 Correction and methods

- **Permutation / TFCE** — FSL `randomise` with TFCE; 5000 permutations is the
  project default for publication analyses. The `corrp` output of a TFCE run is
  already FWE-controlled; do not apply a second FWE step on top of it.
- **Parametric / LMM fast path** — a much faster parametric route exists for the
  same mixed design. It is useful for exploration and for checking sign
  conventions against `randomise`. It is not a substitute for the permutation
  result in a publication claim.
- **Voxel branch** of the group submit page: GRF (cluster extent), TFCE
  (permutation), FDR (Benjamini-Hochberg).
- **Matrix branch**: paired t + FDR across edges, NBS, or threshold-free NBS. The
  backend is spelled `tfnbs` on the command line (`paired_t_fdr` / `nbs` /
  `tfnbs`).

Always report which correction you used, the threshold, and the number of
permutations. Never report an uncorrected map as a result.

### 9.3 Effect sizes and direction

The pipeline reports t/z statistics, corrected p maps and cluster tables. If you
need a standardized effect size, compute it from the same design and state the
method — do not present a statistic the pipeline did not produce as if it had.

### 9.4 Do not overclaim causality

This is an observational longitudinal intervention study. Report associations
and pre→post differences. In particular, the **EC** (effective connectivity)
variant is **not causal**: it is a connectivity variant with different
denoising and bandpass settings, not a causal-inference method. Never write
that EC shows "A drives B".

### 9.5 Custom voxelwise group model — research only, not calibrated

The structured custom voxelwise group model (Model Builder → custom voxel) is a
**research path**. It is not a publication route and it is not calibrated.

- **Every** output of that engine — every estimator, every inference method — is
  stamped `NOT CALIBRATED` / `exploratory`. The validation behind it is
  synthetic only: the earlier planted-effect study on a pilot-design smooth
  mask, and the later real-cohort-like residual-smoothness study
  (`CAL-VOXEL-2026-12-22`) run through the shipped CLI on the project dilated
  2 mm MNI mask intersected with a pre-declared bounding box. That later study
  is a **bounded subvolume** (5 710 of 292 019 in-mask voxels), so
  **whole-brain dilated-mask calibration remains outstanding** and no
  real-cohort claim is made anywhere.
- **Every MixedLM run requires an explicit research acknowledgement.** Not only
  the MixedLM + pTFCE combination: the MixedLM statistic itself is the
  uncalibrated quantity, so an uncorrected or FDR-corrected MixedLM run is
  refused without the acknowledgement. The acknowledgement is **default OFF** in
  the UI (`research_acknowledged` / `--research-acknowledgement`), and the error
  carries the exact text you must acknowledge.
- **The pre-registered C4 criterion is not met — for MixedLM or for any other
  estimator that can be evaluated.** C4 requires the planted effect to recover
  the correct sign **and** exact peak location, with the significant-cluster
  centroid within 2.0 voxels of the blob centre. In `CAL-VOXEL-2026-12-22` the
  pre-registered effect run (seed 21000) failed C4 for `pooled_delta_t`,
  `ancova` and `mixedlm`: the sign is correct and the centroid is well inside
  tolerance (0.52–0.69 voxels), but the largest effect lands one voxel from the
  blob centre, so the exact-peak-location clause fails. `ols` is **not
  evaluable** at all, because the shipped compiler refuses `inference='ptfce'`
  for `ols` and C1/C2/C4 therefore have no FWER cluster to count. Supplementary
  (not pre-registered) runs are context only and never a verdict. Passing
  C1–C3 does **not** clear the `NOT CALIBRATED` stamp and does **not** enable a
  real analysis. The historical Stage 4 MixedLM C4 failure (max |Z| 3.769
  against an FWER threshold of 3.903, i.e. no significant cluster) is unchanged
  and was neither reproduced nor manipulated.
- Do not use this path for a real cohort result, and never present one of its
  outputs as a finding. Treat anything it produces as exploratory method
  development.

Read the full remediation and evidence in
[`docs/developer/group-custom-voxel-stage4.md`](../../developer/group-custom-voxel-stage4.md)
(the latest stage), with the numerical evidence in
[`docs/developer/group-custom-voxel-stage4-evidence.json`](../../developer/group-custom-voxel-stage4-evidence.json),
and the real-cohort-like synthetic calibration study in
[`docs/developer/cal-voxel-calibration.md`](../../developer/cal-voxel-calibration.md).

---

## 10. Interpretation and reporting

Every claim must be traceable to a number.

For each result, be able to state:

- the pipeline (`fc`, `fc_gsr`, `ec`), atlas, seed/network and measure;
- the model (2×2 mixed or delta), the contrast, and the covariates;
- the sample size per group and per session, and the exclusions applied;
- the correction method, threshold and permutation count;
- the QC evidence: which gates were approved, and what the QC tables showed;
- where the files are, so another person can re-open them.

Report the sessions you actually analysed. A longitudinal claim needs session
evidence, not just a group label.

Never put **PatientName**, **PatientID** or a birth date into a report, a
figure caption, an issue or a commit message.

---

## 11. Troubleshooting by task

| Symptom | What to check |
|---|---|
| Subject missing a group | `bids/participants.tsv` group column; a subject without a group cannot enter a group contrast |
| Subject missing a session | Data Ingest → Dashboard coverage; the session may be uncommitted, not-expected, or never acquired |
| fMRIPrep incomplete | fMRI Dashboard status + **Rescan**; then fMRIPrep QC reports and the per-subject logs |
| XCP-D incomplete for one variant | Confirm you are looking at the right variant (`fc` / `fc_gsr` / `ec`) and that the FD gate was approved before the run |
| Stage locked ("locked until the … gate is approved") | The gate is not approved. Complete the review, or ask the person who owns the gate |
| HPC path / auth / job failure | HPC values come from project YAML. Check the connection, then the job logs. Settings changes need an administrator |
| Dashboard looks stale | Use the page's **Rescan** control; dashboards cache by design and do not re-scan on every rerun |
| Existing derivatives block a change | Uncommit and migration are blocked while derivatives or an active HPC workflow reference the session. That safeguard is intentional — do not delete derivatives to get around it |
| "Administrator access required" / control disabled | The action is administrator-only. Escalate; do not look for another route |

---

## 12. First-analysis checklist

- [ ] Signed in, correct project selected, role confirmed as analyst
- [ ] Read `bids/dataset_description.json` and `bids/participants.tsv`; groups and sessions understood
- [ ] Data Ingest → Dashboard reviewed; every planned session committed
- [ ] No unresolved identity or protocol findings for the planned sessions
- [ ] Raw QC done per modality; exclusion decisions documented and escalated to an administrator for application
- [ ] fMRIPrep complete for the planned subjects
- [ ] FD gate approved with defensible thresholds
- [ ] XCP-D complete for the pipeline(s) you will use
- [ ] Post-XCP-D QC reviewed and the QC gate approved
- [ ] Local Measures Coverage confirms subject/session coverage
- [ ] Dilated MNI mask applied for whole-brain voxelwise work, and the mask actually used verified in the output metadata
- [ ] Seed / network submissions reviewed before submitting
- [ ] Group model (2×2 mixed vs delta), covariates and exclusions decided and written down
- [ ] Correction method, threshold and permutation count recorded
- [ ] No `NOT CALIBRATED` research output is being reported as a result
- [ ] Results traced to files; no identifying data in notes or reports

---

## Related guides

- Ingest tasks: [`dicom-ingest-workflows.md`](dicom-ingest-workflows.md)
- Ingest reference: [`dicom-ingest.md`](dicom-ingest.md)
- BIDS validation and QC: [`bids-validation-and-qc.md`](bids-validation-and-qc.md)
- fMRIPrep on HPC: [`fmriprep-hpc-workflow.md`](fmriprep-hpc-workflow.md)
- Connectivity analysis: [`connectivity-analysis.md`](connectivity-analysis.md)
- App overview and navigation: [`neuconn-app.md`](neuconn-app.md)
- Submit-page options: [`../../../neuconn_app/pages_connectivity_submit/README.md`](../../../neuconn_app/pages_connectivity_submit/README.md)
- Pipeline architecture: [`../../developer/architecture/connectivity-pipeline.md`](../../developer/architecture/connectivity-pipeline.md)
- Custom voxelwise group model (research only): [`../../developer/group-custom-voxel-stage4.md`](../../developer/group-custom-voxel-stage4.md)
- Parameters: [`../reference/parameter-considerations.md`](../reference/parameter-considerations.md)
- Commands: [`../reference/commands-and-entrypoints.md`](../reference/commands-and-entrypoints.md)
- Troubleshooting: [`../troubleshooting/common-failures.md`](../troubleshooting/common-failures.md), [`../troubleshooting/hpc-and-path-issues.md`](../troubleshooting/hpc-and-path-issues.md)
