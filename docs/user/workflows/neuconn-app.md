# NeuConn App

The app is the interactive layer for QC, configuration, and workflow orchestration. It does not replace the script-driven research pipeline; it wraps and assists it.

## Start the app

```bash
cd neuconn_app
pip install -r requirements.txt
python test_cli.py
streamlit run app.py
```

## First-run flow

1. Open the app.
2. Go to **Settings** if you need to confirm paths or config values.
3. Use **Dataset Overview** to scan the dataset.
4. Continue into QC or workflow-specific pages.

## Navigation overview

The sidebar has two levels:

1. **Category** (radio) — Data QC / fMRI Analysis / dMRI Analysis / Comparison / Pipeline Builder / Settings
2. **Page** (radio or selectbox) — depends on the selected category

### Roles

The categories you see depend on your account role **and** on what the
selected project exposes.

| Role | Categories |
|---|---|
| `admin` | everything the project exposes, plus Settings (and Pipeline Builder in Longevity) |
| `analyst` | Data Ingest, Data QC, and the analysis categories the project exposes; no Settings, no Pipeline Builder, no administrator-only overrides |
| `ra` | Data Ingest and Data QC only |

Only **Longevity** currently exposes analysis categories. Other projects show
Data Ingest and Data QC only, for every role, because no analysis
configuration exists for them. The dMRI Analysis and Comparison categories in
Longevity are placeholders today.

A non-administrator account may also carry the optional `identity_confirm`
capability (set by an administrator with
`python script/neuconn_users.py set-permissions --username <name> --permissions identity_confirm`).
It allows confirming a strong identity conflict in Data Ingest, updating a
subject's stored DICOM identity key, and committing with an explicit
confirmation checkbox and non-PHI override reason (audited in
`commit_overrides.jsonl`, `manifest.json`, and `auth.jsonl`) for duplicate
sessions, failed/unavailable T1 checks, or failed DICOM `data_checks`, without
granting Settings, user management, BIDS recovery, ingest-job
cancel/re-ingest/retry, committing despite unresolved identity cases, or any
other administrator-only action. The user must sign out and sign back in after
the change.

Two rules apply to that capability:

- **Role alone is not enough.** An `ra` or `analyst` account without the explicit
  `identity_confirm` grant cannot confirm a strong identity conflict or update a
  stored identity key.
- **The grant is re-checked at the moment of the change.** The account must still
  exist, be enabled, carry a valid role and still be assigned to the project; a
  revoked or disabled account is denied even from an already-open page.

Your signed-in session is refreshed from the accounts file each time the app
starts a page run. If your account was disabled, deleted or left without a valid
role in the meantime, the session is dropped, the change is recorded in the
audit log, and you are returned to the sign-in form.

### Persistent sign-in and session cookies

The sign-in form offers an opt-in **Keep me signed in** checkbox (unchecked by
default for shared workstations). When checked, NeuConn stores a short,
HMAC-SHA256-signed session cookie scoped to the app's accounts file — **never**
your password or raw password hash — so reloads, new tabs, and browser restarts
stay signed in for `auth.remember_days` (default `14`, maximum `90`; set to `0`
to disable persistent login).

- **Revocation:** clicking **Sign out** clears the cookie in the current
  browser and marks the active session logged out. Resetting a password,
  disabling or deleting an account, or removing/rotating the `session_secret`
  file next to `users.yaml` revokes existing cookies server-side on both
  restore and open-tab refreshes (including blocking project-switch cookie
  re-minting).
- **Security boundary:** Streamlit's WebSocket rerun model does not expose HTTP
  `Set-Cookie` headers to app code, so the cookie is written via same-origin
  JavaScript (`Path=/; SameSite=Lax`, plus `; Secure` over HTTPS). It cannot be
  marked `HttpOnly`; leave **Keep me signed in** unchecked on shared computers,
  and serve remote deployments behind HTTPS.

### Password and user account management

- **Self-service password change (all roles):** every signed-in user can expand
  **Change password** in the sidebar right above **Sign out**. Changing your
  password requires your current password (subject to the same lockout rules as
  sign-in), updates your account immediately, keeps your current browser signed
  in (without extending expiry), and signs out any other persistent browser
  sessions for your account.
