# Custom voxelwise group model — Stage 4 statistical / safety remediation

**Status:** Stage 4.  Remediates the `builder-deep-auditor` BLOCK on the Stage 3
custom voxelwise group model.
**No real study data, no real subject identifier, no HPC job, no real analysis,
no app restart and no commit were involved in this stage.**

| Artifact | Path |
|---|---|
| Numerical engine (df correction, optimizer chain, boundary rule) | `neuconn_app/utils/group_voxel_model_engine.py` |
| Research gate + calibration stamp | `neuconn_app/utils/group_voxel_research_gate.py` **(new)** |
| pTFCE small-mask guards | `neuconn_app/utils/group_ptfce_adapter.py` |
| Manifest / session-metadata joins, gate, merge | `neuconn_app/utils/group_voxel_pipeline.py` |
| New run-layout outputs | `neuconn_app/utils/group_voxel_run.py` |
| Engine / inference identity in `model_hash` | `neuconn_app/utils/group_model_spec.py` |
| CLI flags | `script/group_custom_voxel_stats.py` |
| UI controls | `neuconn_app/utils/group_voxel_builder_ui.py` |
| Tests | `tests/test_group_voxel_stage4.py` **(new)**, `tests/test_group_custom_voxel_cli.py`, `tests/test_group_voxel_model_engine.py`, `tests/test_group_voxel_pipeline.py`, `tests/test_group_ptfce_adapter.py`, `tests/test_group_model_spec.py` |
| Validation evidence | `docs/developer/group-custom-voxel-stage4-evidence.json` |

Version bumps: `ENGINE_VERSION` `group-voxel-engine/1 -> /2`,
`PTFCE_ADAPTER_VERSION` `group-ptfce-adapter/1 -> /2`,
`PIPELINE_VERSION` `group-voxel-pipeline/1 -> /2`.

---

## 1. MixedLM Wald small-sample inflation — explicit df correction

### Rule (`between_within_random_intercept`)

For a random-intercept model, with

* `p_between` = number of design columns **constant within every subject**
  (the intercept is always between);
* `p_within` = number of design columns that **vary within a subject**
  (a between x within interaction column varies within a subject, so it consumes
  a within-subject parameter);

```
df_between = n_subjects_used - p_between
df_within  = n_rows_used    - n_subjects_used - p_within
```

`used` counts **complete subjects only**.  A subject is complete when it
contributes a row for every declared session.  When the per-row session labels
are not supplied the conservative fallback keeps only the subjects with the
maximum observed row count.  Dropping an incomplete subject can only *lower*
df, so the rule is conservative under imbalance, and `n_subjects_total`,
`n_subjects_used`, `n_subjects_dropped_incomplete`, `dropped_subjects`,
`n_rows_total`, `n_rows_used`, `p_between`, `p_within`, `p_interaction`,
`df_between`, `df_within`, `column_scopes` and `completeness_rule` are all
recorded in `metadata["df_report"]`.

Per contrast:

| contrast touches | df | class |
|---|---|---|
| only between-subject columns | `df_between` | `between` |
| only within-subject columns | `df_within` | `within` |
| both, or a between x within interaction column | `min(df_between, df_within)` | `interaction` |

A contrast whose `df <= 0` is a **hard `VoxelEngineError`** — the run is
refused, never silently reported.  A contrast with `df < 10` is flagged
(`metadata["small_df_contrasts"]`, `contrast_metadata.json`
`small_df_warning`).

A component variable whose own main-effect column cannot be located in the
compiled `design_column_specs` is treated as *both* between and within, and
therefore forces the conservative `interaction` class.  An unknown scope is
never assumed to be the cheap one.

### What is retained and what is handed downstream

| field | name | meaning |
|---|---|---|
| `effect`, `se` | — | unchanged GLS fixed-effect contrast estimate / standard error |
| `statistic` | `wald_ratio_asymptotic` | the **retained raw asymptotic** Wald ratio; never handed to inference |
| `z_asymptotic` | `wald_ratio_asymptotic` | the retained raw asymptotic Wald ratio expressed as a normal Z (identical to `statistic`) |
| `corrected_statistic` | **`wald_ratio_df_corrected`** | the same ratio, now referenced to `t(df)` |
| **`z`** | **`wald_ratio_df_corrected`** | the **df-corrected Z** — `t_to_z(ratio, df)` — and the **only** map handed to pTFCE / FDR |

Every payload states the scope explicitly, so there is no ambiguity about which
Z reached inference:

* `contrast_metadata.json` carries `statistic_name`, `statistic_scope`
  ("retained raw asymptotic reference; NOT the map handed to inference"),
  `corrected_statistic_name`, `z_map_statistic`, `z_map_file` and `z_map_is`.
