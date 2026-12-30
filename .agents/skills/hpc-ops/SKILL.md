---
name: hpc-ops
description: Use when working with the EduHK HPC cluster for this project — SSH tunnel access (localhost:2222), SLURM job submission, Singularity images, rsync transfers, partitions (shared_cpu, shared_gpu_l40, shared_gpu_h20), account/group ps_clivewong, or fMRIPrep/XCP-D/QSIPrep/QSIRecon/FastSurfer HPC operations.
---

# HPC Operations — Longevity Project

Read `hpc.user`, `hpc.host`, `hpc.port`, and `hpc.remote_paths.base` from `neuconn_app/config/longevity_config.yaml` (single source of truth per `AGENTS.md §3`). For the current resource-planning library and policy, see `docs/developer/hpc-resource-policy.md`.

## Access (ALWAYS via tunnel — rate limits on direct login)

```bash
ssh -p 2222 -o BatchMode=yes <hpc.user>@localhost '<cmd>'
rsync -az -e 'ssh -p 2222' <src> <hpc.user>@localhost:<dest>
```

- NEVER connect to `hpclogin1` directly; the persistent tunnel at `localhost:2222` is the only path (a workspace `PreToolUse` hook enforces this).
- Batch rsync transfers; avoid many small transfers.

## Cluster facts (verified 2026-08-17)

- Partitions: `shared_cpu` (3 nodes), `shared_gpu_l40` (2 nodes, 8×L40), `shared_gpu_h20` (1 node, 8×H20).
- SLURM account: `ps_clivewong` — every sbatch script MUST have `#SBATCH --account=ps_clivewong`.
- No interactive `srun` on `shared_cpu` ("Interactive jobs are not allowed") — use `sbatch`.
- **Software = Environment Modules on COMPUTE nodes only** (nothing on login node `PATH`).
  Every SLURM script must start with:
  ```bash
  source /etc/profile 2>/dev/null   # enables `module`
  module load singularity           # singularity-ce 4.3.0
  ```
  Available modules (2026-08-17): `singularity/4.3.0`, `matlab/25.2.0`, `fsl/6.0.7`,
  `cuda/12.6`, `python/3.10–3.13`, `R/4.3–4.4`, `anaconda/25.1.1`.
  (`/usr/local/bin/run-singularity` is a broken wrapper — do NOT use it.
  Image builds (`singularity build docker://...`) must run as `sbatch` jobs.)
- `/tmp` is NOT shared between login and compute nodes — write job outputs under `$HOME`.
- MATLAB for DCM: `module load matlab/25.2.0`; SPM still needs install to user dir.
- Remote project base: `<hpc.remote_paths.base>` (setgid, group `ps_clivewong`; see `neuconn_app/config/longevity_config.yaml`).
- Images in `~/software/`: `fmriprep-25.2.5.simg`, `xcp-d-26.0.2.sif`,
  `qsiprep-1.1.1.sif`, `qsirecon-1.2.0.sif`, `fmripost-aroma.sif`,
  `fastsurfer-cu128-v2.5.4.sif` (build job 22637, 2026-08-17).
- Login node has internet, but NO singularity — image pulls must be `sbatch` jobs.

## File/group discipline (`ps_clivewong`)

- The group `ps_clivewong` exists ONLY on the HPC (local machine has no such group).
- Every SLURM script starts with:
  ```bash
  #SBATCH --account=ps_clivewong
  umask 002
  ```
- After transfers/downloads:
  ```bash
  ssh -p 2222 <hpc.user>@localhost 'chgrp -R ps_clivewong <dir> && chmod -R g+rws <dir>'
  ```
- New remote dirs: create under `<hpc.remote_paths.base>` (already setgid).

## SLURM templates

- fMRIPrep / XCP-D / QSIPrep / QSIRecon (CPU):
  `--partition=shared_cpu --cpus-per-task=8 --mem=32G --time=24:00:00` (QSIPrep/QSIRecon `36:00:00`).
- FastSurfer (GPU):
  `--partition=shared_gpu_l40 --gres=gpu:1 --cpus-per-task=8 --mem=32G --time=04:00:00`.

## Sequencing constraints (from plan 260815)

- QSIPrep is independent of FastSurfer — run in parallel.
- QSIRecon (`ACT-hsvs`) requires FastSurfer segmentation — QSIRecon waits for BOTH.
- Pilot 2 subjects end-to-end + QC gate BEFORE any batch.
- Verify eddy/SDC (TOPUP b0PA PEPOLAR) outputs on the pilot first.