- **Administrator account management (**Settings → Users**):** administrators
  can review the account directory (password hashes are never shown), reset any
  user's password (clearing lockout and ending their persistent browser
  sessions), edit display name, role, project assignments, optional permissions,
  disabled status, and login lockout, or create new accounts. All actions on
  this tab write immediately to the accounts file (no **Save Configuration**
  needed) and enforce fresh administrator verification, self-disable and
  self-demotion guards, and last-enabled-administrator protection.

Overriding a **duplicate session** (`identity_duplicate_session`, NMI ≥ 1.98
matching another session), a **failed or unavailable** T1 identity check
(`identity_t1_low` / `identity_t1_unavailable`; when T1 is missing/unavailable,
the key-update panel is not shown for anyone — authorized identity reviewers use
the commit-area T1-unavailable override instead), or failing DICOM `data_checks`
(for example, `PatientID` mismatch) is open to administrators **and** valid,
enabled accounts granted `identity_confirm`, with an explicit confirmation
checkbox and non-PHI reason. Detection is never weakened: duplicate-session and
low-NMI failures remain active. Plain RAs and analysts **without**
`identity_confirm`, disabled accounts, and stale-session demotions remain
strictly blocked on both UI and backend. Committing despite unresolved identity
cases (**Administrator override: commit despite unresolved identity cases**)
remains strictly administrator-only.

**Uncommit** is not an administrator-only action: a project-authorized `ra`,
`analyst` or `admin` may uncommit after the preview and typed confirmation. The
account and its project assignment are re-checked when the action is applied.

For the full analyst workflow, read
[`analyst-data-analysis.md`](analyst-data-analysis.md). For illustrated,
task-oriented procedures, use **fMRI Analysis → Preprocessing → 📖
Preprocessing Guide** or **fMRI Analysis → Subject-Level → 📖 Functional
Analysis Guide**. Each launcher opens a full-height guide in a separate browser
tab; the functional analysis guide covers both subject-level and group-level
work.

### Data QC category

| Page | Purpose |
|---|---|
| 📊 Dataset Overview | BIDS structure, modality breakdown, QC image cache |
| 📋 Subject Data | Group assignments, demographics, BIDS conflict detection |
| 🧠 Anatomical | T1w visual QC |
| 🎯 Functional | EPI visual QC |
| 🔗 Diffusion | DWI visual QC |
| 🗺️ Field Maps | Fieldmap visual QC |

### fMRI Analysis category

| Page | Purpose |
|---|---|
| 📊 fMRI Dashboard | At-a-glance preprocessing status per subject |
| fMRIPrep Submit | HPC submission and status monitoring; includes "Select incomplete" to auto-select unprocessed subjects |
| fMRIPrep QC Reports | Inline HTML viewer for fMRIPrep reports with dropdown + prev/next navigation |
| XCP-D Pipeline | FD gating, XCP-D runs, post-QC, per-subject status |
| XCP-D QC Reports | QC metrics table + inline HTML viewer for per-session XCP-D reports (FC / FC+GSR / EC tabs) |
| Preprocessing → 📖 Preprocessing Guide | Read-only launcher: opens the standalone functional preprocessing guide in a new browser tab |
| Subject Level → 📊 Local Measures Coverage | Read-only dashboard — ALFF / ReHo / fALFF coverage per subject/session (XCP-D outputs) |
| Subject Level → 📤 Submit Seed Connectivity | Submit seed-based maps; pipeline selector + atlas + seed multi-select; 8 connectivity measures |
| Subject Level → 📤 Submit Network Connectivity | Submit parcel × parcel relmat; pipeline selector + atlas + 8 measures |
| Subject Level → 📖 Functional Analysis Guide | Read-only launcher: opens the standalone functional analysis guide in a new browser tab. It is the **only** route to that guide and also covers group-level analysis |
| Group Level → 📤 Submit Group Stats | Submit group stats — **Voxel** kind (GRF/TFCE/FDR) or **Matrix** kind (paired_t_fdr/NBS/TF-NBS) |