* `inference_metadata.json` (FDR and pTFCE) carries `z_map_statistic` and
  `z_map_file`.
* `engine_metadata` carries `statistic` (downstream), `statistic_scope`,
  `retained_asymptotic_statistic` and `retained_asymptotic_scope`.
* The read-only results panel (`group_custom_run_results`) renders
  `z_map_statistic`, the `z_map_is` sentence and the per-contrast df.

`metadata["t_to_z_applied"]` is now `True` for MixedLM (it was `False` in
Stage 3) and `metadata["asymptotic_fields_retained"]` is `True`.
**No direct normal Z reaches pTFCE any more.**

On disk, per contrast: `statistic.nii.gz` (retained asymptotic Wald),
`zstat.nii.gz` (df-corrected Z, consumed downstream), `z_asymptotic.nii.gz`,
`contrast_df.nii.gz` (the constant per-contrast df map) and, for MixedLM,
`optimizer_method.nii.gz`.

### Identity

`model_hash` now additionally pins `engine_version`, `mixedlm_df_rule` and
`research_gate_version`, so a run produced by the Stage 3 engine can never be
resumed or mistaken for a current one.

### Not implemented, deliberately

Satterthwaite / Kenward-Roger degrees of freedom are **not** implemented.  The
between-within rule is a documented approximation and is labelled as such
everywhere.

---

## 2. Research gate — default OFF, outputs stamped NOT CALIBRATED

`neuconn_app/utils/group_voxel_research_gate.py` defines:

* `GATED_ESTIMATORS = {"mixedlm"}` and the derived
  `GATED_COMBINATIONS = {("mixedlm", "none"), ("mixedlm", "fdr"),
  ("mixedlm", "ptfce")}` — **every** MixedLM run is gated, whatever the
  inference method.  The gate is not limited to the pTFCE path because the
  MixedLM statistic itself is the uncalibrated quantity: restricting the gate
  to pTFCE would let the same uncalibrated statistic through an uncorrected or
  FDR-corrected path without any acknowledgement;
* `assert_research_gate(estimator, inference, acknowledged)` — accepts **only**
  the boolean `True`; a truthy string or an integer is refused;
* `CALIBRATION_STATUS = "NOT CALIBRATED"` — stamped into `validation.json`,
  `status.json`, every `contrast_metadata.json`, every pTFCE `metadata.json` /
  `status.json` and every preview / execution summary.

Defaults are OFF everywhere:

| surface | control | default |
|---|---|---|
| CLI | `--research-acknowledgement` | `False` |
| UI | "I acknowledge this path is research only and not calibrated" | unchecked |
| `VoxelPlan.research_acknowledged` | — | `False` |

Without the acknowledgement **every** MixedLM plan — `inference` `none`, `fdr`
and `ptfce` alike — is refused at construction **and** again at execution.  The
error carries the exact acknowledgement text.  The acknowledgement control
remains an **ordinary** control: it is not classified high-risk.

Even with the acknowledgement, the labels stay honest: the MixedLM path is
always described as a large-sample approximation with an approximate
between-within df correction, and the ANCOVA / pooled paths stay
`parametric / approximate / exploratory`.

`RESEARCH_GATE_VERSION` was bumped to `group-voxel-research-gate/2` because
the gated scope changed; `model_hash` pins it, so a run produced under the
narrower gate can never be resumed or mistaken for a current one.

**Passing the synthetic validation below does not clear the stamp.**  The
validation is synthetic-only; a real-cohort-like residual-smoothness /
dilated-MNI validation is still outstanding and no real use is enabled by this
stage.

---

## 3. Small-mask pTFCE guards

* `MIN_RESEL_COUNT = 1.2` — a smoothest-derived resel count below this is
  **refused** (`PTFCEAdapterError`), never clamped.  The check runs **before**
  the R step.
* `WARN_RESEL_COUNT = 10.0` — below this the run proceeds but records
  `resel_guard.warn = true` and a `warnings` entry in the pTFCE metadata.
* `fwe_p2z` can **never** return `0`: a degenerate FWER target that has no
  solution at or above `Z = 2` raises instead of returning a permissive
  threshold.
