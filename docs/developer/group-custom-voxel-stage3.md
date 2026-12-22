# Custom voxelwise group model — UI, CLI, HPC and results (Stage 3)

> **Partly superseded by Stage 4** (`docs/developer/group-custom-voxel-stage4.md`).
> The MixedLM statistic, the optimizer policy, the pTFCE small-mask behaviour,
> the session-covariate data path and the calibration claims in this document
> were changed by the Stage 4 remediation.  Where the two documents disagree,
> Stage 4 wins.  The UI / CLI / HPC / results integration described here is
> unchanged.

> **Historical status of the numbers in this document.**  Every synthetic pilot
> figure below (thresholds, significant-voxel counts, repeated-null rates,
> runtimes) was produced by the **Stage 3 engine**, which Stage 4 superseded:
> the downstream MixedLM statistic, the optimizer policy and the pTFCE guards
> are all different now.  Those figures are kept as a record of what was
> observed **at that time** and must not be read as describing the current
> code.  They are **not** calibration evidence and no estimator in this
> document is calibrated: every custom voxel estimator remains
> `NOT CALIBRATED` / `exploratory` and no real-cohort run is enabled.

> **Post-Stage-4 corrections that touch this document.**  The FDR
> `inference_metadata.json` now carries the complete calibration stamp plus a
> top-level `calibration_status` (MixedLM and non-MixedLM alike), and the run
> `status.json` records the outcome of the inference step (`partial` /
> `inference_status: failed | refused` instead of a bare `ok`).  See
> `docs/developer/group-custom-voxel-stage4.md` §3 and §7b.

**Status:** Stage 3.  Integrates the approved Stage 1 compiler and the Stage 2
engines / I/O / pTFCE adapter into the **active** group-statistics page, adds an
executable CLI, a config-driven HPC route and a read-only results panel.
**No real analysis and no HPC job was run while building this stage.**

| Artifact | Path |
|---|---|
| Shared orchestration | `neuconn_app/utils/group_voxel_pipeline.py` |
| BH FDR on valid voxels | `neuconn_app/utils/group_voxel_fdr.py` |
| Structured builder (widgets) | `neuconn_app/utils/group_voxel_builder_ui.py` |
| HPC route | `neuconn_app/utils/group_custom_hpc.py` |
| Read-only results | `neuconn_app/utils/group_custom_run_results.py` |
| Executable CLI | `script/group_custom_voxel_stats.py` |
| Active page branch | `neuconn_app/pages_connectivity_submit/04_submit_group_stats.py` |
| Results panel hook | `neuconn_app/pages_connectivity/04_Group_Results_Summary.py` |
| HPC wrapper route | `script/hpc_submit_group_level.py` (`--kind custom_voxel`) |
| Tests | `tests/test_group_voxel_fdr.py`, `tests/test_group_voxel_pipeline.py`, `tests/test_group_voxel_builder_ui.py`, `tests/test_group_custom_voxel_cli.py`, `tests/test_group_custom_hpc.py`, `tests/test_group_custom_run_results.py` |

The stale `neuconn_app/utils/04_submit_group_stats.py` copy is **not** used.

## One compile path

Preview and execution both call `group_voxel_pipeline.compile_plan`, which is
`compile_model_strict`.  The UI, the CLI and the HPC route all call the same
`load_voxel_inputs` / `run_voxel_model` / `write_run_outputs` / pTFCE adapter
functions, so a preview can never describe a different model from the run.

## UI branch

A fourth template, **"Custom Voxel Model (structured builder)"**, was added to
the existing template selector of the active submit page.  The Voxel / Matrix /
Mixed-Design behaviour is unchanged.  The page edit is deliberately
**line-neutral**: no existing control anchor moves, so the A1/A2/A3 registries
need no reconciliation (see *Registries* below).

Controls (all structured; no formula string is ever evaluated):

* pipeline + map family (`alff` / `reho` / `seed`) using the **existing**
  discovery; for `seed` the seed token and measure filter the existing
  subject-level seed-to-voxel z-maps.  The seed token must be the **full**
  token as it appears in the filename (the part between `_seed-` and
  `_measure-`, e.g. `atlas-4S256Parcels_parcel-LH_SomMot_15`), and both the
  seed and the measure are matched **exactly** against the tokens parsed out of
  the filename — never as a substring, so `atlas-X_parcel-Y` can no longer
  select `atlas-X_parcel-YZ`.  A file that does not follow the documented
  grammar is never selected;
* the **full** participant metadata table, joined back by subject id so
  continuous / categorical nuisance variables survive even when a filtered
  table dropped them;