## Subject Data page

**Data QC → 📋 Subject Data** shows and edits the project's `bids/participants.tsv`.

- The table is editable directly in the UI. Click **Save** to write changes back.
- Use the file uploader to replace or merge a tab-separated TSV from disk.
- Subjects present in the BIDS folder but missing from `bids/participants.tsv` are flagged as "unlabeled" — they are not auto-assigned a group.

## fMRI Preprocessing Dashboard

**fMRI Analysis → 📊 fMRI Dashboard** gives a one-line status per subject:

| Column | Meaning |
|---|---|
| fMRIPrep | Subject output found under `paths.fmriprep_dir` (`derivatives/preprocessing/fmriprep/`, legacy fallback `fmriprep/`): a root-level subject HTML report `sub-XXX.html`, a confounds file, or the subject directory |
| XCP-D FC | output directory found for FC (no GSR) pipeline |
| XCP-D FC+GSR | output directory found for FC+GSR pipeline |
| XCP-D EC | output directory found for EC pipeline |

Click **🔄 Rescan** to recheck the filesystem after adding new subjects or running preprocessing.

The **fMRIPrep QC Reports** page embeds each subject HTML report and inlines
local SVG/image assets from the report directory so figures load inside the
Streamlit viewer.

## Pipeline gates

The sidebar shows two independent gate summaries:

- **fMRI gates** — FD approval, XCP-D QC approval, Subject-level outputs
- **dMRI gates** — QSIPrep outputs, Tractography QC

Gates are green/amber/grey depending on what has been completed or approved.

## Prerequisites for the XCP-D pipeline

Before using **fMRI Analysis → XCP-D Pipeline**, you need:

| Item | Where it comes from | Notes |
|---|---|---|
| XCP-D Singularity image | `software.singularity_images.xcp_d` in the project YAML | Shown and editable in **Settings → Software / Images** |
| FreeSurfer license | `software.singularity_images.freesurfer_license` | Shown and editable in **Settings → Software / Images** |
| fMRIPrep derivatives | `paths.fmriprep_dir` → `derivatives/preprocessing/fmriprep/` | Must contain `dataset_description.json`; the dashboard falls back to the legacy project-root `fmriprep/` |
| Custom atlas datasets | `atlases/LongevitySchaefer200/`, `atlases/tian/` | Packaged as BIDS derivative datasets in **MNI152NLin6Asym** space |