* **The no-solution boundary is the value the formula actually reaches at
  `Z = 2`, not `0.5`.**  `fwe_p2z` bisects
  `exp(-Z^2/2) * (Z^2 - 1) = fwep / (resel * 0.11694)` on `[2, 100]`; on that
  domain the left-hand side is strictly decreasing, so a solution exists **iff**
  the target is at most `exp(-2) * 3 = 0.4060058497098381`
  (`FWE_P2Z_MAX_TARGET`).  The earlier guard compared the target against `0.5`,
  which is **above** the real boundary: every target in
  `(0.4060058497098381, 0.5]` was accepted and silently solved to a threshold
  collapsed onto the `Z = 2` search floor — a permissive threshold that is not
  a solution at all.  The representative case is `resel_count = 1.2` with
  `fwep = 0.06` (target `0.4276`): it used to return a threshold of ~`2.0` and
  is now refused.
  * Floating-point handling: `p` is a single float64 division and
    `FWE_P2Z_MAX_TARGET` is evaluated with the same operations, in the same
    order, as the bisection body at `z = 2.0`, so the comparison is exact and
    **no tolerance band is applied**.  Equality at the boundary is accepted
    (it solves to `Z` at the search floor), one ULP below is accepted, and one
    ULP above is refused.
  * Every other guard is unchanged: a non-finite / non-positive resel count, a
    FWER level outside `(0, 1)` and a non-finite / non-positive target still
    raise.
  * `PTFCE_ADAPTER_VERSION` was deliberately **not** bumped for this
    correction, so the resume contract is unchanged.  Residual consequence: a
    pTFCE directory written by the old guard for a target in
    `(0.4060058497098381, 0.5]` still carries `group-ptfce-adapter/2` and can
    therefore still be resumed by `is_complete` when the input / model / cohort
    hashes match.  Deleting such a directory (or bumping the adapter version
    under reviewer authorisation) is the only way to invalidate it.
* The `resel_scope` wording names
  **the run's brain mask AND the engine valid mask** — it is not
  dilated-specific, because the adapter must describe whatever mask the run
  actually handed it.
* Every pTFCE metadata payload carries `grf_limitation`, stating that the
  analytic / parametric GRF approximation is a higher-order approximation that
  is inaccurate for very small search volumes, very low smoothness and near the
  mask boundary, that it is not an empirical / permutation correction, and that
  **no unvalidated modification of the published formula is applied**.

---

## 4. Optimizer policy

`MixedLMPolicy` is now an **ordered fallback chain**:

```
default:  bfgs -> powell -> nm
advance:  on exception | non-convergence | non-finite estimate
```

* The method that produced each accepted fit is recorded per voxel
  (`optimizer_method_per_voxel`, written as `optimizer_method.nii.gz`) with
  `metadata["optimizer_method_codes"]` mapping codes back to names.
* `metadata["optimizer_attempts"]`, `["optimizer_successes"]`,
  `["optimizer_failures"]` and `["optimizer_method_used"]` give the per-method
  counters; the chunked merge recomputes all of them from the merged arrays.
* `MixedLMPolicy.single_method(method)` keeps an explicit single-optimizer
  policy for **diagnosis only**; it is always recorded as
  `chain_policy = "single_method_diagnostic"` / `single_method_diagnostic = true`.
* `lbfgs` is no longer the default (it produced 43 % optimizer-exception
  voxels on a well-specified synthetic model).

### Failure labelling

| reason | meaning |
|---|---|
| `optimizer_error` | **every** optimizer in the chain raised. An optimizer exception is never `singular_fit`. |
| `nonconverged` | the chain produced fits but none converged |
| `singular_fit` | a converged fit whose fixed-effect **covariance step** raised `LinAlgError` |
| `boundary_fit` | see below |
| `nonfinite_estimate` | a converged fit with a non-finite parameter or covariance |
| `fit_error` | an exception escaping the fitter seam entirely |

### Boundary classification — deterministic, optimizer-independent

A voxel is `boundary_fit` when **both** hold:

1. the fitted random-effect variance is numerically on the boundary
   (`max|cov_re| <= BOUNDARY_RE_TOL * max(1, var(y))`); **and**
2. the **profiled REML log-likelihood** at the fitted variance ratio does not
   exceed the **same objective evaluated at ratio 0** by more than
   `BOUNDARY_LOGLIK_TOL = 1e-6`.

The objective is `_reml_profile_loglik(y, design, groups, lam)` — the exact
REML log-likelihood of a random-intercept model with the residual variance
profiled out, computed in closed form block by block.  It is verified against
`statsmodels`' own `llf` to ~1e-14 in
`test_profiled_reml_objective_matches_statsmodels_llf`.  Because **both** sides
of the comparison are evaluations of one objective, no additive constant can
differ between them and the verdict cannot depend on where an optimizer
happened to stop.

The chain does **not** shop for a non-boundary optimizer: a boundary fit is
masked and the reason is reported.  An optimizer that never converges never
reaches the boundary check at all, so the *reason label* may legitimately
differ between optimizers — what must never differ is **validity**, and the
test `test_boundary_classification_never_depends_on_the_optimizer` asserts
exactly that across `bfgs` / `powell` / `nm`.

---

## 5. Session covariates

