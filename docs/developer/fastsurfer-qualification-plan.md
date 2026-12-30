# FastSurfer 2.6.1 ACT-HSVS and QSIRecon 26.0.1 Qualification Plan

> **Migrated from OpenChamber Project Knowledge on 2026-12-30.**
>
> **Current Status Snapshot (2026-12-30):**
> - PRs #13–#19 are merged on `origin/main` (`224eedf`) and CI is green.
> - **Gate 1** (live exact-main deployment), **Gate 2a** (read-only HPC verification), **Gate 2b** (compute probes), **Gate 3** (pilot T1 prep), and **Gate 4 `smoke03` automated QC** (`act_hsvs_ready=True`) have passed.
> - **Gate 4 is currently paused at human anatomical QC sign-off** for `smoke03` (`ANATOMY_REVIEW_HOLD.json`). Five rendered figures and `QC_REVIEW_NOTES.md` are preserved outside the repository under local `/tmp/opencode/gate4-smoke03-anatomical-qc-20261225/`.
> - **Do NOT record CUDA/CPU capability evidence or advance to Gates 5–8** until explicit human anatomical acceptance is recorded.
> - Note: In the live checkout, `neuconn_app/config/longevity_config.yaml` still carries a local uncommitted deletion of the `hpc.fastsurfer` block (causing 2 FastSurfer unit-test failures locally until restored from `origin/main`; runtime currently falls back to `default_config.yaml`).

## Context and non-negotiable boundaries

