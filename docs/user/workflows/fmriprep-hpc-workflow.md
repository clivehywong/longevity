# fMRIPrep HPC Workflow

fMRIPrep runs on the cluster and its outputs are downloaded back to the project.
There are two entry points: the batch script `script/batch_fmriprep.sh` and the
**fMRI Analysis → fMRIPrep Submit** page in the NeuConn app. Both upload, submit,
wait, download and clean up.

## Where the paths come from

Nothing in this workflow is hardcoded. Every host, port, remote path and image
comes from the project configuration (`neuconn_app/config/longevity_config.yaml`
over `neuconn_app/config/default_config.yaml`):

| Value | Config key |
|---|---|
| Local BIDS | `paths.bids_dir` |
| Local fMRIPrep output | `paths.fmriprep_dir` (legacy fallback `paths.legacy_fmriprep_dir`) |
| HPC host / port / user | `hpc.host` / `hpc.port` / `hpc.user` |
| Remote project base | `hpc.remote_paths.base` |
| Remote fMRIPrep output | `hpc.remote_paths.fmriprep` |
| Remote work directory | `hpc.remote_paths.work` |
| fMRIPrep image | `software.singularity_images.fmriprep` |
| SLURM account / partition | `hpc.slurm.account` / `hpc.slurm.partition` |
| Modalities to transfer | `hpc.transfer.modalities` |

The app **renders the configured modality list** on the submit page; read it there
instead of assuming a fixed set. If a value is wrong, that is a **Settings**
change — ask an administrator. Never hardcode a host, user or path in a script or
notebook.

### SSH tunnel

The app connects **through an SSH tunnel you already have open**; it does not
create or manage one. Start the tunnel in a terminal and leave it running, then
point **Settings → HPC Connection Settings** at its local end (host and forwarded
port). Use **Test HPC Connection** on the submit page to confirm it works.

## Step-by-step

### Step 1: Confirm path assumptions

Read `script/batch_fmriprep.sh` before first use and check it against the config
keys above. If the script and the configuration disagree, fix the configuration
through Settings rather than patching one call site.

### Step 2: Run the batch workflow

```bash
bash script/batch_fmriprep.sh
```

This processes the configured subject list in batches and performs upload, submit, wait, download, and cleanup.

### Step 3: Monitor status

```bash
bash script/batch_fmriprep.sh status
```

### Step 4: Resume or control a specific batch

```bash
bash script/batch_fmriprep.sh 2
bash script/batch_fmriprep.sh upload 1
bash script/batch_fmriprep.sh submit 1
bash script/batch_fmriprep.sh download 1
bash script/batch_fmriprep.sh cleanup 1
```

## What the script downloads

- subject-level fMRIPrep derivatives
- subject HTML reports
- dataset-level logs

It explicitly excludes `*_space-fsnative_*` files during download to reduce storage use.

## NeuConn app submission (alternative to script)

The **fMRI Analysis → fMRIPrep Submit** page provides an HPC submission UI:

1. Open the page and expand **Test HPC Connection** to confirm the SSH tunnel is working.
2. Under **Subject Selection**, choose a session filter and a selection method:
   - **Select all** — all available subjects (optionally excluding already-processed ones)
   - **Select incomplete** — auto-selects subjects present in BIDS that do NOT yet have fMRIPrep output (useful for catching new subjects after partial runs)
   - **Select specific subjects** — manual pick from a multiselect
   - **Select range** — numeric ID range
3. Set **Batch size** and proceed to **Upload & Submit**.
4. Monitor the job in the **Monitor** tab, and download results in **Download & Cleanup**.

## After preprocessing

fMRIPrep is the **first** stage of a gated chain. Do not jump straight to
connectivity:

```
fMRIPrep → fMRIPrep QC Reports → FD Inspection → [FD Gate] → XCP-D → Post-XCP-D QC → [QC Gate] → connectivity
```

Read the per-subject fMRIPrep QC reports before moving on, then continue with
[`neuconn-app.md`](neuconn-app.md) for the gated XCP-D workflow and
[`connectivity-analysis.md`](connectivity-analysis.md) for the analysis stage.

## Things to watch

- Remote cleanup is part of the normal workflow, not an exceptional step, and it
  is **irreversible** — download before you clean up.
- If you change path handling, update connected scripts together rather than patching one call site.
- The subject list is hardcoded in the batch script, so check it before starting a new run.
- An XCP-D run cannot start until the FD gate is approved; that block is enforced
  by the app. The other stages are review obligations, not hard blocks — do not
  treat a missing review as if it were impossible to bypass.