* response unit (`session` / `delta` / `subject_mean`);
* estimator (`mixedlm` / `ancova` / `pooled_delta_t`);
* group variable / ordered levels / explicit reference;
* ordered session pair;
* fixed main effects, structured interaction pairs, continuous and
  categorical nuisance variables, baseline covariate + baseline map for
  ANCOVA, random subject intercept;
  * every continuous covariate gets its own **temporal scope** and
    **constant-within-subject** controls.  A participant-level variable (age,
    education, …) defaults to `subject_mean` + `subject_constant=True`, which
    is the only combination the compiler treats as resolvable from any
    available row and which is valid for **every** response unit — including a
    collapsed `delta` / `subject_mean` and an ANCOVA;
  * `session` scope is offered **only** for a long-format session model and
    only with `subject_constant=False` (a genuinely session-varying covariate);
    it is refused, with an actionable message, for a collapsed unit because the
    compiler reports `session_scope_in_collapsed_unit`;
  * `subject_constant=True` is refused for any scope other than `subject_mean`;
* named contrasts with an **explicit direction** (`target - reference`,
  `post - pre`, difference-in-differences, covariate slope per unit);
* inference (`none` / `fdr` / `ptfce`), alpha, one-sided pTFCE directions;
* output directory, allowed derivatives root, dilated mask, non-finite policy,
  overwrite flag, voxel chunk size, MixedLM policy.

Invalid combinations are rejected **before** a run is offered: an unsupported
estimator/response/inference triple, a MixedLM without a session response or
without the random intercept, a random intercept on a non-MixedLM estimator,
an ANCOVA without `delta` or without a baseline, a session/time term or a
`group:session` interaction after a collapsed response, pooled-delta
covariates / interactions / more than two groups, a missing or unsafe contrast
name, a duplicated contrast name, a non-one-sided pTFCE direction, an
unsupported covariate temporal scope, a `session`-scoped covariate on a
collapsed unit, a `subject_constant` covariate whose scope is not
`subject_mean`, and `inference='ptfce'` without an external tool
configuration.

**Compile errors are surfaced immediately.**  After the structural rules pass,
the builder compiles the plan with `compile_model_strict` (through
`preview_plan`) on every rerun.  When the model does not compile, the compile
diagnostics are shown and **neither the preview button nor the run button is
rendered at all**, so a run can never be enabled for a model that does not
compile.

The preview shows the exact cohort before / after exclusions, per group and
per session counts, single-wave retained subjects, the exclusion records, the
full design-matrix column names, every contrast vector with a plain-language
sign, rank / condition number / estimability, the residual df and the
small-df warning, the random effects, the response construction, the inference
compatibility, the output path and the model / cohort hashes.

**Stale gating.** The preview stores `plan_fingerprint`; the run button is
disabled whenever the fingerprint of the current configuration differs from the
validated one.

### Failure fraction policy (shown before pTFCE)

| estimator | warn | stop |
|---|---|---|
| `mixedlm` | 1 % | 5 % |
| everything else | 5 % | 20 % |

The excluded-voxel fraction is reported with the per-reason counts **before**
any correction step.  Above the stop threshold the multiple-comparison step is
refused and the run directory records `stopped: true` with the reason.

### pTFCE mask

The pTFCE mask is the **run's brain mask AND the engine valid mask**.  The
effective mask is saved as
`model_outputs/<contrast>/ptfce_effective_mask.nii.gz` together with the brain
mask, effective mask and excluded voxel counts.  An invalid voxel is never
corrected and is never zero-substituted.

### Statistic labelling

The preview and every result metadata payload state whether the statistic is a
MixedLM **Wald-Z** tested against the asymptotic normal distribution
(large-sample approximation, no residual df, no `t -> Z`), or an
ANCOVA / OLS / pooled **t converted to Z** with its own df rule, plus the
subject counts, the df and the one-sided within-map analytic / *not*
permutation labels.

> **Stage 4 supersedes the MixedLM half of this paragraph.**  The downstream
> MixedLM statistic is now named **`wald_ratio_df_corrected`**: a Wald ratio
> referenced to a `t` distribution with an explicit between-within
> degrees-of-freedom value, then converted to Z.  That Z is the map handed to
> pTFCE / FDR; the retained raw asymptotic Wald ratio
> (`wald_ratio_asymptotic`) is reported but never used downstream.  Every
> output is additionally stamped `NOT CALIBRATED`, and **every** MixedLM run
> (inference `none` / `fdr` / `ptfce`) requires an explicit research
> acknowledgement.  The ANCOVA / OLS / pooled labelling is unchanged.

## FDR

No generic FDR-on-Z path existed, so one was implemented explicitly:
`group_voxel_fdr.fdr_from_z` runs the Benjamini-Hochberg step-up procedure over
the **valid voxels only** (two-sided normal p from `|Z|`), keeps `NaN` for
invalid voxels and excludes them from the test count.  The tests check the
q-values against the independent `statsmodels` reference.

The Z map handed to FDR already carries the estimator's own reference
distribution: an OLS / ANCOVA / pooled `t` converted to `Z` with its own `df`,
and for MixedLM the **df-corrected** `wald_ratio_df_corrected` Z — never the
retained raw asymptotic `wald_ratio_asymptotic` ratio.

