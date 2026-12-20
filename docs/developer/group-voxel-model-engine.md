# Custom voxelwise group model — execution engines and pTFCE adapter (Stage 2)

> **Partly superseded — historical contract.**  The module layout, the I/O
> contract and the separation of concerns below are still current, but the
> **statistical** statements were changed by Stage 4
> ([`group-custom-voxel-stage4.md`](group-custom-voxel-stage4.md)) and by the
> post-validation corrections recorded there (§3 and §7b).  The superseded
> statements are corrected inline and marked.  **Every estimator described here
> (`mixedlm`, `ols`, `ancova`, `pooled_delta_t`) remains `NOT CALIBRATED` /
> `exploratory`; no real-cohort run is enabled.**

**Status:** Stage 2 only. Generic voxelwise fitting engines and a generic
one-map pTFCE adapter on top of the approved Stage 1 compiler
([`group-model-builder.md`](group-model-builder.md)).  **No Streamlit UI, no
HPC submission, no real analysis run.**

| Artifact | Path |
|---|---|
| Pure numerical engines | `neuconn_app/utils/group_voxel_model_engine.py` |
| I/O, validation, run layout | `neuconn_app/utils/group_voxel_run.py` |
| Generic pTFCE adapter | `neuconn_app/utils/group_ptfce_adapter.py` |
| Generic one-map R script | `script/run_ptfce_map.R` |
| Focused tests | `tests/test_group_voxel_model_engine.py`, `tests/test_group_voxel_run.py`, `tests/test_group_ptfce_adapter.py` |

## Separation of concerns

```
group_model_spec.py          pure compiler (no fitter, no I/O)
        │
        ▼
group_voxel_run.py           loads exactly the listed maps, validates them,
        │                    writes the run directory
        ▼
group_voxel_model_engine.py  pure numerics (numpy / scipy / statsmodels)
        │
        ▼
group_ptfce_adapter.py       smoothest + Rscript pTFCE (never randomise)
```

The engine module never imports `nibabel`, `subprocess`, `streamlit` or
`pandas` at module scope (statsmodels / pandas are imported lazily inside the
single MixedLM fit function).  The run module never fits anything itself.

## Engine API

```python
from neuconn_app.utils.group_voxel_model_engine import (
    ENGINE_VERSION,            # "group-voxel-engine/2" (Stage 4; was /1)
    MixedLMPolicy,             # reml / method chain / maxiter
    ContrastSpec,              # name, vector, kind, interpretation, cells
    BaselineColumn,            # index, name, static_factor
    VoxelFitResult,            # contrasts + masks + per-voxel df/rank + metadata
    t_to_z, standardize, pooled_delta_t,
    fit_ols_voxelwise, fit_ancova_voxelwise,
    fit_pooled_delta_t_voxelwise, fit_mixedlm_voxelwise,
    run_estimator,             # fail-closed dispatch
)
```

`VoxelFitResult` carries

| Member | Content |
|---|---|
| `contrasts` | one `ContrastResult` per named contrast, in declaration order |
| `valid_mask` / `failure_mask` | per-voxel boolean masks |
| `converged_mask` | MixedLM only |
| `failure_reasons` | one boolean mask per reason code |
| `residual_df` | scalar for the pooled delta, `None` otherwise |
| `df_per_voxel`, `rank_per_voxel` | OLS / ANCOVA per-voxel diagnostics |
| `metadata` | engine version, policy, df rule, approximation labels, group counts, failure counts |

`ContrastResult` carries `name`, `kind`, `interpretation`, `statistic_name`
(`ols_t` / `pooled_t` / `wald_ratio_asymptotic`), `effect`, `se`, `statistic`,
`z` and `valid`.  **Invalid voxels are `NaN`, never `0`.**  The number of
contrasts is never hardcoded.

> **Superseded (Stage 4).**  For `mixedlm` the `statistic` / `z_asymptotic`
> fields hold the **retained raw asymptotic** Wald ratio
> (`wald_ratio_asymptotic`), while `corrected_statistic` and — crucially — `z`
> hold `wald_ratio_df_corrected`: the same ratio referenced to a `t`
> distribution with the explicit between-within degrees of freedom and then
> converted to `Z`.  `z` is the **only** map handed to FDR / pTFCE.