| requirement | implementation |
|---|---|
| preserve all manifest columns | `load_map_manifest` no longer drops non-identifier columns; identifier / duplicate-map-id / empty-path validation is unchanged |
| subject metadata joined by subject | unchanged, duplicate subject ids still refused |
| session values joined by `(subject, session)` | new optional `--session-metadata` / `build_plan(session_metadata=...)`; a duplicate `(subject, session)` key is refused |
| duplicate keys refused | both joins refuse duplicates with an actionable message |
| same-name conflicting values refused | `_refuse_conflicting_values` compares every shared column row by row and refuses on any disagreement, naming the first conflicting rows |
| missing values complete-case reported | unchanged; a missing session covariate produces an `ExclusionRecord`, never an imputation |
| constant vs varying declarations verified | `subject_constant=True` that varies is still an **error** (`covariate_not_constant_within_subject`); a `temporal_scope='session'` covariate that is constant inside every subject is now a **warning** (`session_covariate_constant_within_subject`), because it is really a between-subject column |
| values written to `analysis_rows.tsv` | verified end to end |

`tests/test_group_custom_voxel_cli.py` covers the whole path with a genuinely
session-varying `mean_fd`: manifest columns preserved, analysis-table values,
written `analysis_rows.tsv`, the `within` df classification of the FD slope,
conflicting same-name columns, duplicate `(subject, session)` keys, missing
values, a `subject_constant` violation and a session covariate that never
varies.

The UI gains a "Session-level metadata table (TSV/CSV, optional)" path input;
the CLI has `--session-metadata`.  Both are additive.

---

## 6. Documentation corrections

`docs/developer/group-custom-voxel-stage3.md` has been corrected:

* the **any-direction** nominal level is **10 %**, not 5 % (two one-sided
  directions at 5 % each; the two directions of one run are the same map
  sign-flipped and are therefore not independent, so 10 % is an upper bound on
  the nominal any-direction rate, not an exact value);
* the ANCOVA any-direction Wilson interval `[0.026, 0.159]` **also contains
  10 %**, so at n = 60 it is not distinguishable from the any-direction
  nominal either;
* no calibration claim is made anywhere.

---

## 7. Pre-registered fresh synthetic validation

**This section is narrative-reported as having been written and committed to
the repository BEFORE any validation run was started.**  The criteria are
stated as fixed; they are not to be tuned to make a run pass, and if a
criterion fails the failure is reported as a failure.

> **Qualification — this is a narrative claim, not an independently
> established fact.**  The ordering above is asserted by this document and is
> echoed by `pre_registration.written_before_running: true` in
> `docs/developer/group-custom-voxel-stage4-evidence.json`, but the current
> repository state does **not** independently establish it: there is no
> immutable, independently verifiable record (timestamped artefact, external
> log, signed commit) proving that the criteria below were fixed before the
> runs were executed, and the evidence file is a generated artefact of the same
> repository.  Read the criteria and the results as *reported by this
> repository*, not as verified pre-registration.  **No number in this section
> has been backfilled, re-derived or adjusted after the fact**, and none may
> be: if a value is missing from the evidence file it stays missing and is
> listed as an omission rather than filled in.

### Design

* **Pilot-design synthetic smooth mask**: 20x20x20 grid, 2 mm, spherical mask
  (3112 voxels), spatially smooth noise (Gaussian sigma 1.5 voxels) — the same
  geometry the Stage 3 pilot used.
* **Known effects**: a smooth Gaussian blob (sigma 2 voxels, amplitude 3.0) at
  voxel `(6, 10, 9)` planted in the Walking POST maps only.
* **Seeds**: 200 **fresh** seeds per estimator, never reused from the Stage 3
  pilot (Stage 3 used seeds 1000–1059 for ANCOVA and 2000–2039 for MixedLM).
* **Estimators**: `mixedlm`, `ancova`, `pooled_delta_t` (repeated null for the
  pooled path is new in this stage — Stage 3 ran it only once).
* Every run goes through the shipped CLI
  `script/group_custom_voxel_stats.py` (compile -> engine -> effective mask ->
  FSL `smoothest` -> R pTFCE 0.2.2.1), both one-sided directions, with the
  external-tool JSON derived from `external_tools` in the project
  configuration.
* A separate **random-slope stress set** is reported but is **not** pass/fail.

### Acceptance criteria (fixed in advance)

| # | criterion | threshold |
|---|---|---|
| C1 | any-direction runs with >= 1 FWER-significant voxel, out of 200 | **<= 12** (exact 95 % upper bound of 12/200 is ~9.5 %, i.e. below the 10 % any-direction nominal) |
| C2 | per-direction runs with >= 1 FWER-significant voxel, out of 200 | **<= 9** each direction |
| C3 | pooled null: fraction of valid voxels with `|Z| > 1.96` | **between 4.5 % and 5.5 %** |
| C4 | planted effect | recovers the **correct sign and location** (largest effect at the blob centre, significant cluster centroid within 2 voxels) |