> **Corrected after Stage 4.**  The per-contrast
> `model_outputs/<contrast>/inference_metadata.json` written by the FDR path now
> carries `estimator`, the top-level `calibration_status` and the complete
> `calibration` stamp, for MixedLM and non-MixedLM runs alike.  Before that
> correction an FDR-corrected map could be read back without the
> `NOT CALIBRATED` / `exploratory` caveat.

## CLI

```bash
python script/group_custom_voxel_stats.py \
  --spec model_spec.json \
  --map-manifest map_manifest.tsv \
  --participants bids/participants.tsv \
  --mask atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz \
  --output <run dir> \
  --allowed-derivatives-root <derivatives root> \
  --external-tool-config tools.json \
  --dry-run
```

`--dry-run` validates the whole plan (including the output containment),
compiles it with `compile_model_strict` and prints the resolved plan as JSON
**without writing anything**.  Execution supports `none`, `fdr` and `ptfce` per
contrast direction; the pTFCE resume always receives the **current** input /
model / cohort hashes.

**`--spec` is a required option, not an optional one.**  It is declared with
argparse `required=True`, so a command line that omits it fails at argument
parsing — before the manifest, the participant / session metadata, the mask, the
output directory or the external-tool config are read, and before anything is
created.  It is also the first input `build_plan` reads: an unreadable or invalid
spec aborts with `INVALID PLAN` and exit code `2` before any other file is
opened.  `--map-manifest`, `--mask`, `--output` and `--allowed-derivatives-root`
are required as well; `--participants`, `--session-metadata` and
`--external-tool-config` are optional.

`--research-acknowledgement` is a default-off flag, not a permission: without it
**every** MixedLM run (inference `none` / `fdr` / `ptfce`) is refused, and
passing it does not make any estimator calibrated or authorise a real-cohort
run.  Every output of every estimator stays stamped `NOT CALIBRATED` /
`exploratory`.

The external tool config accepts `rscript`, `r_script`, `r_library`,
`smoothest`, `omp_threads` and `alpha`.  `pinned_ptfce_version` may only repeat
the exact pin `0.2.2.1`; any other value is refused with an actionable error
rather than silently changing the version the adapter and the R script are
pinned to.

There is no default host, port, user, home directory, project root or
derivatives root anywhere in the script.

## Durable local pTFCE environment (configured 2026-12-17)

The local pTFCE tools are now a **durable, user-level installation** instead of
the ephemeral `tmp/Rlibs` tree used while benchmarking.  Nothing binary is
committed: the library lives outside the repository and outside `tmp/`.

| Item | Value |
|---|---|
| R | 4.3.3 (`/usr/bin/Rscript`) |
| Durable R library | `~/software/Rlibs` (63 MB, outside the repo and outside `tmp/`) |
| pTFCE | **0.2.2.1** (exactly the pin enforced by the adapter and by `script/run_ptfce_map.R`) |
| oro.nifti / mmand | 0.11.4 / 1.7.0 |
| RNifti / Rcpp / abind / bitops | 1.10.0 / 1.1.2 / 1.4.8 / 1.1.0 |
| FSL `smoothest` | the local FSL wrapper, configured as `external_tools.ptfce_smoothest` |

* The library was created by an **idempotent** copy from the previous
  `tmp/Rlibs`: an existing package directory at the destination is never
  overwritten, and a version conflict must be reported rather than silently
  replaced.  No network download was needed; the previous `tmp/Rlibs` tree was
  left untouched.