`ContrastSpec.__post_init__` validates the *structure* of `cells` and
`covariate_weights` (sequence of `(levels, weight)` pairs, non-empty
`[variable, level]` string pairs naming distinct variables, finite numeric
weights, no repeated covariate) and raises an actionable `VoxelEngineError`
naming the offending index — never a raw `TypeError` / `ValueError` from a
later unpacking.

### Failure reason codes

`nonfinite_response`, `constant_response`, `nonfinite_baseline`,
`constant_baseline`, `nonfinite_design`, `rank_deficient`, `insufficient_df`,
`zero_variance`, `nonconverged`, `singular_fit`, `boundary_fit`, `fit_error`,
`nonfinite_estimate`.

A non-finite entry in the (possibly rebuilt) design matrix is reported as
`nonfinite_design`, **not** as `rank_deficient`: the two are different
failures and must not be conflated.

Two **real statsmodels** failures are classified separately from the generic
`fit_error`:

* `singular_fit` — `numpy.linalg.LinAlgError` raised by the optimizer or the
  covariance step (a singular random-effects covariance, i.e. a voxel with no
  estimable between-subject variance);
* `boundary_fit` — the fit returned, but every entry of `cov_re` is at or
  below `BOUNDARY_RE_TOL` (relative to the response scale), i.e. the
  random-effect variance collapsed onto the boundary of the parameter space.

> **Superseded (Stage 4).**  The boundary rule is no longer the
> `cov_re`-magnitude test alone, and an optimizer exception is no longer
> reported as `singular_fit`.  A voxel is `boundary_fit` only when the fitted
> random-effect variance is numerically on the boundary **and** the profiled
> REML log-likelihood at the fitted variance ratio does not exceed the same
> objective at ratio 0 by more than `BOUNDARY_LOGLIK_TOL = 1e-6`; the verdict
> is therefore optimizer-independent.  A voxel where **every** optimizer in the
> chain raised is `optimizer_error`, never `singular_fit`.

`metadata["n_singular_fit"]`, `metadata["n_boundary_fit"]`,
`metadata["n_nonconverged"]` and `metadata["n_fit_error"]` report the counts.
`tests/test_group_voxel_model_engine.py` proves the classification with a
**real** `statsmodels.MixedLM` on no-between-subject-variance voxels (no
monkeypatch) and keeps the monkeypatched fit-error test.

## Estimators

### `mixedlm` — true statsmodels MixedLM

* `statsmodels.MixedLM` with the compiled fixed-effect design and a random
  subject intercept.
* Policy is explicit and recorded.

  > **Superseded (Stage 4).**  The default is no longer
  > `MixedLMPolicy(reml=True, method="lbfgs", maxiter=200)`: it is the ordered
  > **fallback chain** `bfgs -> powell -> nm`, advanced on exception /
  > non-convergence / non-finite estimate, with the accepted method recorded
  > per voxel.  `MixedLMPolicy.single_method(...)` exists for diagnosis only
  > and is always recorded as `single_method_diagnostic`.
* Named fixed-effect contrasts are tested with a Wald ratio taken from the
  fixed-effect covariance.

  > **Superseded (Stage 4).**  The original text said the ratio is tested as a
  > **Wald-Z** with "**No `t → Z` conversion** applied to a MixedLM statistic"
  > (`metadata["t_to_z_applied"] is False`).  The ratio is now referenced to a
  > `t` distribution with the documented between-within degrees of freedom and
  > converted to `Z` (`t_to_z_applied is True`); the raw asymptotic ratio is
  > retained as `wald_ratio_asymptotic` and is **never** handed to inference.
* A voxel that fails to converge, raises, or returns a non-finite estimate is
  **masked and reported** — never converted to `t = 0` / `p = 1`.
* The large-sample approximation is labelled in
  `metadata["approximation_labels"]` and `metadata["large_sample_warning"]`.
