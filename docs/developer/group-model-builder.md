# Group model builder — spec schema and compiler contract (Stage 1)

> **Partly superseded — historical contract.**  The schema and compiler
> described here are still current, but several **statistical** statements
> below were superseded by Stage 4
> ([`group-custom-voxel-stage4.md`](group-custom-voxel-stage4.md)): the MixedLM
> downstream statistic, its degrees-of-freedom rule, the pTFCE path name, the
> research gate and the `NOT CALIBRATED` stamp on every output.  The superseded
> statements are corrected inline and marked.  **Every estimator in this
> document (`mixedlm`, `ols`, `ancova`, `pooled_delta_t`) remains
> `NOT CALIBRATED` / `exploratory`, and no real-cohort run is enabled by any
> stage described here.**

**Status:** Stage 1 compiler + Stage 2 execution engines.  This document
describes the pure specification / compiler foundation.  The voxelwise
fitting engines and the pTFCE adapter that consume it are described in
[`group-voxel-model-engine.md`](group-voxel-model-engine.md).  There is still
**no UI and no HPC submission**.

| Artifact | Path |
|---|---|
| Pure module | `neuconn_app/utils/group_model_spec.py` |
| Focused tests | `tests/test_group_model_spec.py` |
| This contract | `docs/developer/group-model-builder.md` |
| Stage 2 engines | `neuconn_app/utils/group_voxel_model_engine.py`, `neuconn_app/utils/group_voxel_run.py`, `neuconn_app/utils/group_ptfce_adapter.py`, `script/run_ptfce_map.R` |
| Stage 2 contract | `docs/developer/group-voxel-model-engine.md` |

## Scope and dependencies

`neuconn_app/utils/group_model_spec.py` imports only the standard library,
`numpy` and `pandas`. It deliberately does **not** import `statsmodels`,
`patsy`, `streamlit`, `nibabel` or `subprocess`:

* fixed-effect coding is done in-module so column names, reference levels and
  contrast vectors are explicit and deterministic;
* no fitter runs here. Where a test needs a number it solves a tiny
  least-squares problem with `numpy` inside the test;
* nothing reads or writes files, and nothing touches real study data.

No new runtime dependency is introduced. `statsmodels` remains a transitive
dependency of the project and will be used by the Stage 2 fitter, not here.

## ModelSpec

`ModelSpec` is a frozen dataclass with a declared `schema_version`
(`"group-model-spec/1"`). Unknown keys, unknown schema versions, unknown
enum values, duplicate variable names and reserved names are rejected with
`ModelSpecError` at construction / `from_dict` time.

| Field | Meaning |
|---|---|
| `schema_version` | must equal `SCHEMA_VERSION` |
| `response_unit` | `session` \| `delta` \| `subject_mean` |
| `identifiers` | `Identifiers(subject, session, map_id, session_pair=(pre, post))` |
| `grouping` | `GroupingFactor(variable, levels, reference)` — levels and reference are explicit |
| `main_effects` | ordered names of fixed main effects (must be declared variables) |
| `continuous_covariates` | `ContinuousCovariate(name, standardization, temporal_scope, subject_constant)` |
| `categorical_nuisances` | `CategoricalNuisance(name, reference, levels, temporal_scope)` |
| `baseline` | `BaselineCovariate(name, standardization)` or `None` |
| `interactions` | `InteractionTerm(left, right)` — structured pairs, no formula strings |
| `random_intercept` | `RandomIntercept(grouping)` or `None` |
| `estimator` | `mixedlm` \| `ols` \| `ancova` \| `pooled_delta_t` |
| `inference` | `none` \| `fdr` \| `ptfce` |
| `alpha` | float in `(0, 1)` |
| `contrasts` | tuple of `Contrast` (cell weights + covariate slope weights) |
| `delta_label`, `subject_mean_label` | labels used for collapsed rows |
| `name`, `description` | free-text metadata |