- Code complete on `origin/main`: `fb0d02fbc0fbeb546af76758aef1bba77a88e269` (PRs #13, #14, #15, #16 merged; main CI run 51490542981 SUCCESS).
- Live app (last verified read-only on 2026-12-24): PID 2995447 on port 8501, command `<conda_python> -m streamlit run app.py --server.headless=true --server.port=8501 --server.fileWatcherType=none`, cwd `<repo_root>/neuconn_app`. Uploader PID 4081960 on port 8502, cwd `<repo_root>` — never restart, signal, or alter it.
- **Every gate below has its own separate explicit user approval before execution.** Approving one step never implies approval of another (read-only HPC approval, compute probe job approval, image build/pull job approval, smoke job approval, live restart approval, pilot batch approval, and production wave approval are all distinct).
- Never use `run.sh`. Never modify raw BIDS or `bids_excluded`. Never overwrite legacy 2.5.4 SIF (`fastsurfer-cu128-v2.5.4.sif`), legacy QSIRecon SIF (`qsirecon-1.2.0.sif`), legacy FastSurfer outputs, or Longevity-442 / XCP-D frozen products. New outputs use version / stream / session_hash / attempt_id roots only.
- Adaptive rules: SLURM placement across all verified eligible nodes/pools (no `--nodelist`, no job arrays), GPU `--seg_only` separated from CPU `--surf_only` sharing upstream attempt `--sd`/`--sid` so GPUs release after segmentation. Caps = `min(configured workload cap, verified account/QOS/group/array caps)`. No auto-retry, no failed-GPU CPU rerun, no discovery-failure CPU fallback. Initial GPU pool is L40 only; H20 only after its own smoke passes.
- Image pin target: `deepmi/fastsurfer:cu126-v2.6.1`, release commit `6fa0b02`, registry index `sha256:d0a8afc6bd7f1156411836b6b1aa34f48ea22dfba695f783846ee748bda502ef`, linux/amd64 manifest `sha256:00c6f6e126f203f9d9e6b254a96634c7d2dd7f62bc54a4cec2a6b6ae2063f917`. Registry digests are never a SIF hash and never capability evidence.
- Capability flags required by stage 1 DAG (`fastsurfer_slurm.py`): `cuda` record needs `need_nv=True, need_surfaces=False`; `cpu` record needs `need_nv=False, need_surfaces=True`. Real `intent="execute"` refuses `synthetic` evidence.
- Legacy `FASTSURFER_DEVICE_SUPPORT` stays `{"2.5.4"}` (the adaptive path reads `recorded` capability evidence in project state, not the legacy table). Legacy `hpc.slurm.fastsurfer_*` and top-level `fastsurfer:` keys stay unmodified and unread by adaptive code.
- Custom voxel calibration remains `NOT CALIBRATED`; no real-cohort custom inference. Longevity-442 confirmatory and XCP-D defaults unchanged. Anatomical file-existence checks are screening, not human anatomy review.

## Steps

- [ ] **Gate 1 — Live exact-main deployment to `fb0d02f` (local only; LIVE-INTEGRATION and RESTART approval required)**
  - Create a fresh verified rollback archive before touching live checkout (prior archives `/tmp/opencode/live-rollback-main-20261223/` remain untouched). Record current live HEAD/ref, dirty/untracked inventory, PID 2995447 cmdline + cwd, uploader PID 4081960 start time, config file hashes, and `.neuconn` state hashes.
  - Deploy exact commit `fb0d02fbc0fbeb546af76758aef1bba77a88e269` on an explicit deploy ref preserving `.neuconn`, operational logs, local configuration hashes, exclusions, and all prior archives. Never run `run.sh`.
  - Restart only approved app PID 2995447 with its exact command and cwd. Confirm uploader PID 4081960 stays untouched and healthy on 8502 and app healthy on 8501.
  - Non-destructive verification: health endpoint, admin/analyst non-submitting smoke, open all six FastSurfer pages (`🔗 dMRI Analysis` → `🔧 Preprocessing`) and confirm zero `stException` and that real execute gates fail closed while no recorded 2.6.1 capability evidence exists. No HPC connection and no job submission from live smoke.
  - Rollback path ready: restore prior exact commit/ref and restart only the same Streamlit process if health or page smoke fails.

- [ ] **Gate 2 — Read-only HPC verification, then separately approved compute-environment probe jobs**
  - **2a Pure login-node read-only checks (read-only HPC approval required; zero remote writes, zero sbatch, tunnel from config `localhost:2222` never direct login):**
    - Run `discover_inventory` / fixed read-only queries (`sinfo`, `squeue`, `sacctmgr`, plus read-only `scontrol show partition/node` where needed) to capture QOS/account/group `MaxJobsPU`, `MaxSubmitJobsPU`, `GrpTRES`, partition `MaxTime` against seg `02:00:00` and surf `08:00:00` requests, allowed/CPU/GPU partition names, and exact GRES types for `pool_gres` requests (never derive `--gres` from `sinfo` offering).
    - Verify remote paths and permissions: expanded `hpc.remote_paths.base` (`<hpc.remote_paths.base>`) setgid group `ps_clivewong`, work root, FastSurfer output root, software SIF target directory space/writability for NEW file names, quota/`df` headroom, and FreeSurfer license readability (`test -r` only — never read or log license content).
    - Read-only QSIPrep 1.1.1 coverage check on remote BIDS/QSIPrep roots for candidate pilot subjects (034, 052, 049) and any downstream ACT-HSVS prerequisites (BIDS layout, dwi/anat derivatives presence and version directory layout). Never assume 1.1.1 layout from local placeholders.
    - Local read-only ledger and exclusion audit on the live project: `identity_ledger.verify_ledger` must be True; read current cases/decisions and `bids_excluded` (directory rules + T1 manifest) for candidates 034, 052, 049, plus sentinels 063 (legacy 063/ses-01 incomplete), 112/ses-02, 072/ses-02 and known flagged subjects from ledger (derive flags from ledger, never hardcode approvals). Enumerate local T1 runs per candidate session (multi-run vs single-run; any T1 moved to `bids_excluded` excluded by default).
  - **2b Tiny compute-environment probe jobs (SEPARATE compute `sbatch` approval required — two small short jobs: one `shared_cpu` CPU probe and one `shared_gpu_l40` L40 GPU probe with verified `--gres`):**
    - Verify on actual compute nodes: `command -v python3` and version (stage scripts exit 91 before tool run if absent — login node Python 3.12.3 is only a proxy), guarded `/etc/profile.d/modules.sh` + `type module`, `module load singularity` (per `hpc.resources.modules.container`) and `module load fsl/6.0.7` (`flirt -version`, `fslmerge`, `fslmaths`), `module load cuda` on L40, `nvidia-smi --query-gpu=name --format=csv,noheader` exact GPU model string(s) and driver version compatibility with `cu126`, and confirm job outputs never rely on compute-local `/tmp`.
    - Persist verified node model mappings and `pool_gres` (with real probe evidence) via `record_pool_inventory` for L40 and CPU pools with `PoolCapability.verified == True`; leave H20 unverified/disabled at this point. Apply `strict_pool_time_limits=False` exclusion with recorded reasons if any pool time limit is too small.

- [ ] **Gate 3 — Identity-cleared pilot T1 preparation on approved candidates (SEPARATE source-upload and T1-prep-job approvals; CPU track parallel with Gate 4 image build)**
  - Confirm each selected pilot session is eligible under current ledger rules immediately before approval:
    - Clean approved sessions: standard geometry + identity approvals.
    - `review_required` / single-session / session-excluded cases: only with an explicit `pilot_include` approval carrying its own approval id and a reason (≥10 characters) from a fresh authorized account. Rejected, unknown, or conflicting identities and case variants of rejected are NEVER overridable.
    - Sessions with a T1 run moved to `bids_excluded` stay excluded by default (so excluded runs are never silently averaged away). If one run remains and operator explicitly pilot-includes it, a separate `single_run_exception` approval (approval id + reason) is also required. Strong identity conflict requires fresh `can_confirm_identity` account.
  - Record `geometry_input` and `identity_input` approvals (and any required `pilot_include` / `single_run_exception`) via Upload & T1 Prep page or `fastsurfer_approvals` (idempotent identical approvals reuse existing ids). Re-verify currency with `require_current_input_approvals`.
  - Upload selected local source runs via `upload_t1_sources` into `<work>/fastsurfer/t1prep/<inventory_hash>/source_bids` (protected remote BIDS root passed so remote BIDS can never be written; existing identical remote files skipped, hash conflicts refused without overwrite; 512 MiB preflight cap). Verify remote SHA-256 before prep.
  - Build plans with `ui.build_approved_t1_plan` (binds current `geometry_approval_id` / `identity_approval_id` and single-run exception) and submit T1 prep SLURM CPU jobs on `shared_cpu` (`fsl/6.0.7`) under separate prep-job approval:
    - Multi-run: `flirt -dof 6` each non-reference run to first run (`runs[0]`, run index 0), `fslmerge -t` concatenating aligned runs then reference, `fslmaths -Tmean -odt float` into `.fastsurfer_t1_prep` under the isolated work-copy BIDS root. `sha256sum -c` runs before `flirt`; script holds `.prep.lock` with owner token and trap release and writes `PREP_COMPLETE` only on success.
    - Single-run approved exception: byte-copy with SHA equality check (`single_run_copy`).
  - Handle uncertain prep submissions strictly: `uncertain` blocks resubmission; reconcile via widened `sacct` window; `proven_absent` void only with admin + approval id (and UI reason); retry only under a NEW `prep_attempt_id` and new approval.
  - Run `collect_and_verify_t1_evidence` (SLURM COMPLETED + `.prep.lock` absent + `PREP_COMPLETE` + `flirt -version` + fresh remote `sha256sum` cross-checked against `output.sha256`) and save the verified T1 bundle. Loading the bundle re-hashes local source runs; confirm every planned session loads cleanly.

- [ ] **Gate 4 — FastSurfer 2.6.1 image pull/build by digest and L40/CPU capability qualification (SEPARATE image-build-job and smoke-job approvals)**
  - Run image pull/build as an `sbatch` job (never on login node — login has no singularity; load configured container module) for `docker://deepmi/fastsurfer:cu126-v2.6.1` pinned by linux/amd64 manifest digest `sha256:00c6f6e1…` into a NEW SIF path (never overwrite `fastsurfer-cu128-v2.5.4.sif` or any existing SIF).
  - Compute actual SIF file `sha256sum` on remote and record image target (`record_image_target` — refuses SIF hash equal to either registry digest). Persist raw pull/build job id, logs, and digest resolution output.
  - **Chicken-and-egg boundary:** `submit_approved_action` and `intent="execute"` DAGs intentionally refuse until `recorded` capability evidence exists. Qualification smoke scripts are therefore rendered in memory from an `intent="plan"` DAG via `render_action_script` (renderer-owned flags verified identical to execute scripts; plan evidence used only in memory and NEVER written into `capability_evidence.json`) and submitted through explicitly approved one-off qualification `sbatch` commands recorded with job ids and script SHA-256. Production submission later always uses `submit_approved_action`.
  - Run L40 segmentation smoke using the first ledger-approved pilot's verified T1 average into a new smoke attempt root:
    - Flags: `--seg_only --t1 <prep avg> --device cuda` + `--nv` (per `supports_nv` target check) + `--fs_license` + shared `--sd`/`--sid`, L40 partition and verified `--gres` request, account/group/umask/modules from config, no `--nodelist`.
    - Verify exit 0, node GPU model string matches verified pool model list, FastSurfer version output = `2.6.1`, stage manifest written and passing `verify_manifest_document` with `manifest_expected_fields`, seg intermediate files present, and compute guards (exit 91 python3, exit 92 writer) passed.
  - Run CPU surface smoke on verified CPU pool on the SAME SIF and same upstream `--sd`/`--sid` after verifying the seg manifest:
    - Flags: `--surf_only --device cpu --fs_license` (no `--t1`), sharing seg `--sd`/`--sid`.
    - Verify exit 0, surf manifest verified, and cross-check the real 2.6.1 subject tree against `SEG_INTERMEDIATE_FILES` and `HSVS_FINAL_FILES` in `fastsurfer_qc.py` (documentation-derived defaults not yet checked against a real 2.6.1 tree). If actual names differ, STOP and fix via a reviewed PR before proceeding. Confirm `evaluate_fastsurfer_qc` status != `fail` and `act_hsvs_ready` True (review-range flags documented for human review).
  - Perform human anatomical sanity review of smoke/pilot-1 segmentations and surfaces (human review is separate from file checks) and preserve the raw smoke evidence bundle (job scripts, SHA-256 of scripts, logs, manifests, `nvidia-smi` outputs, `flirt`/FS version outputs, QC summary) with its SHA-256 digest as `verification_evidence_hash`.
  - Only after all above pass, an admin records two `recorded` `ImageCapabilityEvidence` entries via Processing UI / `record_capability_evidence`:
    - `device="cuda"`: `supports_nv=True`, `surfaces_supported=True` (satisfies `need_surfaces=False` and `need_nv=True`), `image_version="2.6.1"`, actual `sif_sha256`, `image_sha256` matching `pin.image_sha256` (page hint is exact).
    - `device="cpu"`: `surfaces_supported=True`, `supports_nv=False` acceptable (`need_nv=False` for surf), `image_version="2.6.1"`, same `sif_sha256`, same `image_sha256`.
    - Both `evidence_kind="recorded"` with admin account and reason ≥10. Verify `build_run_dag(..., intent="execute")` succeeds on this evidence before Gate 6. Leave legacy `FASTSURFER_DEVICE_SUPPORT` untouched.

- [ ] **Gate 5 — Optional H20 separate capability smoke (SEPARATE H20 smoke approval; H20 excluded from pools until passed)**
  - Skip by default unless H20 expansion is explicitly requested. L40 + CPU pools are sufficient for initial adaptive production.
  - If approved: run H20 GPU `--seg_only` smoke on `shared_gpu_h20` with verified H20 `nvidia-smi` model strings and driver compatibility with `cu126` proven on an H20 node, reusing smoke seg script renderer and manifest verification (fresh smoke root). Record H20 `PoolCapability` as verified only after pass and update `pool_gres` from H20 evidence; never use `--nodelist` to force H20 nodes.

- [ ] **Gate 6 — Full identity-cleared pilot fan-out (034, 052, 049 as approved by ledger) and verified download / pilot acceptance (SEPARATE pilot batch/job approvals)**
  - Build pilot spec from the verified T1 bundle and current verified pools with real `recorded` capability evidence (`build_run_spec` + `create_run`); roster is fixed for this `spec_hash` (adding sessions later requires a NEW spec and run state). Capture read-only pre-run task `output_root` listing before any submission (`create_run` does this); confirm no unprotected root collision (colliding tasks require new attempt ids, never overwrite).
  - Adaptive pilot submission on L40 (and H20 only if Gate 5 passed) for `seg` and verified CPU pools for `surf`:
    - Preview scheduler decisions on fresh read-only snapshots; submit only actions matching `plan_submissions` exactly via `submit_approved_action` (internally builds `intent="execute"` DAG and re-checks current input approvals currency and cleaning flag).
    - `surf` actions unlock only after their declared upstream `seg` attempt is `completed` with `manifest_verified=True` (surf `--sd` bound to that upstream attempt's `subjects_root`).
    - Poll via `poll_run` / `merge_observations_only` (`actions=()`) only — never pass unexecuted recommended actions to `apply_decision` (prevents orphan `planned` blocks).
    - Zero auto-retry: `uncertain` → windowed reconcile first; `proven_absent` void requires admin + approval + reason + verified zero-match window; retry only via `register_retry_attempt` with new attempt id + approval id. No failed-GPU CPU rerun.
  - Pilot acceptance and download gate:
    - Every pilot session has verified seg and surf manifests, `act_hsvs_ready` True, QC status not `fail`, and human anatomical QC sign-off recorded in audit/approval notes (out-of-range CortexVol/MeanThickness review flags inspected by human, never auto-excluded).
    - Download via `download_task_outputs` (`rsync -R` preserving nested paths and config port, remote-computed SHA map, local re-hash of subject files and separate `stage_logs/`, local BIDS targets refused) into new local roots; verify `DOWNLOAD_VERIFIED.json` present and hashes match.
    - Recorded comparisons with legacy 2.5.4 outputs only where input T1 provenance and identity match (note legacy 063/ses-01 incomplete, nonuniform legacy input provenance, and identity-flagged subjects — screening facts only; sentinels 063, 112/ses-02, 072/ses-02 reviewed only after input-rule verification, never folded into confirmatory sets silently).
  - Optional staging cleanup only after verified download and explicit admin `CLEANUP <cleanup_id>` approval: fresh `cleanup_id`, matching `preview_cleanup` (admin-only) before `execute_cleanup`. Only run staging or per-session `.fastsurfer_t1_prep` removable; never BIDS, subjects roots, output_root, or local downloads. Only clean a session's T1 prep when no further attempts need it (otherwise re-run T1 prep later).

- [ ] **Gate 7 — QSIRecon 26.0.1 ACT-HSVS qualification (`QSI-26.0.1` todo; SEPARATE image-job and smoke-job approvals)**
  - Pull/build QSIRecon `26.0.1` by verified digest into a NEW SIF path via `sbatch` (never overwrite `qsirecon-1.2.0.sif`, which is known to contain `1.2.1.dev0…` drift). Record actual `--version` output inside container (must be 26.0.1) and SIF SHA-256 and registry digest; never use the legacy 1.2.0 image for the 26.0.1 qualification claim.
  - Run native `ACT-hsvs` smoke on human-approved pilot FastSurfer HSVS + verified QSIPrep 1.1.1 outputs into a new QSIRecon version/attempt root (never in-place, never overwriting existing connectomes):
    - Resolved FreeSurfer/HSVS input paths and transforms confirmed; record registration transforms and Dice overlap metrics with recorded pass thresholds.
    - 5TT checks: five tissue maps present, non-negative, voxelwise sum within recorded tolerance of 1 (after minor-intensity policy check).
    - MIF/NIfTI grid equality check (explicitly verify absence of QSIRecon issue #399 grid mismatch on exact grids/strides/header fields).
    - Native label/node count and naming recorded; raw command lines, version/digest, and outputs archived for audit.
  - Keep cohort-atlas `LongevitySchaefer400TianCer` mapping explicitly separate from native ACT-HSVS pass: 442/Sym32 TSV and node naming remain unverified (`QSI-PIN` findings), and `KING-LICENCE` (King 2019 CC BY vs CC BY-ND) plus `ATLAS-PACKS` relocation/revalidation remain open with 1.0.0 packs local-only. Do not run or claim `LongevitySchaefer400TianCer` compatibility until those licensing/sidecar/TSV gates are separately resolved and smoke-tested. Any alternative atlas or native-label connectome scope requires its own explicit user decision.
  - Record scoped outcome in `QSI-26.0.1` todo with exact version, digests, pilot subject/session scope, and evidence paths; no generalization beyond tested scope.

- [ ] **Gate 8 — Adaptive production waves (SEPARATE wave-by-wave production approval)**
  - Preconditions all met: Gates 1–4 passed, Gate 6 pilot acceptance and human anatomy review signed off, Gate 7 native ACT-HSVS smoke (and chosen atlas track, if any) passed with no #399 grid mismatch. Confirmatory Longevity-442 / XCP-D scopes stay frozen; custom voxel remains `NOT CALIBRATED` and disabled for real-cohort inference.
  - Before each wave: fresh read-only pool and limit refresh (`discover_inventory` with verified node models and verified `pool_gres` — SLURM placement, never `--nodelist`, never arrays) so account/QOS/group caps and external occupancy reflect current cluster load. Initial GPU pool L40 (H20 included only if Gate 5 passed); verified CPU pools for surfaces.
  - Fixed-roster specs only: build spec/run for the explicitly approved roster (per-session roots keyed by `session_hash` under version/stream output roots — adding sessions means a new spec and new run state, never moving existing roots).
  - Execution loop discipline:
    - Adaptive fan-out across all verified eligible pools/nodes up to `min(configured workload cap, verified account/QOS/group/array caps)`, never capped by legacy one-node/four-job habits.
    - `seg` GPU jobs release GPUs at exit; `surf` CPU jobs gated on declared upstream seg `manifest_verified=True` (both stage scripts also verify upstream manifest parser exit 0/3/2 before tool exec).
    - Submit only scheduler-ready actions via `submit_approved_action` under fresh snapshots and valid current input approvals; poll observation-only; one operator/controller per run (remote run lock respected; never clean active staging; `cleaning` flag false).
    - `strict_pool_time_limits=False`: pools below stage wall time are excluded with recorded reasons while others proceed; zero CPU fallback after GPU failure and zero submission after discovery failure.
  - Explicit wave STOP rules (stop new submissions immediately, preserve all logs/manifests/roots, reconcile before any resume):
    - `systemic_pause` from scheduler systemic error kinds; any job missing from both `squeue` and `sacct` (`snapshot_invalid` — investigate accounting lag/reconcile before proceeding).
    - Upstream manifest missing/corrupt (`exit 2`) or field-mismatch (`exit 3`) on compute node, or `manifest_unverified` observations.
    - Exit 91 (missing compute `python3`), exit 92 (manifest write failure), or GPU model mismatch QC manifest failure.
    - Ambiguous reconcile (>1 matching job name), CAS `stale_state` conflicts indicating concurrent writers, unexpected `uncertain` cluster growth, or QC fail-rate / anatomical-QC threshold breach agreed per wave.
  - Human anatomical QC per wave before downstream QSIRecon ACT-HSVS batch execution. Any downstream QSIRecon production connectome run requires its own separate batch approval after Gate 7; per-wave download verification before any staging cleanup.

## Non-goals / explicitly deferred

- Harness improvements discussed in the retrospective are deferred per user instruction — no `~/.config/opencode/` or skill harness files are modified by this plan.
- `ACCOUNT-ONBOARD` / `ACCOUNT-RETIRE` remain user-operational tasks, separate from pipeline execution.
- Legacy `QSI-PIN` (declared 1.2.0 vs actual 1.2.1.dev0 SIF) is not used or asserted compatible; QSIRecon track here is a clean 26.0.1 image.
- No harness, live, HPC, container, or data action is executed by saving this plan. Each gate starts only after its own named user approval and runs in a build/execution session from clean `origin/main` worktrees (never from the dirty source checkout or live checkout for code edits).