* `metadata["n_subjects_by_group"]` counts **distinct subjects per
  experimental group** (never a `{subject: 1}` placeholder).  It is `None` when
  the per-row experimental labels were not supplied, and
  `metadata["n_subjects_by_group_available"]` records which case applies.
  `run_voxel_model` always supplies them from the compiled analysis table.
* `metadata["rows_per_subject"]` always reports the random-effect grouping
  (the subject identifier), and `metadata["n_rows_by_group"]` the row counts
  per experimental group.
* `_fit_mixedlm_one` is the single seam a test monkeypatches to exercise
  non-convergence and fitter errors.

### `ols` / `ancova`

* Per-voxel OLS with `df = N - rank(design)` and `t = effect / se`.
* Rank, residual df, constant response and zero variance are re-checked **at
  every voxel**; `rank_per_voxel` and `df_per_voxel` are returned.
* A constant / zero-variance response or design is **invalid and masked**.
* For `ancova` the baseline column(s) are **rebuilt at every voxel** from the
  per-voxel baseline map values, the declared centering / scaling policy is
  recomputed per voxel, and a constant / non-finite baseline masks the voxel.
  The compile-time scalar baseline column is a cohort pre-check only and is
  never used as the regressor.

### `pooled_delta_t` — validated two-group delta

* Independent **pooled (equal-variance)** t on `post - pre`,
  `df = n1 + n2 - 2`.  Deliberately not Welch.
* Group minimum is 2 per group; a smaller group is a hard error.
* A zero pooled variance is **invalid**, never a null result.

**Cell-weight validation.**  A contrast on this path must be exactly two cells
naming only the grouping variable, with

* finite weights;
* exactly one positive and one negative cell;
* **equal magnitude** on the positive and the negative side;
* weights that **sum to zero**.

So `(+1, -1)` and `(+2, -2)` are both accepted, while `(+2, -1)`, `(+1, +1)`,
`(-1, -1)`, a zero weight, a non-finite weight and a contrast of a level with
itself are all rejected with an actionable `VoxelEngineError`.

**The statistic is always `effect / se`.**  `effect` and `se` are both scaled
by the same positive weight and `t` is then *derived* as `effect / se` — a
pre-computed `t` is never multiplied by the weight.  The `t` and the `Z` are
therefore **invariant to any zero-sum rescaling**: `(+1, -1)` and `(+2, -2)`
give the identical `t` and `Z`, while `effect` and `se` scale by 2.  The weight
actually used is recorded in `metadata["contrast_weights"]`.

### t → Z

`t_to_z` evaluates the Student survival function in **log space** (clipped to
the double-subnormal floor) and inverts the normal survival function, so an
extreme `|t|` cannot underflow.  It is not a bare normal approximation of
`t`.  `NaN` stays `NaN`; `±inf` maps to `±MAX_ABS_Z`.

## Run module API

```python
from neuconn_app.utils.group_voxel_run import (
    RUN_LAYOUT_VERSION, RESERVED_RUN_DIR_NAMES,
    VoxelRunError, VoxelInputs,
    build_contrast_specs, build_baseline_columns,
    load_voxel_inputs, run_voxel_model, write_run_outputs,
)
```

`load_voxel_inputs(compiled, map_paths, mask_path, *, nonfinite_policy="error")`

* loads **only** the map ids named in the compiled analysis table (no glob, no
  directory scan); an extra unlisted map is never read;
* requires a non-empty, finite 3-D mask; every map must match the mask shape
  and affine;