`ModelSpec.to_dict()` / `ModelSpec.from_dict()` round-trip stably;
`ModelSpec.canonical_json()` and `ModelSpec.spec_hash` are deterministic and
independent of dictionary ordering.

### Contrast names are safe path components

A contrast name becomes a directory name under `model_outputs/` and
`ptfce_outputs/`, so it is validated at construction time (and again at the
Stage 2 output boundary):

```
SAFE_NAME_PATTERN = ^[A-Za-z0-9][A-Za-z0-9_.-]*$
```

The first character must be `A-Za-z0-9` — a name can therefore never start
with a dot or a path separator — and the remainder may add `_`, `.` and `-`.
This rejects `../../escape`, `a/b`, `a\\b`, `/absolute`, `.hidden`, `..`,
`.`, empty names and names containing whitespace or a colon.  A traversal
attempt raises `ModelSpecError` before anything is ever written.  The
validator is exported as `validate_safe_name(value, path)`.

### Support matrix (fail closed)

| estimator | response units | inference | random intercept |
|---|---|---|---|
| `mixedlm` | `session` | `none`, `fdr`, `ptfce` | **required** |
| `ols` | `session`, `delta`, `subject_mean` | `none`, `fdr` | rejected |
| `ancova` | `delta` | `none`, `fdr`, `ptfce` | rejected |
| `pooled_delta_t` | `delta` | `none`, `fdr`, `ptfce` | rejected |

Anything outside this table is an `unsupported_estimator_response` /
`unsupported_inference` error. A random subject intercept is meaningless for a
collapsed response unit (`random_intercept_meaningless`) and unsupported for
OLS-style estimators (`random_intercept_not_supported`).

### pTFCE compatibility paths

> **Corrected (Stage 4).**  The MixedLM row below originally read
> `ptfce_path = voxelwise_mixedlm_wald_z`, statistic `wald_z`, "asymptotic
> normal (no residual df)".  The compiler now emits
> `voxelwise_mixedlm_wald_ratio_df_corrected` with the downstream statistic
> `wald_ratio_df_corrected` and the retained `wald_ratio_asymptotic`.

| estimator | `ptfce_path` | statistic | degrees of freedom | notes |
|---|---|---|---|---|
| `mixedlm` | `voxelwise_mixedlm_wald_ratio_df_corrected` | `wald_ratio_df_corrected` | `t` with an explicit between-within df, converted to `Z` | strict convergence mask required; the retained `wald_ratio_asymptotic` is never handed to inference |
| `ancova` | `voxelwise_ancova_t_to_z` | `ols_t` → Z | `df = N - rank(design)` | baseline-adjusted voxelwise t converted to Z |
| `pooled_delta_t` | `validated_two_group_delta` | `pooled_t` | `df = n1 + n2 - 2` | already validated two-group delta |

Plain `ols` has **no** pTFCE path: `ptfce_compatible` stays `False`,
`ptfce_path` stays `None` and requesting `inference="ptfce"` is an
`unsupported_inference` error.

`pooled_delta_t` is a **pooled (equal-variance) independent t test** with
`df = n1 + n2 - 2`. It is deliberately *not* a Welch test and *not*
Welch–Satterthwaite; `residual_df_policy["equal_variances"]` is `True` and the
recorded `df_rule` is `n1_plus_n2_minus_2`.

`execution_supported` is `False` and `stage` is `"compile-only"` for every
plan: no pTFCE runs in this stage.

## Contrasts and sign conventions

A contrast is a linear function of the fixed-effect coefficients built from

* **cell weights** — `CellWeight(levels=((var, level), ...), weight)`; any
  factor not named by a cell defaults to its **reference level**, which is how
  a simple effect "at the reference level of the other factors" is expressed;
* **covariate slope weights** — `(variable, weight)` over continuous columns.

Cell weights **must sum to zero**. That makes the contrast invariant to the
intercept and makes the sign unambiguous: positive values mean the `+1` cells
are larger than the `-1` cells. Arbitrary design-column weights are
deliberately *not* accepted; this is the safe custom-linear-weight space.