Reported alongside every criterion: Wilson 95 % intervals and exact
(Clopper-Pearson) intervals as appropriate, the Monte-Carlo standard error, the
optimizer policy actually used, the per-method attempt / success / failure
counts, and the failure fractions.

### Explicitly NOT covered

* **Real-cohort-like residual smoothness / dilated-MNI validation remains
  required before any real run and is NOT done here.**
* The null data are smooth **by construction**, so the GRF smoothness estimate
  may not represent real data.
* Passing these criteria does **not** clear the `NOT CALIBRATED` stamp and
  does **not** enable a real analysis.

### Parallelism

One run is timed first, then a conservative **<= 4** parallel workers are used.
All build / test / R / FSL jobs go through the heavy helper.

### Results

Run on 2026-12-17 through `tmp/scripts/stage4_validation.sh` (4 parallel
workers, one heavy-helper slot).  All 600 null runs completed with exit code 0;
no run was stopped by the failure-fraction policy and every run was evaluable.
Full machine-readable evidence, including file hashes and the seed-list
digests, is in
`docs/developer/group-custom-voxel-stage4-evidence.json`.

Seeds: **9000–9199** for every estimator (200 fresh seeds each; the Stage 3
pilot used 1000–1059 and 2000–2039, so there is no overlap).

#### Null runs (200 fresh seeds each)

| estimator | runs | any-direction hits | positive | negative | Wilson 95 % (any) | exact 95 % (any) | MC SE | mean `|Z|>1.96` | resel mean / min | resel warns | exclusion mean / max |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `pooled_delta_t` | 200 | **1** | 0 | 1 | [0.0009, 0.0278] | [0.0001, 0.0275] | 0.0050 | **0.05052** | 80.28 / 38.94 | 0 | 0.257 % / 0.257 % |
| `ancova` | 200 | **7** | 3 | 4 | [0.0171, 0.0705] | [0.0142, 0.0708] | 0.0130 | **0.04947** | 87.48 / 54.67 | 0 | 0.386 % / 0.386 % |
| `mixedlm` | 200 | **2** | 2 | 0 | [0.0027, 0.0357] | [0.0012, 0.0357] | 0.0070 | **0.05133** | 78.36 / 44.01 | 0 | 0.737 % / 1.832 % |

Per-direction Wilson / exact intervals are in the evidence file.  The two
directions of one run are the same map sign-flipped and are therefore **not
independent**; the any-direction interval is not a sum of the two per-direction
intervals.

#### Failure composition

| estimator | failure reasons (total over 200 runs) |
|---|---|
| `pooled_delta_t` | `nonfinite_response` 800, `zero_variance` 800 (the 8 deliberately invalid voxels per run) |
| `ancova` | `nonfinite_response` 800, `nonfinite_baseline` 800, `constant_baseline` 800 (12 deliberately invalid voxels per run) |
| `mixedlm` | `nonfinite_response` 800, `constant_response` 800, `boundary_fit` 2986 (~14.9 per run, 0.48 % of voxels) |

No `optimizer_error`, no `singular_fit`, no `fit_error` and no `nonconverged`
voxel occurred in any of the 600 null runs.

#### Optimizer policy actually used (MixedLM)

| method | attempts | accepted | failed |
|---|---|---|---|
| `bfgs` | 620 800 | 617 811 | 2 989 |
| `powell` | 277 | 3 | 274 |
| `nm` | 0 | 0 | 0 |

`chain_policy = "recorded_fallback_chain"`, `single_method_diagnostic = false`,
`reml = true`, `maxiter = 200`.  **The default chain completes the
well-specified synthetic run**: `bfgs` alone accepted 99.52 % of attempts and
the chain never needed `nm`.  The contrast df was **21** (`interaction`,
`min(df_between, df_within)`) in every one of the 200 runs.

#### Effect runs (one per estimator, seed 9500)

| estimator | peak effect voxel | sign | positive significant | centroid | distance to blob centre `(6,10,9)` |
|---|---|---|---|---|---|
| `pooled_delta_t` | `(6, 10, 9)` | + | 8 | `(5.875, 9.75, 8.75)` | 0.375 |
| `ancova` | `(6, 10, 9)` | + | 5 | `(6.6, 10.8, 9.0)` | 1.000 |
| `mixedlm` | `(6, 10, 9)` | + | **0** | none | — |

#### Verdicts (criteria as stated above; nothing re-derived)

Scope of each criterion:

* **C1 and C2 apply to every estimator** — each of the three null sets was
  evaluated against them, and all three pass.
* **C3 is pooled-only.**  As pre-registered it is the fraction of valid voxels
  with `|Z| > 1.96` **of the pooled null**.  The ANCOVA and MixedLM fractions
  (`0.04947` and `0.05133`) are reported observations; they are **not** C3
  verdicts and must not be read as such.