> **Atlas space**: all project atlases (Schaefer 200/400 + Tian subcortex) use **MNI152NLin6Asym** (identical to FSL's `MNI152_T1_2mm`). Files are at `atlases/tian/Schaefer2018_*_Tian_Subcortex_S2_MNI152NLin6Asym_2mm.nii.gz`.

Never hardcode a host, port, user or path: every HPC value is read from the
project configuration (`neuconn_app/config/longevity_config.yaml` over
`neuconn_app/config/default_config.yaml`).

#### XCP-D built-in atlases

XCP-D v26+ ships **16 built-in atlases** that require no external downloads. These are pre-selected by default:

| Atlas | Parcels | Description |
|---|---|---|
| **4S156Parcels** – **4S1056Parcels** (10 atlases) | 156–1056 | Schaefer cortical + 56 subcortical (CIT168, thalamic, amygdala-hippocampus, cerebellar) |
| **Glasser** | 360 | Multi-modal cortical parcellation from HCP |
| **Gordon** | 333 | Laumann/Gordon cortical parcellation |
| **HCP** | — | HCP subcortical atlas |
| **Tian** | — | Melbourne Subcortex Atlas |
| **MIDB**, **MyersLabonte** | — | Community-contributed parcellations |

The recommended default set is **4S256Parcels, 4S456Parcels, Glasser, Gordon, Tian**. Custom project atlases (prefixed 🔧 in the UI) still require the `--datasets` flag and a local staging directory.

Open the **Atlas reference** expander in the XCP-D Runs tab to see the full catalog with descriptions. The atlas selector on the connectivity submit pages is discovered from the available catalog, so the list you see reflects what the selected pipeline actually produced.

For HPC runs, configure SSH host, **Port**, remote project root, and HPC Singularity image path in **Settings → HPC**.

The **Submit all incomplete** action submits FC, FC+GSR, and EC as independent
SLURM jobs. These three XCP-D variants all consume fMRIPrep derivatives directly
and do not need a dependency chain between them.

### SSH tunnel

The app connects **through an existing SSH tunnel**; it does not create or manage
one. Start the tunnel yourself in a terminal and leave it running:

```bash
ssh -L <local-port>:localhost:22 <user>@<login-host>
```

Then set **Host** and **Port** in **Settings → HPC Connection Settings** to the
local end of that tunnel — for example host `localhost` and the forwarded port
you chose. The values come from `hpc.host` / `hpc.port` in the project YAML, so
they are a Settings concern, not something to paste into a script.

### Modalities transferred to the cluster

The upload step transfers the modalities listed under `hpc.transfer.modalities`
in the project YAML. The fMRIPrep submit page **renders that configured list**, so
read it there rather than assuming a fixed set. If a modality you expect is
missing, that is a Settings change — ask an administrator.

## XCP-D pipeline workflow {#xcpd-pipeline}

The full pipeline is gated — each stage must be approved before the next unlocks.

```
fMRIPrep → fMRIPrep QC Reports → FD Inspection → [FD Gate] → XCP-D FC / FC+GSR / EC → Post-XCP-D QC → [QC Gate] → Subject Level → Group Level
```

Do not skip a stage. Reading the fMRIPrep QC reports is part of the chain: an
fMRIPrep failure that is not caught there becomes an XCP-D failure later. The FD
gate is the one gate the app enforces in code — until the thresholds are
approved, the XCP-D run panel does not render its run controls at all. The QC
gate unlocks the intended flow but does not stop the analysis pages from
dispatching, so treat it as a review obligation rather than a safety net.

### Step 1 — FD Inspection

Open **fMRI Analysis → XCP-D Pipeline → FD Inspection tab**.

- Click **Generate / Refresh FD Summary** to scan all confound TSV files.
- Review the mean-FD distribution, projected data-retention percentages, and the subject-exclusion preview.
- Set FC FD threshold, EC mean-FD threshold, and minimum scan time.
- Click **Approve thresholds** to unlock the XCP-D run panel.

### Step 2 — XCP-D Runs

Open **fMRI Analysis → XCP-D Pipeline → XCP-D Runs tab**.

Three pipelines are available; each has its own atlas selection (configured in Settings). The motion, bandpass and smoothing values are read from the project YAML (`xcpd.<pipeline>`):

| Pipeline | Nuisance strategy | Key feature |
|---|---|---|
| **FC (no GSR)** | `acompcor` (default) | Primary FC pipeline; no global signal removal; FD censoring at 0.3 mm, 0.01–0.08 Hz, 6 mm smoothing |
| **FC + GSR** | `36P` (default) | Comparison pipeline; includes global signal; same motion/bandpass/smoothing as FC |
| **Effective Connectivity** | `acompcor` | FD censoring at **0.5 mm**, wider bandpass 0.01–0.10 Hz, **no smoothing**, `censored` output |

**EC is not causal** and it is **not** a "no scrubbing" pipeline: it still
censors high-motion volumes, just at a looser threshold, and XCP-D writes
`censored` (not interpolated) timeseries. Describe it as a connectivity variant
with different denoising and bandpass settings — never as directional or causal
evidence.

#### Parallelism (SLURM Resources)

Open the **⚙️ SLURM Resources** expander (shared by all three pipelines) before submitting:

| Setting | Description | Default |
|---|---|---|
| `nprocs` | Parallel Nipype workers per job | 8 |
| `omp_nthreads` | OpenMP threads per worker | 1 |
| `Max concurrent jobs` | Max SLURM array tasks running simultaneously | 2 |
| Total CPUs | `nprocs × omp_nthreads` — must not exceed cluster QOS limit | ≤15 |

Increasing `nprocs` speeds up each subject at the cost of more CPU hours. Leave `omp_nthreads` at 1 unless your node has idle hyperthreads. Reduce `Max concurrent jobs` to 1 if you encounter memory pressure or resource contention (e.g., ALFF voxelwise computation in NIfTI mode is CPU-intensive).

#### Submitting pipelines

XCP-D pipelines run as **SLURM array jobs** — each subject is processed in its own array task with a dedicated work directory. This avoids Nipype work-directory contention between parallel tasks.

For each pipeline:

1. Select subjects and sessions.
   - Use **🎯 FC incomplete / FC+GSR incomplete / EC incomplete** buttons to auto-select only subjects that have not yet successfully completed that pipeline. Use **↩ Reset** to restore the full subject list.
2. Toggle **Run on HPC** if needed; use the **Upload fMRIPrep to HPC** expander if the derivatives are not yet on the cluster.
3. Click **▶ Start … XCP-D**. A SLURM array job ID (HPC) or PID (local) is shown.
4. Monitor progress with **🔄 Refresh status**. The progress bar shows `~N/total nodes estimated` (derived from Nipype processing steps across all array tasks).
5. After HPC completion, use **📥 Download XCP-D outputs from HPC** to rsync results locally; then use **🗑️ Clean up HPC files** to free remote disk space.

#### Removing all XCP-D outputs

At the bottom of the **XCP-D Runs** tab, click **🗑️ Remove all XCP-D outputs** to delete all local FC, FC+GSR, and EC output directories and reset pipeline state to `not_started`. This is useful when re-running with different atlases or parameters. A confirmation step prevents accidental deletion.

#### SLURM script format

Generated SLURM scripts use multiline formatting (one argument per line with `\` continuation) for readability. The script is structured as an array job with `#SBATCH --array=1-N%max_concurrent` where each task reads a subject ID from a subject-list file. Each task creates its own Nipype work directory (`work/xcpd/{pipeline}/sub-{SUBID}`) to prevent contention. Use the **🔍 Preview script with current settings** expander to review before submitting, or **📂 Last submitted script (read-only)** to inspect a prior submission.

Log files follow the naming pattern `xcpd_{pipeline}_{JOBID}_{TASKID}.{out|err}` (one per subject). During a run, `.out` files may be 0 bytes — the actual log content is written to the compute node's `/tmp` and copied to NFS by a `_cleanup()` trap on task exit. Completed tasks produce `.log` files alongside the `.out`/`.err` files. Use **📥 Fetch HPC log** to download all per-task logs for inspection.

#### Disk quota management

Each XCP-D pipeline produces a large work directory (`work/xcpd/{pipeline}/`) that holds Nipype intermediate files — roughly **10–15 GB per subject**, adding up to **400+ GB for 33 subjects**. Running all three pipelines together without cleaning up intermediate work directories can exceed a 1.5 TB home-directory quota, even though the pipelines can be submitted in parallel when quota allows.

**Recommended workflow to stay within quota:**

1. Submit FC; wait for completion.
2. Download FC outputs (**📥 Download XCP-D outputs from HPC**).
3. Clean up FC HPC files (**🗑️ Clean up HPC files**) — this removes the FC output dir, work dir, and logs.
4. Submit FC+GSR; wait for completion.
5. Download FC+GSR outputs; clean up HPC.
6. Submit EC; wait for completion.
7. Download EC outputs; clean up HPC.

> **Warning:** Running FC, FC+GSR, and EC concurrently without cleaning up between them can accumulate 1–2 TB of work-directory data. If the NFS quota is exceeded (`EDQUOT`), file creation may succeed silently while data writes produce 0-byte files — check output file sizes rather than just file existence. Use `lfs quota` or `quota -s` on the login node to monitor your usage.

The **🗑️ Clean up HPC files** button removes the output directory, work directory, SLURM script, and log files for the selected pipeline. Always download first; cleanup is irreversible.

#### Pipeline status values

| Status | Meaning |
|---|---|
| `not_started` | No run has been submitted |
| `queued` | SLURM job submitted; waiting in queue or on a SLURM dependency |
| `running` | SLURM job is actively executing on a compute node |
| `completed` | All subjects finished successfully |
| `failed` | Job exited with an error or dependency was never satisfied |
| `cancelled` | User cancelled the queued job |

When a pipeline is **queued** (e.g. FC+GSR waiting for FC to finish), the panel shows `⏳ Queued — SLURM job N — DEPENDENCY` and a **🚫 Cancel queued job** button. Cancelling also cascades to any downstream pipelines that depend on it.

> **Re-run safety**: if a pipeline is already completed and the QC gate has been approved, re-running automatically invalidates the QC approval and you must re-review QC.

### Monitoring per-subject completion

Expand **📋 Subject Completion Status** (below the three run panels) to see which subjects have finished for each pipeline. The status is read from a `status` sentinel file written inside each subject's output directory when the run completes, with a fallback to HTML report detection.

Click **Rescan** inside the expander to refresh after a run finishes.

### Step 3 — Post-XCP-D QC

Open **fMRI Analysis → XCP-D Pipeline → Post-XCP-D QC tab**.

- Three columns show QC report counts for FC, FC+GSR, and EC.
- The **FC Motion / Censoring Summary** table shows `n_censored` and `pct_retained` per subject.
- The **EC Exclusion Preview** lists subjects above the mean-FD threshold approved in Step 1.
- Click **Approve and Proceed** to unlock subject-level and group-level analysis.

### Step 4 — Subject Level

After QC approval, open **fMRI Analysis → Subject Level**.

- **Local Measures Coverage**: read-only dashboard — shows ALFF, fALFF, and ReHo coverage (from XCP-D outputs) per subject/session. No jobs are submitted here.
- **Seed Connectivity**: select pipeline (fc/fc_gsr/ec), atlas, seed(s), and measures; click **Submit** to run `compute_seed_connectivity_xcpd.py`.
- **Network Connectivity**: select pipeline, atlas, and measures; submits `compute_network_connectivity_xcpd.py`.

## Where the app keeps state

| Path | Contents |
|---|---|
| `~/neuconn_projects/<project>.yaml` | User/project config and path overrides |
| `<bids parent>/derivatives/qc/qc_status.json` | QC decisions (pass/fail per scan; legacy fallback: `<bids parent>/qc_status.json`) |
| `<bids parent>/.neuconn/xcpd_pipeline_state.json` | Pipeline step statuses, gate approvals, run metadata |
| `<bids parent>/.neuconn/connectivity_workflow_state.json` | Connectivity submission state (job IDs, status, parameters) |
| `sibling bids_excluded/` | Excluded scans (original structure preserved) |
| `<bids>/derivatives/qc_images/` | QC image cache |
| `derivatives/preprocessing/fmriprep/` | fMRIPrep outputs (`paths.fmriprep_dir`; legacy fallback `fmriprep/`) |
| `derivatives/preprocessing/xcpd/fc/` | XCP-D FC (no GSR) outputs |
| `derivatives/preprocessing/xcpd/fc_gsr/` | XCP-D FC+GSR outputs |
| `derivatives/preprocessing/xcpd/ec/` | XCP-D EC outputs |
| `derivatives/preprocessing/qsiprep/` | QSIPrep outputs (future) |
| `derivatives/pipeline_runs/` | SLURM scripts, run manifests, and log references |
| `derivatives/connectivity/<pipeline>/sub-*/ses-*/seed/<seed-id>/` | Seed connectivity outputs |
| `derivatives/connectivity/<pipeline>/sub-*/ses-*/network/atlas-<atlas>/` | Network connectivity outputs |

Every path above is derived from the project configuration. Do not hardcode one in
a script or notebook. For the analysis-stage details see
[`connectivity-analysis.md`](connectivity-analysis.md) and
[`analyst-data-analysis.md`](analyst-data-analysis.md).

## What the smoke test covers

`python test_cli.py` checks:

- config loading
- BIDS scanning
- acquisition-parameter detection

## When to use the app

- interactive QC review
- XCP-D pipeline gating and monitoring
- config-driven project setup
- monitoring cache and dataset state

## When to stay in the shell

- batch fMRIPrep preprocessing (`script/batch_fmriprep.sh`)
- master connectivity runs (`script/master_full_connectivity_workflow.sh`)
- one-off script execution with explicit flags