Factories (all sign-exact):

```python
group_contrast("walking_vs_control", variable="group",
               target="Walking", reference="Control")   # Walking - Control
session_contrast("post_minus_pre", variable="session_id",
                 post="ses-02", pre="ses-01")           # post - pre
interaction_contrast("group_x_session", left="group", right="session_id",
                     left_target="Walking", left_reference="Control",
                     right_target="ses-02", right_reference="ses-01")
covariate_contrast("age_effect", variable="age")
custom_contrast("...", cells=(...), covariate_weights=(...))
```

The interaction column is an explicit **product** column
(`group[T.Walking]:session_id[T.ses-02]`), never the `Time + Group` sum that
the legacy `neuconn_app/utils/group_stats_design.py` design labels
"Interaction". `tests/test_group_model_spec.py` proves this numerically on
synthetic data with a known interaction.

## Baseline-adjusted change (ANCOVA)

`response_unit="delta"` + `estimator="ancova"` compiles

```
change ~ group + baseline + age        # change = post - pre
```

* `baseline` is declared with `BaselineCovariate(name, standardization)`.
  Its value is always read from the **same subject's pre-session row**
  (`identifiers.session_pair[0]`); the post-session value of that column is
  ignored. The pre-session row's map identifier is preserved as
  `baseline_map_id`.
* Compiled delta rows keep `map_id_pre`, `map_id_post`, the composed `map_id`
  and (when a baseline is declared) `baseline_map_id`, so a later voxelwise
  engine can stack exactly the intended maps.
* Centering / scaling follows the declared policy (`none` | `center` |
  `zscore`) and the applied `center` / `scale` are recorded in
  `covariate_transforms`.
* The group contrast tests the **adjusted Walking − Control change**, with the
  exact sign above.
* An optional `group:baseline` interaction is representable (categorical ×
  continuous); `group:session` on a delta model is rejected.

### The compiled baseline scalar is a cohort pre-check only

The baseline column in `design_matrix` is read from the **table** column named
by `BaselineCovariate.name`.  It exists so that the compiler can reject a
cohort whose baseline is missing, non-numeric or constant.  **A voxelwise
engine must never use that scalar column as the actual baseline regressor.**

At every voxel the engine must

1. load the baseline values from `baseline_map_id` (the pre-session map of the
   *same* subject, on the *same* grid as `map_id_pre` / `map_id_post`);
2. rebuild the baseline design column(s) from those per-voxel values;
3. recompute the centering / scaling implied by
   `BaselineCovariate.standardization` **per voxel** — the compiled
   `covariate_transforms` centre / scale describe the table scalars, not the
   voxelwise maps;
4. re-check rank, constant columns and collinearity **per voxel** and mask the
   voxels whose baseline is constant, non-finite or rank deficient.

`CompiledModel.diagnostics` therefore carries

| Key | Meaning |
|---|---|
| `baseline_variable` | the declared baseline variable |
| `baseline_standardization` | `none` \| `center` \| `zscore` |
| `baseline_design_columns` | names of the design columns that depend on the baseline |
| `baseline_column_specs` | structural specs for those columns |
| `baseline_scalar_is_cohort_precheck_only` | always `True` |
| `baseline_voxelwise_source` | `"baseline_map_id"` |
| `baseline_rebuild_required` | always `True` |

`CompiledModel.design_column_specs` describes **every** design column
(`index`, `name`, `kind`, `variables`, `levels`, `components`) and
`CompiledModel.baseline_column_specs()` filters it to the baseline-dependent
columns.  A rebuild is
`static_factor(row) * standardized_baseline(row, voxel)`, where the static
factor is the product of the non-baseline (treatment) components.

A `baseline_map_id_mismatch` error is raised if `baseline_map_id` ever differs
from `map_id_pre` for the same row.