* **C4**: `pooled_delta_t` **pass**, `ancova` **pass**, `mixedlm` **FAIL**.

| estimator | C1 (any ≤ 12) | C2 (per direction ≤ 9) | C3 (pooled null only, 4.5–5.5 %) | C4 (effect recovery) | overall |
|---|---|---|---|---|---|
| `pooled_delta_t` | 1 — **pass** | 0 / 1 — **pass** | 0.05052 — **pass** (C3 applies here) | **pass** | **PASS** |
| `ancova` | 7 — **pass** | 3 / 4 — **pass** | not applicable (observed 0.04947, reported only) | **pass** | **PASS** |
| `mixedlm` | 2 — **pass** | 2 / 0 — **pass** | not applicable (observed 0.05133, reported only) | **FAIL** | **FAIL** |

The values in this table are unchanged from the run that produced them; only
the labelling of C3 was corrected (it was previously shown as a pass/fail
verdict for every estimator, which the pre-registered criterion never said).

#### C4 failure for `mixedlm` — reported, not tuned away

The pre-registered C4 requires the planted effect to recover the correct sign
**and** location **and** a significant cluster whose centroid is within 2
voxels of the blob centre.  On the pre-registered MixedLM effect run (seed
9500) the sign and the peak location are both correct — the largest effect in
the whole map is **exactly** at `(6, 10, 9)` — but the df-corrected maximum
`|Z|` is **3.769** against an FWER threshold of **3.903**, so **no voxel is
FWER-significant** and there is no cluster centroid to measure.

This is the expected and intended consequence of the df correction, not a
defect: the same voxel under the Stage 3 raw asymptotic normal Wald-Z would
have been comfortably above threshold.  **The criterion was not relaxed and the
effect amplitude was not increased.**

Supplementary (not pre-registered) MixedLM effect runs, seeds 9600–9604:

| seed | peak voxel | max `|Z|` | threshold | significant |
|---|---|---|---|---|
| 9600 | `(6, 10, 9)` | 3.757 | 3.892 | 0 |
| 9601 | `(6, 10, 9)` | 4.585 | 3.940 | 4 |
| 9602 | `(6, 10, 9)` | 3.432 | 3.946 | 0 |
| 9603 | `(12, 17, 7)` | 3.619 | 3.964 | 0 |
| 9604 | `(5, 11, 9)` | 3.758 | 3.940 | 0 |

Counts, stated unambiguously:

* **1 of the 5 supplementary** runs produced a significant cluster (seed 9601);
  the correct peak location was recovered in **3 of those 5** (seeds 9600–9602).
* **1 of 6 in total** — the 5 supplementary runs **plus** the single
  pre-registered run (seed 9500, 0 significant voxels, correct peak location) —
  produced a significant cluster, and the correct peak location was recovered in
  **4 of 6**.
* The pre-registered **C4 verdict rests on the single pre-registered run alone**
  (seed 9500), which failed; the supplementary runs are context, not evidence
  for the verdict.

This is a **power** observation at this effect size with `df = 21`, not a
correctness failure — but C4 as pre-registered is **not met**, and it is
reported as such.

#### Random-slope stress set (reported, NOT pass/fail)

20 MixedLM runs (seeds 9500–9519) with a subject-specific session slope in the
data while the model keeps only a random intercept:

| runs | any-direction hits | exclusion mean | `boundary_fit` total | df |
|---|---|---|---|---|
| 20 | 0 | 1.936 % | 1 045 | 21 |

Reported as observed.  No criterion is attached to it.

#### Timing

| estimator | wall per run (3112 voxels) |
|---|---|
| `pooled_delta_t` | ~4.4 s |
| `ancova` | ~4.4 s |
| `mixedlm` (default chain) | ~57 s |

4 parallel workers, one heavy-helper slot; the whole validation completed in
~59 minutes.

#### What this validation does and does not establish

* It establishes that, on **synthetic** data with a pilot-design smooth mask,
  the df-corrected MixedLM path, the ANCOVA path and the pooled path are
  **conservative** at the any-direction 10 % nominal level (all three
  comfortably under the pre-registered C1 / C2 thresholds) and that the pooled
  null marginal `|Z| > 1.96` rate is on target (C3, which is pooled-only).
* It does **not** establish calibration.  The null data are smooth **by
  construction** (Gaussian sigma 1.5 voxels), so the GRF smoothness estimate
  may not represent real data.
* **Real-cohort-like residual-smoothness / dilated-MNI validation remains
  required before any real run and is NOT done here.**
* Passing C1–C3 does **not** clear the `NOT CALIBRATED` stamp and does **not**
  enable a real analysis.  The MixedLM + pTFCE path still requires an explicit
  research acknowledgement, which stays in force regardless of these results.