* rejects a map id used by more than one analysis row (the ANCOVA baseline is
  by construction the same row's pre map, which is allowed);
* `nonfinite_policy="error"` (default) refuses a run with non-finite in-mask
  values; `"mask"` lets the engine mask those voxels instead.  Nothing is ever
  imputed or zero-substituted;
* response unit: `session` stacks the session rows, `delta` is `post - pre`,
  `subject_mean` is the deliberately implemented `(post + pre) / 2`;
* ANCOVA baseline values come from `baseline_map_id` (the same subject's pre
  map on the same grid);
* input SHA-256 hashes are recorded.

`write_run_outputs(run_dir, compiled, inputs, result, *, allowed_root, overwrite=False, extra_metadata=None)`

* `allowed_root` is **required**: the resolved run directory must be contained
  in it (containment is checked on the resolved paths, so `..` segments and
  symlinks cannot escape).  There is no default derivatives root;
* an **existing, non-empty run directory is refused by default**; replacing a
  run requires an explicit `overwrite=True`;
* with `overwrite=True` only this module's own known artifacts are removed
  (`KNOWN_RUN_FILES`, `model_outputs/<contrast>/` and
  `ptfce_outputs/<contrast>-<direction>/`); an unexpected file or
  sub-directory aborts the replacement instead of being deleted, so a re-run
  with fewer contrasts can never leave a stale `model_outputs/<contrast>`
  directory behind and unrelated content is never removed;
* refuses a run directory where **any** path component is one of
  `RESERVED_RUN_DIR_NAMES` (`randomise_outputs`, `lmm_outputs`,
  `randomise_logs`) — checking only the basename would still allow a nested
  legacy path such as `.../randomise_outputs/custom_run`;
* re-validates **every** contrast name as a safe single path component
  (`^[A-Za-z0-9][A-Za-z0-9_.-]*$`) **before** any directory or file is
  created, so `../../escape` cannot escape the run directory;
* writes every file atomically (temp file + `os.replace`) — JSON, NIfTI **and
  TSV** (`analysis_rows.tsv`, `design.tsv`, `contrasts.tsv`) — and leaves no
  `.tmp` leftovers;
* records `n_valid_voxels`, `n_excluded_voxels` and `exclusion_fraction` in
  `validation.json` and `status.json`.

## Run layout

```
<run_dir>/
    model_spec.json          ModelSpec payload
    compiled_model.json      full CompiledModel payload
    analysis_rows.tsv        exact analysis table
    design.tsv               named fixed-effect design
    contrasts.tsv            named contrasts and their weight vectors
    validation.json          errors / warnings / diagnostics / hashes / engine metadata
    status.json              run status (atomic)
    model_outputs/<contrast>/
        effect.nii.gz
        se.nii.gz
        statistic.nii.gz     t (OLS / ANCOVA / pooled) or the retained raw
                             asymptotic Wald ratio (MixedLM)
        zstat.nii.gz         the Z map consumed by pTFCE / FDR; for MixedLM
                             this is the wald_ratio_df_corrected Z
        valid_mask.nii.gz
        failure_mask.nii.gz
        df.nii.gz            per-voxel residual df (OLS / ANCOVA only)
        converged_mask.nii.gz  MixedLM only
        z_asymptotic.nii.gz  retained wald_ratio_asymptotic (MixedLM only)
        contrast_df.nii.gz   the per-contrast df used for the corrected Z
        optimizer_method.nii.gz  per-voxel optimizer code (MixedLM only)
        contrast_metadata.json
        inference_metadata.json  written by the Stage 3 inference step
    ptfce_outputs/<contrast>-<direction>/   written by the pTFCE adapter
```

`randomise_outputs`, `lmm_outputs` and `randomise_logs` are reserved directory
names: a custom model run refuses to write into the legacy trees.  Writes are
atomic (temp file + `os.replace`) and never delete unrelated files.

Every payload — `validation.json`, `status.json`, each `contrast_metadata.json`,
each pTFCE `metadata.json` / `status.json` and, since the post-Stage-4
correction, each FDR `inference_metadata.json` — carries the calibration stamp
`NOT CALIBRATED` / `exploratory`.

> **Run status, corrected after Stage 4.**  `write_run_outputs` writes
> `status.json` with `status = "ok"` once the model outputs are complete, i.e.
> before any inference step.  `group_voxel_pipeline.execute_plan` now records
> the inference outcome in the same file: `status` stays `ok` with
> `inference_status = "ok"`, or becomes `partial` with
> `inference_status = "failed"` / `"refused"` plus `inference_failure_reason`.
> The writer itself was not redesigned; a process killed between the model
> write and the end of inference still leaves the writer's original
> `status.json`.

## pTFCE adapter

```python
from neuconn_app.utils.group_ptfce_adapter import (
    PTFCE_ADAPTER_VERSION, PINNED_PTFCE_VERSION,   # "group-ptfce-adapter/2", "0.2.2.1"
    REQUIRED_OUTPUTS, PTFCEConfig, PTFCEAdapterError,
    MIN_RESEL_COUNT, WARN_RESEL_COUNT,              # 1.2, 10.0
    FWE_P2Z_Z_MIN, FWE_P2Z_Z_MAX, FWE_P2Z_MAX_TARGET,
    fwe_z2p, fwe_p2z, parse_smoothest, check_resel_count,
    run_ptfce_one_sided, is_complete,
)
```

> **Superseded (Stage 4 and the post-validation correction).**  The adapter
> version is now `group-ptfce-adapter/2`: a resel count below
> `MIN_RESEL_COUNT = 1.2` is **refused** (never clamped) before the R step and
> one below `WARN_RESEL_COUNT = 10.0` is warned; every output carries the
> research / calibration stamp; and `fwe_p2z` refuses a FWER target that has no
> solution at or above `Z = 2`.  The no-solution boundary is the value the
> formula actually reaches there — `exp(-2) * 3` =
> `FWE_P2Z_MAX_TARGET` (`0.4060058497098381`) — **not** the `0.5` that used to
> guard it; a target in `(FWE_P2Z_MAX_TARGET, 0.5]` (e.g. `resel_count = 1.2`
> with `fwep = 0.06`) used to be accepted and solved to a threshold collapsed
> onto the `Z = 2` search floor, and is now refused.  Equality at the boundary
> is accepted; one ULP above is refused; no tolerance band is applied.  The
> adapter version was deliberately **not** bumped for that correction, so a
> directory written by the old guard can still be resumed by `is_complete`
> when the three hashes match.

`run_ptfce_one_sided(z_path, mask_path, out_dir, config, *, allowed_root,
contrast, input_z_hash, model_hash, cohort_hash, direction, source_contrast,
extra_metadata, force, runner)`

* `allowed_root` is **required**: the resolved output directory must be
  contained in it (resolved containment; a symlink is refused);
* `input_z_hash`, `model_hash` and `cohort_hash` are **required** keyword
  arguments, never optional.  The caller recomputes them from the current
  input map, model and cohort, so a resume can never reuse a stale correction;
  `is_complete` requires all three expected hashes as well;
* `PTFCEConfig.resolved()` makes every tool path absolute: the default R
  script resolves from **this module's location** (the repository root), never
  from the current working directory, and `rscript` / `smoothest` are resolved
  with `shutil.which` (a name that cannot be found is kept verbatim so the
  command fails loudly).  The metadata records the resolved config;
* Runs **only** FSL `smoothest` and `Rscript script/run_ptfce_map.R`.  It
  **never** runs `randomise`: both command lists are passed through
  `_reject_randomise`, and the metadata records `randomise_used: False`.
* Commands are built as argument lists (no shell); stdout/stderr are captured
  to `rscript.log` / `smoothest.txt`; a non-zero exit fails the run.
* Rejects: non-finite in-mask Z, empty mask, shape / affine mismatch, invalid
  `DLH` / `VOLUME` / `RESELS`, an invalid resel count, and a pTFCE version
  that does not match the pin.  **No zero substitution.**
* Direction: `positive` uses the map as-is; `negative` runs on a **sign-flipped
  copy** with `sign_flip = -1` and `source_contrast` recorded.  No two-sided
  pTFCE map is ever invented.
* `contrast` and `source_contrast` are validated as safe single path
  components before anything is written (the caller derives
  `ptfce_outputs/<contrast>-<direction>` from them).
* Excluded / failed voxels must be **outside the pTFCE mask itself**.
* Writes `zstat_input.nii.gz`, `smoothest.txt`, `smoothest.json`,
  `rscript.log`, `summary.tsv`, `enhanced_z.nii.gz`, `enhanced_p.nii.gz`,
  `enhanced_z_fwer_p.nii.gz`, `significant_mask.nii.gz`, `metadata.json`,
  `status.json` — all atomically.
* Metadata records input / model / cohort hashes, tool and package versions,
  alpha, contrast sign, smoothness / resels, timing, and the correction scope:
  **analytic / parametric GRF FWER within this single map only — not an
  empirical / permutation correction and not jointly corrected across maps,
  seeds or contrast directions.**
* Resume: `is_complete` trusts a directory only when `status.json` and
  `metadata.json` report `ok`, carry the current adapter and pinned package
  version, match **all three** expected input / model / cohort hashes (all
  three are required arguments, and both payloads are checked), and every
  required output exists.  A rerun removes **only** its own artifacts.
* Metadata records `mask_voxel_count` and an explicit `resel_scope`: the
  smoothness / resel estimate describes **this one-sided map with exactly this
  pTFCE mask** — **the run's brain mask AND the engine valid mask** — and is
  not shared with any other map, seed or contrast direction.  The wording is
  deliberately not dilated-mask-specific: the adapter must describe whatever
  mask the run actually handed it, and an invalid voxel is outside the pTFCE
  mask rather than zero-substituted.

`script/run_ptfce_map.R` is the generic one-map script derived from
`script/run_motor_ptfce_map.R`: no motor names, no study paths, `pTFCE` pinned
to `0.2.2.1` (enforced), NaN inside the mask refused unless `ALLOW_NAN=1` is
set for diagnostics (the Python adapter never sets it).

The reusable numerical helpers (`fwe_z2p`, `fwe_p2z`, `parse_smoothest`) are
re-implemented in the generic adapter rather than imported from the motor
script, so the generic path has no dependency on motor data or motor paths.

## Statistical references used by the tests

| Quantity | Independent reference |
|---|---|
| OLS effect / SE / t / df | `statsmodels.OLS` |
| ANCOVA with per-voxel baseline | per-voxel `statsmodels.OLS` on a design rebuilt from the voxel baseline values |
| ANCOVA `group:baseline` interaction | per-voxel `statsmodels.OLS` with the interaction column rebuilt from the voxel baseline |
| pooled two-group delta t | `scipy.stats.ttest_ind(..., equal_var=True)` (and shown to differ from Welch) |
| MixedLM Wald ratio | `statsmodels.formula.api.mixedlm(...).fit(reml=True, ...)` (the optimizer method is the recorded fallback chain, not a single `lbfgs` call) |
| MixedLM df-corrected Z | `t_to_z(ratio, df)` against an independent `t → Z` conversion |
| t → Z | `sign(t) * norm.isf(t.sf(|t|, df))` |
| compiled session design | `patsy.dmatrix` treatment-coded formula design |
| `fwe_p2z` threshold | the R package reference value `4.86735534667969` at `resel = 292019 / 111.183`, and an independent `scipy.optimize.brentq` root of the same closed form |
| `fwe_p2z` no-solution boundary | `exp(-2) * 3` evaluated independently with `math.exp` (the value the formula reaches at `Z = 2`) |
| `fwe_z2p` | the closed-form `resel * 0.11694 * exp(-Z²/2) * (Z² − 1)` for `Z ≥ 2` |

## Known limitations

* The OLS / ANCOVA and MixedLM paths loop over in-mask voxels in Python.  This
  is correct and fully masked but is not vectorised; a whole-brain run will
  need chunking or an HPC array job.  Stage 3 added a deterministic chunked
  path (`run_voxel_model_chunked`) that bounds memory but **not** total time.
* `subject_mean` is implemented as the plain `(post + pre) / 2` mean of the two
  declared sessions.  No other aggregation is supported.
* The MixedLM path fits one voxel at a time.

  > **Superseded (Stage 4).**  It is no longer "a single optimizer (`lbfgs`,
  > REML)": the default is the recorded fallback chain
  > `bfgs -> powell -> nm`.  A voxel whose random-effect variance collapses to
  > the boundary is masked as `boundary_fit` under the deterministic
  > profiled-REML rule; a statsmodels singular matrix is masked as
  > `singular_fit`; a voxel where every optimizer raised is `optimizer_error`.
  > All are reported, never hidden, and all are distinct from the generic
  > `fit_error`.