**Equivalence, not superiority.** The adjusted group coefficient of
`change ~ group + baseline + age` equals that of `post ~ group + baseline + age`
when the baseline coefficient is free, because both designs share the same
predictor columns and the responses differ by exactly the baseline column.
This module records that property; it does **not** claim that the
baseline-adjusted model is universally more powerful.

After collapsing to `delta` or `subject_mean`, a session/time main effect and
any `group:session` interaction are rejected with an actionable message
pointing at the long-format session MixedLM.

## CompiledModel

`compile_model(spec, data)` returns a `CompiledModel` and **never raises** for
data or model problems; `compile_model_strict(...)` (or
`CompiledModel.raise_for_errors()`) fails closed before any downstream fit.

| Member | Content |
|---|---|
| `analysis_table` | exact analysis rows: subject, session, map id, `map_id_pre` / `map_id_post` / `baseline_map_id` for collapsed units, grouping factor and **every required variable** (no covariate is dropped) |
| `design_columns`, `design_matrix`, `design_table` | named fixed-effect design |
| `contrasts` | `CompiledContrast` with weight vector, `estimable` flag and a worded `interpretation` |
| `reference_levels` | explicit reference level per categorical factor |
| `covariate_transforms` | applied `center` / `scale` per continuous variable |
| `random_effects` | random grouping specification (`fit_deferred: True`) |
| `residual_df_policy` | `between_within_random_intercept` (MixedLM — the per-contrast df is computed by the voxel engine, not here), `n_minus_rank` (OLS/ANCOVA), `n1_plus_n2_minus_2` (pooled delta, equal variances) |
| `inference_plan` | method, alpha, statistic, approximation labels, `ptfce_compatible`, `ptfce_path`, `requires_convergence_mask`, `failure_policy`, `statistic_conversion`, `execution_supported: False` |
| `cohort_counts` | rows / subjects, by group, by session, by group × session |
| `exclusions` | `ExclusionRecord(subject, sessions, reason, detail)` |
| `diagnostics` | rank, condition number, singular values, constant / duplicate / collinear columns, estimability tolerance, residual df, thresholds, baseline pre-check markers, design column specs |
| `errors`, `warnings` | `Diagnostic(code, message, context)` |
| `hashes` | `spec_hash`, `statistical_spec_hash`, `cohort_hash`, `design_hash`, `contrast_hash`, `model_hash` |
| `design_column_specs` | structural description of every design column |
| `design_column_specs` | structural description of every design column |

### Fail-closed diagnostics

Selected error codes: `missing_column`, `missing_identifier`, `unknown_session`,
`duplicate_rows`, `duplicate_map_id`, `invalid_level`,
`group_not_constant_within_subject`, `categorical_not_constant_within_subject`,
`covariate_not_constant_within_subject`, `non_numeric_covariate`,
`session_scope_in_collapsed_unit`, `session_term_in_collapsed_unit`,
`session_interaction_in_collapsed_unit`, `baseline_requires_delta`,
`baseline_not_in_model`, `ancova_requires_baseline`, `unsupported_interaction`,
`unsupported_estimator_response`, `unsupported_inference`,
`random_intercept_required`, `random_intercept_not_supported`,
`random_intercept_meaningless`, `random_intercept_grouping_mismatch`,
`random_intercept_unidentifiable`, `too_few_groups`, `too_few_observations`,
`too_few_subjects`, `empty_cell`, `constant_covariate`, `constant_column`,
`duplicate_columns`, `rank_deficiency`, `nonestimable_contrast`,
`contrast_not_zero_sum`, `contrast_unknown_covariate`,
`contrast_variable_not_in_model`, `contrast_invalid_level`,
`contrast_session_in_collapsed_unit`, `duplicate_cell`, `empty_contrast`.

Missing values **exclude** the affected row (session unit) or the whole subject
(collapsed unit) with a recorded reason. Nothing is ever imputed. Contrast
estimability is checked with a Moore–Penrose row-space projection
(`np.linalg.pinv(X) @ X`) against `estimability_tol`.