* **Every custom voxel estimator — `mixedlm`, `ancova`, `ols` and
  `pooled_delta_t` — remains `NOT CALIBRATED` / `exploratory`.**  Nothing in
  this stage, and nothing in the corrections recorded below, enables a
  real-cohort run.

#### Evidence file: what `group-custom-voxel-stage4-evidence.json` does and does not contain

The JSON is a **generated artefact of this repository** and is reproduced here
as-is.  Known omissions and limitations (none of them is filled in, and none
may be backfilled):

* `pre_registration.written_before_running: true` is an **assertion inside the
  same repository**; it is not independently verifiable evidence of ordering
  (see the qualification at the top of this section).
* The `verdicts` block records a `C3_pooled_null_abs_z_gt_196` entry with
  `pass: true` for `ancova` and for `mixedlm` as well as for `pooled`.  The
  criterion is pooled-only, so those two entries are **mislabeled** in the
  evidence file.  They are reported as observations here and are **not** C3
  verdicts.  The file has deliberately not been edited.
* The effect-run entries carry `peak_effect_value`, `peak_effect_voxel`,
  `sign_correct`, `location_correct`, `positive_n_significant` and the centroid,
  but **no `max |Z|` and no FWER threshold**.  The `max |Z|` / threshold values
  quoted in the C4 narrative and in the supplementary table above are therefore
  **not machine-backed by the evidence file**; they come from this document.
* `file_hashes` covers only ten files.  It does not include
  `neuconn_app/utils/group_voxel_fdr.py`, `neuconn_app/utils/group_custom_run_results.py`,
  `script/run_ptfce_map.R` or `tests/test_group_ptfce_adapter.py`.  Three of the
  ten recorded hashes are now **stale** against the working tree
  (`neuconn_app/utils/group_ptfce_adapter.py`,
  `neuconn_app/utils/group_voxel_pipeline.py` and
  `tests/test_group_voxel_stage4.py`, all changed after the validation); the
  other seven still match.  The stale hashes are left untouched on purpose —
  recomputing them would create the impression that the validation ran against
  the current sources.
* Only aggregates are stored (`n_records`, totals, intervals).  There are no
  per-run records, no run directories and no per-seed output paths, so an
  individual run cannot be re-inspected from this file.
* `seeds.*.sha256_of_seed_list` is identical for the three estimators; the seed
  list itself is not stored.

---

## 7b. Post-validation corrections (no new validation run)

The corrections below were made **after** the validation above and were **not**
re-validated on it.  They are recorded here so the document cannot be read as
describing the code that produced the numbers above.

### `fwe_p2z` no-solution boundary (see section 3)

The guard now uses the real formula boundary `exp(-2) * 3` instead of `0.5`.
The `1.2 / 0.06` case that the old guard accepted is now refused.  The null
runs above recorded a minimum resel count of `38.94` and means of `78.4`–`87.5`
at `alpha = 0.05`, i.e. targets far below the boundary, so **their thresholds
are unaffected** by this correction — but no re-run was performed to confirm
that, and the evidence file records no maximum resel count.

### FDR `inference_metadata.json` now carries the calibration stamp

`group_voxel_pipeline._write_fdr` writes `estimator`, `calibration_status` and
the full `calibration` stamp into every FDR
`model_outputs/<contrast>/inference_metadata.json`, for MixedLM **and**
non-MixedLM runs.  Before this correction an FDR-corrected map could be read
back without the `NOT CALIBRATED` / `exploratory` caveat that the pTFCE path
and the run-level payloads already carried.  The stale
`group_voxel_fdr` module comment that described the MixedLM Z map as
"asymptotic normal" was corrected at the same time: the map handed to FDR is
the df-corrected `wald_ratio_df_corrected` Z, never the retained
`wald_ratio_asymptotic` ratio.

### Run status semantics — `status.json`

`write_run_outputs` writes `status.json` with `status = "ok"` as soon as the
**model outputs** are complete, i.e. before any inference step.  A run whose
inference then failed, or was refused by the failure-fraction policy, used to
read back as a fully `ok` run.  `execute_plan` now records the outcome of the
inference step in the same file:

| outcome | `status` | `inference_status` |
|---|---|---|
| inference completed | `ok` | `ok` |
| inference raised | `partial` | `failed` (+ `inference_failure_reason`) |
| failure-fraction policy refused inference | `partial` | `refused` (+ `inference_failure_reason`) |

The correction is additive and minimal: every key the writer produced is
preserved, only `status.json` is rewritten, nothing is deleted, and the pTFCE
resume (`is_complete`, which reads the `status.json` inside
`ptfce_outputs/<contrast>-<direction>/`) is unchanged.  Discovery
(`discover_custom_runs` keys on `run_layout_version`) still reports a partial
run, so a failed run is visible rather than hidden.