* Satterthwaite / Kenward-Roger degrees of freedom are **not** implemented;
  the between-within rule is a documented approximation.
* pTFCE is one-sided and within-map only.  There is no two-sided map and no
  joint correction across maps, seeds or contrast directions.
* No automatic R package installation.
* **Nothing here is calibrated.**  Every estimator and every inference method
  of this engine is stamped `NOT CALIBRATED` / `exploratory`; the MixedLM path
  additionally requires an explicit research acknowledgement.  No real-cohort
  run is enabled.

## Stage 3 integration points

Implemented — see [`group-custom-voxel-stage3.md`](group-custom-voxel-stage3.md).

1. A Streamlit page collects the `ModelSpec`, compiles it with
   `compile_model_strict`, and shows `errors` / `warnings` /
   `diagnostics` (including the practical warnings and the baseline pre-check
   markers).
2. The page resolves `map_id → path` for the compiled analysis table and calls
   `load_voxel_inputs` (surfacing `VoxelRunError` messages verbatim).
3. `run_voxel_model` + `write_run_outputs` produce the run directory; the page
   reads `validation.json`, `status.json` and each
   `model_outputs/<contrast>/contrast_metadata.json`.
4. For `inference="ptfce"` the pipeline checks
   `compiled.inference_plan["ptfce_compatible"]`, then calls
   `run_ptfce_one_sided` once per **direction** into
   `ptfce_outputs/<contrast>-<direction>/`, using the intersection of the run's
   brain mask and the engine `valid_mask` so excluded voxels stay outside it.