* Verification (run with the adapter's own `R_LIBS_USER` mechanism):
  `library(pTFCE)`, `library(oro.nifti)` and `library(mmand)` all resolve
  **inside** the durable library; every non-base loaded namespace resolves
  there; the ephemeral `tmp/Rlibs` path never appears on `.libPaths()`; and a
  control run without the durable library on the path fails, proving there is
  no silent fallback.
* The concrete absolute paths live **only** in
  `neuconn_app/config/longevity_config.yaml` under `external_tools`
  (`ptfce_rscript`, `ptfce_r_library`, `ptfce_smoothest`).
  `neuconn_app/config/default_config.yaml` keeps all three **empty** and
  `neuconn_app/config.py` still defaults them to `""`, so a machine without
  this installation simply cannot offer a pTFCE run.
* `tests/test_group_ptfce_local_config.py` asserts this contract: defaults stay
  empty, the project config supplies absolute paths that live outside the
  repository and outside `tmp/`, the builder resolves a usable `PTFCEConfig`
  with the repository-shipped generic R script, and — when the durable library
  is present — the installed pTFCE version is exactly the pin.

## HPC

> **Execution is disabled on this route.**  It is **dry-run only**: it resolves
> and prints the upload plan, the preflight commands and the SLURM script, and
> never connects, never uploads and never submits a job.  It therefore cannot
> be used to "run the big workload elsewhere" — no user guidance may send a
> too-large local run to it.

`script/hpc_submit_group_level.py --kind custom_voxel` is a new, additive route;
`--kind voxel`, `--kind matrix` and `--kind mixed_design` are untouched
(`CUSTOM_VOXEL_KIND` is deliberately kept out of `KIND_CHOICES` so the XCP-D
command builder cannot route it into the matrix backend).

* **The gate runs first, and `--spec` is required on the command line.**  The
  ModelSpec is parsed and validated and the research gate is applied *before*
  any configuration load, `HPCConnection`, preflight, upload, log/script write or
  subprocess, so a spec or an acknowledgement supplied only through
  `--custom-voxel-config` is refused by that early gate.  Every non-dry-run
  request is refused next, again before the configuration is read; `overwrite`
  stays CLI-only, so a config `overwrite: true` never takes effect;
* every required upload (spec, map manifest, participant metadata, mask) is
  listed explicitly; a missing or unreadable local file **blocks**;
* because the remote path is derived from the local basename, two required
  files that share a basename would silently overwrite one another, so a
  duplicate remote target is **refused with an actionable error before any
  upload happens** (a dry-run therefore writes nothing);
* the remote capability preflight checks `Rscript`, the pinned pTFCE version
  `0.2.2.1`, `oro.nifti`, `mmand` and FSL `smoothest` **before** anything is
  submitted, and any failure blocks (before any upload);
* the R / R-library / smoothest remote paths, the remote upload directory and
  the backend script are config-driven (YAML/JSON via
  `--custom-voxel-config` or explicit flags); no default is provided.  The
  **local** executables are also configuration-only: they are read from
  `external_tools.ptfce_rscript` / `external_tools.ptfce_smoothest` /
  `external_tools.ptfce_r_library`, the page shows the resolved values
  read-only and never accepts a typed command, and a missing key disables the
  pTFCE run with an administrator instruction.  HPC behaviour is unchanged;
* a binary upload uses `HPCConnection.upload_file` (added for this stage); a
  connection that only offers the text `write_file` refuses a binary payload
  instead of corrupting it;
* a dry-run prints the resolved upload plan, the preflight commands and the
  SLURM script and never connects, never uploads and never submits a job.

### Local run is synchronous

A local run is **synchronous**: it blocks the Streamlit session until it
finishes, it cannot be cancelled from the page and it does not continue in the
background.  No background runner was added in this stage.

The page shows a spinner while the run executes, states the limitation
explicitly, estimates the serial runtime from the in-mask voxel count and
**refuses** a local run above `LOCAL_RUN_MAX_VOXELS` (50 000 in-mask voxels) or
`LOCAL_RUN_MAX_SECONDS` (15 estimated minutes).  An unreadable mask also
disables the local run, because the workload cannot be verified.

> **The local route is not a whole-brain analysis route.**  It is capped by the
> two limits above, so a whole-brain dilated-MNI mask cannot run there.  When a
> run is refused for size the only honest options are to reduce the mask to an
> **explicit exploratory** mask and say so, or **not to run the model at all**.
> The HPC route cannot take the work over: it is **dry-run only** and
> **execution is disabled** (see [HPC](#hpc)).
>
> Shrinking the mask is **not** a workaround for the project mask policy:
> whole-brain voxelwise work must still apply
> `atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz`, and a reduced-mask run is an
> exploratory probe, not a whole-brain result.  None of this changes the
> research-only status of the path: every output stays stamped
> `NOT CALIBRATED` / `exploratory`, every MixedLM run needs the explicit
> default-off research acknowledgement, and no real-cohort analysis is
> enabled.

### MixedLM runtime

> **Stage 4 changed the optimizer policy.**  The default is no longer a single
> `lbfgs` call: it is the recorded fallback chain `bfgs -> powell -> nm`, which
> advances on exception / non-convergence / non-finite estimate and records the
> successful method per voxel.  The serial runtime figures below were measured
> with a single `powell` optimizer and are therefore a **lower bound** for the
> chain.

The MixedLM path fits one voxel at a time with a single optimizer.  The preview
and the execution summary expose a **serial workload estimate** (default
`0.02 s` per voxel, overridable) and say plainly that chunking bounds memory,
not total time, and that a local whole-brain MixedLM run is not interactive.  A
deterministic chunked path (`run_voxel_model_chunked`) is implemented and
tested to produce exactly the unchunked result; no SLURM array was added in
this stage.  When chunks are merged, **every** per-voxel count in the metadata
(`n_valid`, `n_invalid`, `n_converged`, `n_nonconverged`, `n_singular_fit`,
`n_boundary_fit`, `n_fit_error` and `failure_counts`) is recomputed from the
**merged** masks — never inherited from the first chunk, which would otherwise
understate a failure that only appears in a later chunk.

## Results

A dedicated **read-only** panel (`group_custom_run_results`) was added to the
existing group results page rather than migrating the legacy viewer.  Custom
outputs are never forced into `randomise_outputs` / `lmm_outputs` and are never
rendered as a fake `corrp` report.  Contrast names are discovered from the run
directory (never hardcoded); the statistic, df, per-group subject counts,
failure counts and correction scope are read from the run metadata.

> **Run status, corrected after Stage 4.**  `write_run_outputs` writes
> `status.json` with `status = "ok"` once the **model outputs** are complete,
> which is before any inference step.  `execute_plan` now records the outcome
> of the inference step in the same file: `status` stays `ok` with
> `inference_status = "ok"` when inference completed, and becomes `partial`
> with `inference_status = "failed"` or `"refused"` (plus
> `inference_failure_reason`) when it did not.  Discovery keys on
> `run_layout_version`, so a partial run is still listed — it is visible rather
> than hidden.  A process killed outright between the model write and the end
> of inference still leaves the writer's original `status.json`; only failures
> raised in-process are recorded.  The panel warns when `status.json` says `ok`
> but the execution summary or the `inference_status` record is missing: it
> states that the run's completion cannot be confirmed and does **not** claim
> the run failed.

## Registries

`neuconn_app/utils/group_voxel_builder_ui.py` and
`neuconn_app/utils/group_custom_run_results.py` are registered as A3 shared
helpers (`A3_SHARED_HELPER_SOURCES` and `page_registry.json`
`shared_helpers`), under explicit reviewer authorisation.  Every actionable
control in both modules carries an exact canonical help key; no blanket
exception was added.

Two controls are registered individually as high-risk actions, each with an
always-visible consequence / recovery caption rendered immediately before the
control (including when the control is disabled):

| Control | Risk family | Canonical key |
|---|---|---|
| `Replace an existing run (only this module's own artifacts are removed)` | `destructive` | `destructive.replace_existing_run` |
| `Run locally` | `external_side_effect` | `side_effect.run_local_voxel_model` |

Both are classified by two narrowly-scoped, label-anchored rules added to
`RISK_PATTERNS` and `KEY_RULES`.  A before/after discovery diff confirmed that
**no existing control changed classification or canonical key**; exactly these
two controls became high-risk.

## Reviewed privacy exception (named) — closed

`script/hpc_submit_group_level.py` used to carry the pre-existing
`DEFAULT_PROJECT_DIR` / `DEFAULT_REMOTE_PROJECT_DIR` constants, which were
absolute user paths.  They were **used only by the legacy template route**; the
`--kind custom_voxel` route added by this stage never read them and takes every
path from `--custom-voxel-config` or an explicit flag.

Those constants have since been removed.  Both roots are now mandatory and
explicit, validated by `validate_project_root()` **before** any connection,
log/script write or submission, and the file is therefore covered by the CI
privacy gate and by a regression in `tests/test_privacy_scan.py`.  The
`--kind custom_voxel` route is unchanged: it remains config-driven and
dry-run only, with execution disabled.

**No new hardcoded path is allowed.**  Any new code in this area must stay
config-driven; adding another absolute user / host path is not an acceptable
way to make a test pass.

### Follow-up todo — done

1. ~~Move the legacy `DEFAULT_PROJECT_DIR` / `DEFAULT_REMOTE_PROJECT_DIR`
   defaults in `script/hpc_submit_group_level.py` into configuration (no
   default host, user or home path).~~ Done: the constants are gone and both
   roots must be supplied explicitly (CLI, wrapper script or application).
2. ~~Once that is done, add `script/hpc_submit_group_level.py` to the CI
   privacy gate path list in `.github/workflows/playwright.yml`.~~ Done.
3. ~~Add a regression test in `tests/test_privacy_scan.py` that asserts the file
   is covered by the gate and contains no absolute user path.~~ Done.

This stage itself did **not** modify the legacy defaults; that was a separate,
separately reviewed task.

## Synthetic pilot evidence (2026-12-17)

**Synthetic only.  No real study analysis, no real subject data, no HPC job, no
commit, and the running application was not restarted.**  The pilot exercised
the real chain end to end — compiled model -> voxel engine -> effective mask ->
FSL `smoothest` -> R pTFCE — through the shipped CLI
`script/group_custom_voxel_stats.py`, with the external-tool JSON derived from
`external_tools` in the project configuration (so the configured durable tools
were the ones actually used).

Inputs (all generated under `/tmp/opencode`, session-only):

* a 20x20x20 2 mm grid with a **spherical** brain mask of **3112** voxels;
* 20 synthetic participants (10 Control / 10 Walking), two sessions each,
  `response_unit = delta`, `estimator = pooled_delta_t`, `alpha = 0.05`,
  both one-sided pTFCE directions;
* spatially smooth noise; the **effect** scenario adds a smooth Gaussian blob
  to the POST maps of the Walking group only; the **null** scenario uses the
  same construction with no blob;
* 10 **deliberately invalid** in-mask voxels: 5 with a NaN planted in one
  subject's POST map (`nonfinite_response`) and 5 made constant across every
  subject and session so `post - pre` is exactly zero (`zero_variance`).

Results:

| Run | Direction | DLH | RESELS | resel count | FWER Z threshold | significant voxels |
|---|---|---|---|---|---|---|
| effect | positive | 0.0946258 | 48.7887 | 63.580 | 3.9148 | **18** |
| effect | negative | 0.0946258 | 48.7887 | 63.580 | 3.9148 | 0 |
| null | positive | 0.148264 | 31.1382 | 99.620 | 4.0449 | 0 |
| null | negative | 0.148264 | 31.1382 | 99.620 | 4.0449 | 0 |

* Run status `ok`; estimator `pooled_delta_t`; statistic `pooled_t` with
  `df = n1 + n2 - 2 = 18`; per-group subject counts 10 / 10; model and cohort
  hashes recorded in `validation.json` and repeated in every pTFCE
  `metadata.json` / `status.json`.
* `n_valid = 3102`, `n_excluded = 10` per contrast,
  `failure_counts = {nonfinite_response: 5, zero_variance: 5}`,
  exclusion fraction **0.0032** — below the 5 % warn and 20 % stop thresholds,
  so the run was not stopped.
* The **effective pTFCE mask** is the run's spherical synthetic brain mask AND
  the engine valid mask: 3102 of 3112 voxels; every planned invalid voxel is
  **outside** it, no failed voxel is inside it, and no invalid voxel was
  zero-substituted.
* The input handed to R (`zstat_input.nii.gz`) is finite everywhere and finite
  inside the mask; the R step reported `n_nan_inside_mask = 0`,
  `status = ok`, `ptfce_version = 0.2.2.1`, `oro.nifti 0.11.4`, `mmand 1.7.0`,
  `R version 4.3.3`, `OMP_NUM_THREADS = 1`.
* **No randomise**: `randomise_used = false`, `permutations = none (analytic
  GRF pTFCE)`, no `randomise_outputs` / `lmm_outputs` / `randomise_logs`
  directory in either run directory, and no randomise invocation in the R log.
* **Resume identity**: `is_complete()` accepts the recorded input / model /
  cohort hashes and refuses each of them when tampered, so a stale correction
  can never be reused.
* **Negative control**: re-running the effect scenario with the default
  `nonfinite_policy = error` was refused (`RUN FAILED`) and created **no**
  output directory at all.

The pilot scripts are session helpers under `tmp/scripts/` (not permanent
analysis scripts); the pilot outputs live under `/tmp/opencode` and are not
part of the repository. This single synthetic null run is a **plumbing check,
not calibration evidence**: zero significant voxels does not demonstrate the
false-positive rate or replace repeated null calibration.

## Synthetic MixedLM / ANCOVA pilots and repeated-null smoke assessment (2026-12-17)

**Non-production and exploratory. Synthetic data only — no real study data, no
real subject identifier, no patient data, no HPC job, no commit, and the
running application was not restarted.** Both pilots went through the shipped
CLI `script/group_custom_voxel_stats.py` (the same `compile_model_strict` ->
voxel engine -> effective mask -> FSL `smoothest` -> R pTFCE 0.2.2.1 chain) with
the external-tool JSON derived from `external_tools` in the project
configuration. No randomise was used anywhere.

### Designs

| | MixedLM | ANCOVA |
|---|---|---|
| response unit | `session` (long format, one row per subject x session) | `delta` (`post - pre`, one row per subject) |
| estimator | `mixedlm` | `ancova` |
| fixed effects | `group`, `session_id`, `age`, `group:session_id` | `group`, `age`, `baseline_score` |
| random effects | subject intercept on `participant_id` | none |
| rows / design columns | 47 / 5 | 27 / 4 |
| statistic | Wald-Z, asymptotic normal, **no residual df** | OLS t -> Z, `df = N - rank(design) = 23` |
| contrast | `group_x_session` (difference-in-differences), weight `+1` on the interaction column | `walking_vs_control`, weight `+1` on the Walking indicator |
| failure policy | warn 1 % / stop 5 % | warn 5 % / stop 20 % |

Both used the same synthetic 20x20x20 / 2 mm grid with a spherical brain mask
of **3112** voxels, smooth noise fields (Gaussian sigma 1.5 voxels), a
subject-level `age` covariate, and a planted smooth Gaussian blob (sigma 2
voxels, amplitude 3.0) at voxel `(6, 10, 9)` added to the **Walking POST maps
only**. The MixedLM cohort is 12 subjects per group with one deliberately
**single-wave** subject (retained, reported, not imputed); the ANCOVA cohort is
14 subjects per group with one deliberately **missing age** (complete-case
exclusion).

### Effect results

| run | direction | significant voxels | FWER Z threshold | RESELS | DLH | max enhanced Z |
|---|---|---|---|---|---|---|
| MixedLM | positive | **39** | 3.9402 | 44.7041 | 0.103272 | 6.832 |
| MixedLM | negative | 2 | 3.9402 | 44.7041 | 0.103272 | 4.135 |
| ANCOVA | positive | **18** | 3.9342 | 45.6808 | 0.101064 | 4.620 |
| ANCOVA | negative | 0 | 3.9342 | 45.6808 | 0.101064 | 1.935 |

* Both runs recovered the planted effect with the **correct sign and
  location**: the largest effect in the whole map is exactly at `(6, 10, 9)`
  (MixedLM effect 3.52 / Z 6.06; ANCOVA effect 2.56 / Z 4.63) and the
  significant cluster centroid is within 0.9 voxels of the blob centre.
* The MixedLM **negative** direction produced 2 significant voxels at
  `(17, 5.5, 9)`, i.e. far from the planted blob — a reverse-direction
  excursion in an effect run, reported as observed.

### Exclusions and failures

| run | excluded / in-mask | fraction | failure counts | effective pTFCE mask |
|---|---|---|---|---|
| MixedLM | 24 / 3112 | 0.771 % | `nonfinite_response` 4, `constant_response` 4, `boundary_fit` 16 | 3088 |
| ANCOVA | 12 / 3112 | 0.386 % | `nonfinite_response` 4, `nonfinite_baseline` 4, `constant_baseline` 4 | 3100 |

Every planned invalid voxel is **outside** the pTFCE effective mask; excluded
voxels are `NaN` in `effect` / `se` / `statistic` / `z` (never silently
zeroed); the input handed to R is finite everywhere; run and adapter status are
`ok`; input / model / cohort hashes are present and `is_complete()` refuses a
tampered hash. Verified against independent references over 12 sampled valid
voxels: the engine's float64 result matches an independent `statsmodels` fit to
**0.0** (MixedLM) and **1.1e-16** (ANCOVA); the on-disk maps agree to ~3e-8,
which is float32 storage precision. The ANCOVA baseline column is confirmed to
be **rebuilt per voxel** from the baseline map (a scalar-baseline fit differs at
every sampled voxel), and the adjusted group coefficient of
`change ~ group + baseline + age` equals that of
`post ~ group + baseline + age` to 7.8e-16.

### Runtime

| design | wall per run (3112 voxels) | per voxel |
|---|---|---|
| ANCOVA | ~3.9 s (effect) / ~4.6 s (null mean) | ~1.5 ms |
| MixedLM (`powell`) | ~100.5 s (effect) / ~102.3 s (null mean) | ~33 ms |

The MixedLM path fits one voxel at a time with a single optimizer, so it is
strictly serial. At the observed ~33 ms per voxel the documented
`LOCAL_RUN_MAX_SECONDS = 900` cap binds at roughly **27 000 in-mask voxels**,
well before `LOCAL_RUN_MAX_VOXELS = 50 000`: a whole-brain local MixedLM run is
not interactive, and the local route is **not a whole-brain analysis route** at
all. The HPC route cannot take that work over — it is **dry-run only** and
**execution is disabled** — so the only options are an explicitly reduced
**exploratory** mask (stated as such, and never a substitute for the project
dilated-MNI mask policy) or not running the model. Chunking bounds memory
only, never total time.

### Repeated-null smoke assessment

Independent deterministic seeds, one input directory and one run directory per
run, both one-sided directions per run.

| design | runs | direction | runs with >= 1 FWER-significant voxel | proportion | Wilson 95 % | MC SE |
|---|---|---|---|---|---|---|
| ANCOVA | 60 (seeds 1000-1059) | positive | 0 | 0.000 | [0.000, 0.060] | 0.000 |
| ANCOVA | 60 | negative | 4 | 0.067 | [0.026, 0.159] | 0.032 |
| ANCOVA | 60 | any direction | 4 | 0.067 | [0.026, 0.159] | 0.032 |
| MixedLM | 40 (seeds 2000-2039) | positive | 4 | 0.100 | [0.040, 0.231] | 0.047 |
| MixedLM | 40 | negative | 6 | 0.150 | [0.071, 0.291] | 0.056 |
| MixedLM | 40 | any direction | 10 | 0.250 | [0.142, 0.402] | 0.068 |

No run was stopped by the failure-fraction policy and every run was evaluable.
Mean smoothness was DLH 0.1309 / RESELS 36.51 (ANCOVA) and DLH 0.1149 /
RESELS 41.69 (MixedLM). MixedLM null runs excluded on average 1.03 % of voxels
(max 2.25 %); **17 of 40 runs exceeded the 1 % MixedLM warn threshold** (none
reached the 5 % stop), driven by spontaneous `boundary_fit` voxels (958 in
total across 40 runs); `n_nonconverged` was 0 everywhere.

**The MixedLM any-direction rate of 25 % is far above the any-direction nominal
level of 10 %, and the lower bound of its Wilson interval (14.2 %) excludes
10 %.**  The any-direction nominal level of 10 % is the correct reference.  The any-direction nominal is **10 %**, not 5 %: pTFCE is run once per
one-sided direction at alpha = 0.05, so the any-direction rate of a correctly
calibrated procedure is at most 10 %.  (The two directions of one run are the
same map sign-flipped and are therefore not independent, so 10 % is an upper
bound on the nominal any-direction rate rather than an exact value.)  The
ANCOVA any-direction rate of 6.7 % has a Wilson interval `[0.026, 0.159]` that
**also contains** the 10 % any-direction nominal (as well as 5 %), so at n = 60 it
is not distinguishable from nominal on either reading — but the point estimate
is below 10 % and the two directions were asymmetric (0 / 60 positive, 4 / 60
negative).  These are **smoke observations on synthetic data, not a calibration
proof**: a single null run is never evidence, the Monte Carlo error at n = 40-60
is large (up to 6.8 percentage points), the two directions of one run are not
independent, and nothing here should be read as an estimate of the method's
false-positive rate on real data.  **No calibration claim is made.**

> **Superseded.** The MixedLM finding above was a real defect and is remediated
> in Stage 4 (`docs/developer/group-custom-voxel-stage4.md`): the MixedLM
> statistic is now referenced to an explicit between-within degrees-of-freedom
> value before pTFCE, the optimizer is a recorded fallback chain, and the
> MixedLM + pTFCE path is behind an explicit research gate stamped
> `NOT CALIBRATED`.

### Findings to route (no code was changed)

1. **The default MixedLM optimizer is fragile.** With the CLI default
   `--mixedlm-method lbfgs` (and the builder default
   `state.get("mixedlm_method", "lbfgs")`) the same well-specified synthetic
   model produced **1339 / 3112 `singular_fit` voxels (43.3 %)**, which tripped
   the 5 % MixedLM stop threshold and made the CLI refuse the whole run
   (`RUN FAILED`, no pTFCE). A 300-voxel probe on the same data gave
   `lbfgs` 120 LinAlgError (40 %), `bfgs` 0, `powell` 0 (2 boundary),
   `nm` 0, `cg` 0 (2 non-converged). The engine behaves correctly — it masks
   the voxels and the policy stops the run — but the shipped default makes a
   well-specified MixedLM run unusable. The pilot therefore used the existing,
   already-exposed `--mixedlm-method powell`.
   **Fixed in Stage 4:** the default is now the recorded fallback chain
   `bfgs -> powell -> nm`, and an optimizer exception is reported as
   `optimizer_error`, never `singular_fit`.
2. **A session-varying covariate cannot be delivered through the CLI or the
   UI data path.** `load_map_manifest` keeps only the identifier columns plus
   `path`, and `join_participant_metadata` joins one row per subject (duplicate
   subject ids are refused), so a per-session nuisance never reaches the
   analysis table. A probe with a `mean_fd` column in the manifest and a
   `temporal_scope = "session"` covariate failed with
   `[missing_column] model variable 'mean_fd' is not present in the analysis
   table`, while the compiler and the builder UI both advertise that scope for
   a long-format session model. The MixedLM pilot therefore used the
   subject-level `age` covariate only.
   **Fixed in Stage 4:** every manifest column is preserved, an optional
   session-level table is joined by `(subject, session)`, and conflicting
   same-name values are refused.

### Statistical limitations

* Exploratory and synthetic only; not a calibration study and not a substitute
  for one. The null data are smooth **by construction** (Gaussian sigma 1.5
  voxels), so the GRF smoothness estimate may not represent real data.
* Small cohorts: the ANCOVA runs at `df = 23` (the compiler's practical
  threshold is 20) and the MixedLM Wald-Z is asymptotic with only 24 clusters.
* One contrast, one mask size and one smoothness regime per estimator.
* The Monte Carlo uncertainty at 40-60 runs is large; the reported intervals
  quantify that uncertainty and nothing more.

## Checks

```bash
python -m pytest \
  tests/test_group_model_spec.py tests/test_group_voxel_model_engine.py \
  tests/test_group_voxel_run.py tests/test_group_ptfce_adapter.py \
  tests/test_group_voxel_fdr.py tests/test_group_voxel_pipeline.py \
  tests/test_group_voxel_builder_ui.py tests/test_group_custom_voxel_cli.py \
  tests/test_group_custom_hpc.py tests/test_group_custom_run_results.py \
  tests/test_group_ptfce_local_config.py -q

python script/ui_help_registry.py --check
python script/scan_user_facing_strings.py --gate
```

No R and no FSL are needed: the pTFCE step is driven by a fake runner in every
test, and the opt-in real-tool integration test stays behind
`LONGEVITY_PTFCE_R_INTEGRATION=1`.