Duplicate cells are detected on a **normalised** key: the level order inside a
`CellWeight` is semantically irrelevant, so
`(("group","Walking"),("session_id","ses-02"))` and its permuted spelling are
the same cell and raise `duplicate_cell`.

### Payload type validation

`from_dict` validates container **types before coercion**. A string such as
`"ab"` where a JSON array is required raises an actionable `ValueError`
instead of silently becoming `("a", "b")`. This applies to
`identifiers.session_pair`, `grouping.levels`, `categorical_nuisances.levels`,
`main_effects`, `continuous_covariates`, `categorical_nuisances`,
`interactions`, `contrasts`, `contrast.cells`, `contrast.covariate_weights`,
`CellWeight.levels` and every `[a, b]` pair inside them.

Every error raised by this module derives from `GroupModelError(ValueError)`, so
a malformed JSON/YAML payload surfaces as an ordinary `ValueError`.

### Hashes

`canonical_json` sorts keys and renders floats with a fixed `%.12g` format, so
hashes never depend on dictionary or row ordering. They do change when the
cohort, the model or the contrasts change.

**Statistical identity.** The free-text `name` / `description` never change a
design, a contrast or a fitted number, so they are excluded from the run
identity:

| Hash | Content |
|---|---|
| `spec_hash` | full spec payload, `name` / `description` **included** (kept for backward compatibility) |
| `statistical_spec_hash` | `ModelSpec.statistical_hash` — the spec payload **without** `name` / `description` |
| `cohort_hash` | analysis rows + exclusions |
| `design_hash` | column names, row count and the design matrix |
| `contrast_hash` | contrast name, kind and weight vector |
| `model_hash` | `schema_version` + `statistical_spec_hash` + `cohort_hash` + `design_hash` + `contrast_hash` |

Two specs that differ only in their label therefore share a `model_hash` and
may share a cached run. Contrast *names* stay inside `contrast_hash` because
they name the output files.

### Practical warnings (non-fatal)

These never replace the exact rank / non-estimable errors, which stay
authoritative.

| Code | Threshold | Meaning |
|---|---|---|
| `high_condition_number` | `HIGH_CONDITION_NUMBER_WARN = 1e4` | a full-rank design whose condition number loses roughly four or more significant digits |
| `small_residual_df` | `SMALL_RESIDUAL_DF_WARN = 20` | residual df below **20** (`N - rank` for OLS/ANCOVA, `n1 + n2 - 2` for the pooled delta); MixedLM has no residual df and is never flagged |

The small-df threshold is **20**, raised from the earlier 10.  A two-wave
cohort of roughly forty subjects loses one degree of freedom per design
column; a design that adds a group factor, a session factor, an interaction
and two nuisance terms already sits in the low thirties, so anything below 20
means the t reference distribution is being driven by a handful of
observations and the resulting t → Z conversion (and any downstream GRF /
pTFCE threshold) should be read with caution.  The warning is advisory only:
it never replaces the exact rank / non-estimability errors.

The residual degrees of freedom are also reported in
`diagnostics["residual_df"]` and `diagnostics["residual_df_rule"]`, and
`diagnostics["small_residual_df_threshold"]` always carries the value that was
actually applied.

### Single-wave subjects and subject-level covariates

For `response_unit="session"` a subject that only has one of the two declared
sessions is **not** excluded merely because the other wave is absent; a
long-format MixedLM handles unbalanced repeated measures. The absent wave is
never imputed and no row is created for it. It is reported through the
`missing_session_retained` warning and
`cohort_counts["single_wave_subjects"]`.

| Situation | Behaviour |
|---|---|
| subject-level covariate (`subject_constant=True` with `temporal_scope="subject_mean"`, or a `CategoricalNuisance` with `temporal_scope="subject_mean"`) blank on **some** rows | the value is taken from another row of the same subject; `covariate_from_available_session` warning |
| the same covariate blank on **every** row | the subject is excluded with a `missing_value` exclusion record |
| non-constant `subject_mean` / `delta` scoped covariate | both sessions are still required (the aggregate cannot be formed from one wave) |
| `response_unit="delta"` / `"subject_mean"` | both sessions are still required (`missing_session` exclusion record) |