**Residual limitation:** a process that is killed outright (or a node that
dies) between the model write and the end of inference leaves `status.json`
exactly as the writer wrote it — `status = "ok"` with no `inference_status`.
Only failures raised in-process are recorded.  A run directory whose
`execution_summary.json` is absent while `status.json` says `ok` is the
signature of that case; the writer itself was not redesigned.  The same
signature is produced when the status annotation write itself fails on the
success path (that annotation is applied through a safe wrapper, so a
completed run is never reported as an execution failure).

**The read-only panel now warns on that detectable signature.**
`group_custom_run_results.render_custom_run_panel` shows an explicit
"completion cannot be confirmed" warning whenever `status.json` says `ok` but
**either** the execution summary (`execution_summary.json`) is missing **or**
`inference_status` was never recorded.  The warning states the ambiguity and
does **not** claim the run failed.  A run that has both an execution summary
and `inference_status = "ok"` shows no such warning, the `partial` /
`failed` / `refused` warning is unchanged, and a `status.json` without a
`status` key (no completion claim to doubt) is not warned about.  What the
warning cannot do is prove anything about a run whose own metadata is
complete: it flags a **missing** record, never a wrong one, and the panel
remains read-only.

---

## 8. Checks

```bash
python -m pytest \
  tests/test_group_model_spec.py tests/test_group_voxel_model_engine.py \
  tests/test_group_voxel_run.py tests/test_group_ptfce_adapter.py \
  tests/test_group_voxel_fdr.py tests/test_group_voxel_pipeline.py \
  tests/test_group_voxel_builder_ui.py tests/test_group_custom_voxel_cli.py \
  tests/test_group_voxel_stage4.py tests/test_group_custom_hpc.py \
  tests/test_group_custom_run_results.py tests/test_group_ptfce_local_config.py \
  tests/test_privacy_scan.py -q

python script/scan_user_facing_strings.py --gate
python script/ui_help_registry.py --check
python script/generate_ui_page_inventory.py --check
```

## 9. Registry reconciliation (reviewer-authorised, completed)

Adding the research-acknowledgement checkbox and the session-metadata path
input to `neuconn_app/utils/group_voxel_builder_ui.py` shifted the line numbers
of two **pre-existing** high-risk controls.  `ui_help_registry.py` anchors a
control's `control_id` on `(source, line, widget, label, key, occurrence)`, so
the committed `high_risk_actions.json` entries became stale.

The reviewer authorised the write.  `python script/ui_help_registry.py --write
--reviewer builder-reviewer` was run after all edits.  Verified against a
pre-write snapshot:

| property | before | after |
|---|---|---|
| high-risk actions | 165 | **165** |
| exceptions (total) | 17 | **17** |
| `ratchet_limits` | 16 / 1 / 0 / 0 / 0 | **unchanged** |
| ratchet baseline | — | **byte-identical** (no history entry appended) |
| control IDs added / removed | — | 2 / 2, the **same two controls** |

The only entries that changed are the two pre-existing controls, and only their
`line` (and therefore their derived `control_id`) moved:

| control | old id / line | new id / line |
|---|---|---|
| `Run locally` (button, key `run_btn`) | `ctl_576df96ab6b5ff3d` / 1399 | `ctl_57b23266e6e74fee` / 1465 |
| `Replace an existing run (only this module's own artifacts are removed)` (checkbox, key `overwrite`) | `ctl_e553ebb785f222cf` / 1255 | `ctl_c11648a4e2ab2cc1` / 1306 |

Every non-line field (`risk_families`, `canonical_help_key`,
`required_consequence_key`, `required_documentation_key`,
`required_recovery_key`) is identical for both.  No high-risk signature exists
only before or only after, and no shared control ID changed any field — so
**no new high-risk control classification was introduced**.  In particular the
research-acknowledgement checkbox remains an **ordinary** control.

### UI page inventory

`script/generate_ui_page_inventory.py --check` reported a `payload_sha256`
mismatch.  The drift was **hash-only and unrelated to this stage**: exactly
three `inputs` entries changed, for files this stage never touched
(`neuconn_app/pages_ingest/02_review_commit.py`,
`neuconn_app/pages_ingest/06_verify_identity.py`, `neuconn_app/utils/auth.py`
— all concurrently modified by other work and containing no reference to any
Stage 4 module).  The `inventory` block (the routes) was **identical**.

Under the authorised condition ("regenerate only if required by hash drift, no
route changes") the inventory was regenerated.  Verified afterwards: only
`inputs` (3 hashes) and `payload_sha256` changed; the `inventory` block and the
route set are byte-identical.

> Because those three files belong to other in-flight work, a further edit by
> that work will re-introduce inventory drift.  That is expected and is not a
> Stage 4 defect.