5. The viewer renders `zstat.nii.gz` / `enhanced_z.nii.gz` /
   `significant_mask.nii.gz` with the correction-scope label taken from the
   pTFCE metadata.

## Privacy gate

```bash
python script/privacy_scan.py --scan-ports --gate --paths \
  neuconn_app/utils/group_voxel_model_engine.py \
  neuconn_app/utils/group_voxel_run.py \
  neuconn_app/utils/group_ptfce_adapter.py \
  script/run_ptfce_map.R \
  tests/test_group_voxel_model_engine.py \
  tests/test_group_voxel_run.py \
  tests/test_group_ptfce_adapter.py \
  docs/developer/group-voxel-model-engine.md
```

The CI workflow lists every Stage 1 / 2 / 3 source, test and doc.

> `script/hpc_submit_group_level.py` **is** in the privacy-gate list.  It used
> to carry pre-existing absolute-user-path defaults (`DEFAULT_PROJECT_DIR` /
> `DEFAULT_REMOTE_PROJECT_DIR`) that predate this work; those constants have
> since been removed in a separately reviewed change, both project roots are
> now mandatory and explicit, and the file is clean.  The `custom_voxel` route
> added by Stage 3 never used them and has no default of its own.

Tests use tiny `4x4x4` synthetic NIfTIs, synthetic identifiers outside the real
study range, no real paths, no real data and no ports.

## Checks

```bash
python -m pytest tests/test_group_model_spec.py tests/test_group_voxel_model_engine.py \
  tests/test_group_voxel_run.py tests/test_group_ptfce_adapter.py -q
```

The optional real-tool integration tests are marked `integration` and are
skipped unless `LONGEVITY_PTFCE_R_INTEGRATION=1` is set explicitly; normal CI
never launches R or FSL.

The integration fixture is a **20³ sphere with a smooth Gaussian blob**
(≈2 100 in-mask voxels), not the four-voxel mask used by the mocked tests: a
four-voxel mask gives FSL `smoothest` no usable smoothness estimate, so `DLH`
comes back unusable and pTFCE produces NaNs inside the mask.  The fixture is
fully synthetic — no study data, no real subject, no real path.

Optional environment overrides (no installation is ever performed):

| Variable | Meaning |
|---|---|
| `LONGEVITY_PTFCE_R_INTEGRATION` | `1` enables the opt-in tests |
| `LONGEVITY_PTFCE_R_LIBRARY` | R library directory; defaults to `tmp/Rlibs` when it exists |
| `LONGEVITY_PTFCE_SMOOTHEST` | `smoothest` executable; defaults to `$PATH` then `~/fsl/share/fsl/bin/smoothest` |