### Formula cross-check

`tests/test_group_model_spec.py::test_compiled_session_design_matches_a_patsy_formula_design`
compares a representative compiled session design (group × session interaction
plus a continuous covariate) against an independent `patsy` treatment-coded
formula design, column by column. `patsy` is imported **only in the test**; the
production module still does no formula parsing.

## Stage 2 integration points

Implemented in
[`group-voxel-model-engine.md`](group-voxel-model-engine.md).

1. Call `compile_model_strict(spec, table)` and keep the returned
   `CompiledModel`.
2. Stack voxelwise maps in `analysis_table` row order using `map_id` (session
   unit) or `map_id_pre` / `map_id_post` / `baseline_map_id` (collapsed units).
   `neuconn_app/utils/group_voxel_run.py::load_voxel_inputs` does this and
   validates grid / shape / affine / finiteness / map order.
3. Fit per voxel with the design in `design_matrix` / `design_columns` and the
   random grouping in `random_effects`; mask non-converged voxels and report
   them — **never** convert a failed fit to `t = 0` / `p = 1`.
4. Apply `contrast_matrix()` (or an individual `CompiledContrast.vector`) and
   use `residual_df_policy` / `inference_plan["statistic_conversion"]` for the
   t → Z conversion (`df = N - rank(design)` for OLS/ANCOVA,
   `df = n1 + n2 - 2` for the pooled delta t).

   > **Superseded (Stage 4).**  The original text here said "A MixedLM statistic
   > is a Wald-Z and is **never** converted `t → Z`".  That is no longer true:
   > the MixedLM Wald ratio is now referenced to a `t` distribution with the
   > documented between-within degrees of freedom and **is** converted to `Z`
   > (`wald_ratio_df_corrected`); the raw asymptotic ratio
   > (`wald_ratio_asymptotic`) is retained for information only and never
   > reaches inference.
5. pTFCE inputs, selected by `inference_plan["ptfce_path"]`:
   * `voxelwise_mixedlm_wald_ratio_df_corrected` — MixedLM Wald ratio referenced
     to the between-within `t`, converted to `Z`, with a strict convergence
     mask;
   * `voxelwise_ancova_t_to_z` — baseline-adjusted voxelwise ANCOVA t converted
     to Z at `df = N - rank(design)`;
   * `validated_two_group_delta` — pooled independent t on the deltas.

   Plain `ols` has no pTFCE path. `execution_supported` stays `False` in the
   compiler; the Stage 2 runner re-checks `ptfce_compatible` before running
   anything.

   Every MixedLM run — inference `none`, `fdr` and `ptfce` alike — additionally
   requires an explicit research acknowledgement, and every output of every
   estimator is stamped `NOT CALIBRATED`.

## Privacy gate

The new files are part of the source privacy gate:

```bash
python script/privacy_scan.py --scan-ports --gate --paths \
  neuconn_app/utils/group_model_spec.py \
  neuconn_app/utils/group_voxel_model_engine.py \
  neuconn_app/utils/group_voxel_run.py \
  neuconn_app/utils/group_ptfce_adapter.py \
  script/run_ptfce_map.R \
  tests/test_group_model_spec.py \
  tests/test_group_voxel_model_engine.py \
  tests/test_group_voxel_run.py \
  tests/test_group_ptfce_adapter.py \
  docs/developer/group-model-builder.md
```

Tests use synthetic identifiers outside the real study range and contain no
paths, no real data and no ports.

## Checks

```bash
python -m pytest tests/test_group_model_spec.py -q
python script/privacy_scan.py --scan-ports --gate --paths \
  neuconn_app/utils/group_model_spec.py tests/test_group_model_spec.py
```
