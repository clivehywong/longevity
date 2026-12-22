# CAL-VOXEL — real-cohort-like custom-voxel calibration (synthetic, bounded subvolume)

**Status: every output of this study is `NOT CALIBRATED` / exploratory. No
real-cohort inference is enabled by anything in this document, now or
afterwards.**

| Item | Value |
|---|---|
| Study id | `CAL-VOXEL-2026-12-22` |
| Base | exact published HEAD `9f3ee5cd850712440c4193ed15a44b1a6ccff388`, new detached worktree |
| Preregistration | `docs/developer/cal-voxel-preregistration.json` |
| Preregistration SHA-256 | `6472ab3c64bfcc7a6881c61f1619cbad135fbc76df4ec9123f9441222f8878f4` |
| Design / generator / harness | `script/cal_voxel_design.py`, `script/cal_voxel_generate.py`, `script/cal_voxel_harness.py` |
| Dated deviation records | `docs/developer/cal-voxel-deviations.json` (`DEV-01`, `DEV-02`) |
| Focused tests | `tests/test_cal_voxel_harness.py` |
| Evidence | `tmp/cal-voxel/evidence/cal-voxel-evidence.json` (session-local, not committed) |
| Closeout artefacts | `tmp/test-results/cal-voxel-closeout-fixes-20261222/` |

---

## 1. What this study is, and what it is not

* It is a **synthetic simulation study** of the shipped custom voxelwise group
  model, run through the **shipped** CLI `script/group_custom_voxel_stats.py`
  (compile → engine → effective mask → FSL `smoothest` → R pTFCE 0.2.2.1).
* It uses **no real subject data, no real map, no real derivative, no atlas
  pack, no active configuration, no HPC job and no credential**.
* It does **not** claim that its residual smoothness represents the real
  cohort's residual smoothness. The smoothness regime is synthetic and
  declared.
* It is **not** a whole-brain calibration. The analysis mask is the project
  dilated 2 mm MNI mask intersected with a pre-declared bounding box
  (see §3). Whole-brain dilated-mask calibration remains outstanding.
* Nothing here clears the `NOT CALIBRATED` stamp, and nothing here authorises
  a real run.

## 2. Ordering and immutability

The immutable preregistration was written and hashed **before any STUDY map or
result existed**, and the harness refuses to run against a preregistration
whose hash does not verify (`cal_voxel_harness.verify_preregistration`). The
preregistration file and its `.sha256` companion are written read-only.

Two precision points, because the ordering claim must not be overstated:

* this is **not** a claim that the preregistration preceded *every* exploratory
  step. Exploratory work happened before it — sizing the bounding box against
  the mask, and a CLI **dry-run** probe of the `ols` + `ptfce` refusal — and
  produced no study map and no study result. What the preregistration precedes
  is every map and every result that the study's verdicts are computed from.
* the **pilot artefacts and their timing are not independently auditable**.
  The declared pilot seeds (19000–19009) ran after the preregistration, but
  their records, maps, run directories and logs were deleted before the study
  runs, so neither the pilot outputs nor when exactly they were produced can be
  re-verified from anything retained (§8.6).
* **Interim aggregation during the run (disclosed).** An interim aggregation
  was created at **≈02:37Z**, while the MixedLM null batch was still running
  (the driver was at 608/800), and the retained evidence file was later
  **overwritten at 04:48Z** by the final aggregation after all 800 null runs
  and the supplementary effect runs had completed. The interim payload is
  therefore not retained. **No code, design constant or estimator spec changed
  after 02:17:58Z** (last source edits: `cal_voxel_generate.py` 02:17:52Z,
  `cal_voxel_design.py` 02:17:58Z, `cal_voxel_harness.py` 02:13:56Z), i.e.
  nothing changed between the interim aggregation and the final one, so **no
  tuning was possible** from having seen the interim numbers. The run chronology
  is unchanged and the no-tuning statement in §2 stands.

Since the 2026-12-22 closeout the harness additionally **refuses to prepare or
run when the current code hashes, criteria constants, seed sets, estimator
specs or bound design constants no longer match the frozen preregistration**,
unless a reviewed and authorised record in
`docs/developer/cal-voxel-deviations.json` covers the drift **and pins the
content hash it approved** (§8.5). Verdict thresholds are read from the frozen
preregistration, not from the live `design.CRITERIA` mapping.

The criteria are the Stage 4 pre-registered values, copied unchanged and
checked against `docs/developer/group-custom-voxel-stage4-evidence.json`
(`pre_registration` block) both when the preregistration is written and in
`tests/test_cal_voxel_harness.py`:

| criterion | definition | threshold |
|---|---|---|
| C1 | null runs with ≥ 1 FWER-significant voxel in either direction, out of 200 | ≤ 12 |
| C2 | null runs with ≥ 1 FWER-significant voxel, per direction, out of 200 | ≤ 9 |
| C3 | pooled null: fraction of valid voxels with \|Z\| > 1.96 | 4.5 %–5.5 % (**pooled-only**) |
| C4 | planted effect: correct sign **and** location (largest effect exactly at the blob centre) **and** significant-cluster centroid within 2.0 voxels | pass/fail |

No criterion, seed, effect size or estimator configuration was changed after
any result existed. The planted effect is unchanged from the Stage 4 pilot
(isotropic Gaussian blob, sigma 2.0 voxels, amplitude 3.0, planted in the
Walking POST maps only).

## 3. Geometry

| Item | Value |
|---|---|
| Mask source | project dilated 2 mm MNI mask `MNI152_T1_2mm_brain_mask_dil.nii.gz` (read-only), SHA-256 recorded in the preregistration |
| Whole-mask in-mask voxels | 292 019 |
| Declared box rule | among all 18³ boxes whose in-mask fraction lies in [0.90, 0.98], the one whose centre is closest to the whole-mask centroid |
| Selected box origin (voxels) | (36, 53, 20) |
| In-mask voxels of the subvolume | **5 710** |
| Cropped affine | same 2 mm MNI grid, origin shifted so the voxel→MNI mapping stays exact |
| Planted blob centre | cropped-grid voxel (9, 9, 9) |

The box was chosen by the declared rule, never by hand and never by looking at
a result. It is a **bounded subvolume**, not a whole-brain mask.

## 4. Data-generating model and missingness

```
y[i,s](v) = 0.9 * u_i(v)            # subject component, FWHM 8 mm
          + 1.2 * v_{i,s}(v)        # session residual, FWHM 6 mm
          + 0.7 * w_{i,s}(v)        # white noise
          + 0.15 * age_z_i * a(v)   # covariate structure (fixed pattern)
          + effect(v)               # planted effect, effect runs only
```

Every smooth component is generated on a padded grid, Gaussian-smoothed,
cropped and standardised to unit standard deviation before scaling, so the
declared component standard deviations are exact.

**Where the smoothness is measured.** The pipeline estimates smoothness with
FSL `smoothest` **on the one-sided Z map it is handed**, inside the run's
effective pTFCE mask — it is *not* an estimate taken from the fitted model's
residual maps, and this document does not claim otherwise. What is
*residual-based* is the generator: the session and white components survive the
subject-mean removal a group model performs, so the smoothness that reaches
`smoothest` is a property of the model residuals rather than a smoothness
imposed on the raw maps.

Resel-derived smoothness of the null Z maps (FWHM = voxel size × RESELS^(1/3),
from the pipeline's own `smoothest` output; n = 200 null runs each):

| estimator | mean FWHM | range |
|---|---|---|
| `pooled_delta_t` | **3.46 mm** | 3.06–4.06 mm |
| `ancova` | 3.69 mm | 3.25–4.34 mm |
| `mixedlm` | 3.47 mm | 3.11–4.01 mm |

An independent normalized-derivative cross-check on the same Z maps gives a
slightly larger figure (means 3.81–4.07 mm), i.e. the same order; the two
derivations are not identical and neither is a claim about the real cohort.

**Simulation-fidelity limits of this generator (disclosed):**

* the null is a **global null only**: no group effect, no session effect and no
  group × session interaction is simulated, and no main-effect-null or
  interaction-null scenario was run;
* every component is **Gaussian**, **exchangeable** across subjects and
  sessions, and **equal-variance** across the two groups — no heteroscedasticity,
  no heavy tails, no group-specific covariance, no non-stationary smoothness;
* the analytic / parametric GRF approximation behind pTFCE is a higher-order
  approximation and is known to be inaccurate for very small search volumes,
  very low smoothness and near the mask boundary; the observed regime here
  (≈ 3.5 mm FWHM on a 5 710-voxel subvolume) sits in that territory, which is
  why the resel guard and the reported resel counts are read as part of the
  result rather than as a formality;
* the regime is **synthetic and declared**; no claim is made that it represents
  the real cohort's residual smoothness.

Missingness, all deterministic from the run seed and never imputed:

| level | declared |
|---|---|
| subject/session | 3 of 40 subjects contribute only `ses-01` (excluded by the collapsed `delta` models, retained by the long-format session models) |
| covariate | 2 subjects have a missing `age` → complete-case exclusion for the models that use `age` |
| voxel | 6 in-mask voxels made non-finite in one subject's one map; 6 in-mask voxels made constant across every map; all at least 4 voxels from the blob centre |

Cohort: 40 synthetic subjects (20 Control / 20 Walking), two sessions each;
`age ~ N(70, 6)` independent of group; synthetic identifiers `subsim-0NN`
(never a real cohort identifier).

## 5. Seeds

| set | seeds | use |
|---|---|---|
| null | 20000–20199 (200), shared by every estimator | C1/C2/C3 |
| pre-registered effect | 21000 | the C4 verdict rests on this run alone |
| supplementary effect | 21100–21104 | **context only**, never a verdict |
| pilot | 19000–19009 | generator/plumbing check only; **no C1–C4 outcome was computed and nothing is retained** (§8.6) |

No study seed overlaps any Stage 3 (1000–1059, 2000–2039) or Stage 4
(9000–9199, 9500–9519, 9600–9604) seed range. The seed-list digest is
recorded in the preregistration and in the evidence.

## 6. Estimators and the `ols` scope decision

| estimator | response | model | inference | gated |
|---|---|---|---|---|
| `pooled_delta_t` | `delta` | `group` | pTFCE | no |
| `ancova` | `delta` | `group + baseline (per-voxel) + age` | pTFCE | no |
| `mixedlm` | `session` | `group + session + age + group:session`, random subject intercept | pTFCE | **yes** (research acknowledgement) |
| `ols` | `session` | `group + session + age + group:session` | `none` | no |

**`ols` cannot be evaluated against C1/C2.** The shipped model compiler refuses
`inference='ptfce'` for `ols`:

```
[unsupported_inference] inference 'ptfce' is not supported for estimator
'ols'; supported methods are ['none', 'fdr']
```

This is deliberate (`group_model_spec.py`: *"Plain `ols` has no validated pTFCE
input and stays without pTFCE"*) and is enforced by
`tests/test_group_model_spec.py::test_ptfce_is_rejected_for_plain_ols` and by
`tests/test_cal_voxel_harness.py::test_the_shipped_compiler_still_refuses_ols_with_ptfce`.
C1/C2 count FWER-significant voxels, and FWER significance can only come from
pTFCE, so **no `ols` run can ever produce one**. C1/C2 for `ols` are therefore
recorded as *structurally not evaluable*; **no substitute FWER criterion was
invented**, and the `ols` null \|Z\| > 1.96 fraction is reported as an
observation only (the same treatment C3 already gets for non-pooled
estimators). The same structural limit makes the C4 centroid clause not
evaluable for `ols`; its sign and peak-location observations are still
reported.

This is the one place where the "C1/C2 for every estimator" contract cannot be
met literally, and it is reported as a blocker rather than worked around.

---

## 7. Results

Runs: 200 fresh null seeds per estimator (20000–20199) plus the single
pre-registered effect seed 21000 and five supplementary effect seeds
(21100–21104, context only). Every run went through the shipped CLI; all 800
null runs exited 0 and **no run was refused by the failure-fraction policy**.
Raw per-seed maps, run directories, per-seed records and CLI logs are retained
under `tmp/cal-voxel/`.

### 7.1 Null runs (200 seeds each)

| estimator | runs | evaluable | any-direction hits | positive | negative | C1 (≤ 12) | C2 (≤ 9 each) |
|---|---|---|---|---|---|---|---|
| `pooled_delta_t` | 200 | 200 | **7** | 3 | 4 | **pass** | **pass** |
| `ancova` | 200 | 200 | **1** | 1 | 0 | **pass** | **pass** |
| `mixedlm` | 200 | 200 | **3** | 1 | 2 | **pass** | **pass** |
| `ols` | 200 | 0 | — | — | — | **not evaluable** | **not evaluable** |

### 7.2 C3 (pooled-only)

| estimator | mean fraction of valid voxels with \|Z\| > 1.96 | verdict |
|---|---|---|
| `pooled_delta_t` | **0.04971** | **pass** (band 0.045–0.055) |
| `ancova` | 0.05012 | not applicable — observation only |
| `mixedlm` | 0.05016 | not applicable — observation only |
| `ols` | 0.02175 | not applicable — observation only |

The `ols` figure is **conservative, not defective**: the model has no random
subject intercept, so the residual variance used for the `group:session`
contrast includes the between-subject component and the standard error is
over-estimated (the observed Z maps have sd ≈ 0.86). It is reported as an
observation; C3 was pre-registered as pooled-only and no verdict is attached
to it.

### 7.3 Diagnostics

| estimator | exclusion mean / max | contrast df | resel count (mean) |
|---|---|---|---|
| `pooled_delta_t` | 0.21 % / 0.21 % | — | 1113.7 |
| `ancova` | 0.20 % / 0.21 % | 31 | 920.2 |
| `mixedlm` | 2.71 % / 4.01 % | 32 (`interaction`, `min(df_between, df_within)`) | 1074.7 |
| `ols` | 0.20 % / 0.21 % | 68 | — |

Failure-reason totals over the 200 null runs (per run in brackets):

| estimator | reasons |
|---|---|
| `pooled_delta_t` | `nonfinite_response` 1200 (6/run), `zero_variance` 1200 (6/run) |
| `ancova` | `constant_baseline` 1200 (6/run), `nonfinite_baseline` 529, `nonfinite_response` 598 |
| `ols` | `constant_response` 1200 (6/run), `nonfinite_response` 1127 |
| `mixedlm` | `boundary_fit` **28 572**, `constant_response` 1200 (6/run), `nonfinite_response` 1127 |

**MixedLM `boundary_fit` is a data-dependent exclusion, not a fixed one.** Per
run it averages **142.9 voxels (2.50 % of the 5 710-voxel mask)** and reaches a
maximum of **218 voxels (3.82 %)**. These voxels are excluded from the
effective pTFCE mask, so they change the `VOLUME` handed to `smoothest`, hence
the resel count, hence the FWER threshold — the exclusion is therefore part of
the inferential result, not a neutral bookkeeping detail. The MixedLM exclusion
fraction (mean 2.71 %, max 4.01 %) stays below the 5 % stop threshold, so no run
was refused, but it is above the 1 % MixedLM warn threshold in most runs.

The per-reason counters **report** no `optimizer_error`, no `singular_fit`, no
`fit_error` and no `nonconverged` voxel in any of the 800 null runs, and the
MixedLM default chain (`bfgs → powell → nm`) was used with `reml = true`,
`maxiter = 200`. This states only what the counters recorded; it is **not** a
claim that no fit difficulty occurred — the `boundary_fit` population above is
exactly such a difficulty, and the reported counters say nothing about
convergence quality inside the accepted voxels.

**`ols` nulls carry no inferential evidence.** The 200 `ols` null runs exist
only to characterise the estimator's Z maps (`|Z| > 1.96` observation, §7.2);
because the shipped pipeline offers `ols` no FWER correction, they cannot
support a false-positive claim of any kind. A future design would need either a
preregistered FDR-based criterion or the removal of `ols` from C1/C2; **no new
result was produced here.**

### 7.4 C4 — planted effect, pre-registered seed 21000

| estimator | sign | peak voxel | distance to blob centre | max \|Z\| | FWER threshold | significant voxels | centroid distance | C4 |
|---|---|---|---|---|---|---|---|---|
| `pooled_delta_t` | + | (9, 9, 10) | 1.0 | 5.110 | 4.627 | 23 | 0.633 | **FAIL** |
| `ancova` | + | (9, 9, 8) | 1.0 | 4.655 | 4.571 | 14 | 0.525 | **FAIL** |
| `mixedlm` | + | (9, 9, 10) | 1.0 | 4.985 | 4.619 | 15 | 0.686 | **FAIL** |
| `ols` | + | (9, 9, 10) | 1.0 | 5.008 | — | — | — | **not evaluable** (no FWER cluster possible) |

**C4 fails for every estimator that can be evaluated, and the failure is
reported, not relaxed.** The sign is correct, the effect is clearly detected
(14–23 FWER-significant voxels) and the significant-cluster centroid is well
inside the 2.0-voxel tolerance (0.52–0.69 voxels). What fails is the
pre-registered **exact peak-location clause**: the largest effect in the map
lands one voxel from the blob centre, and Stage 4's own machine-backed
semantics treat a non-zero peak distance as `location_correct = false`
(Stage 4 seed 9604: peak distance 1.414 → `location_correct: false`).

Supplementary effect runs (context only, never a verdict):

| estimator | exact peak location recovered | significant cluster produced |
|---|---|---|
| `pooled_delta_t` | 2 / 5 | 3 / 5 |
| `ancova` | 1 / 5 | 4 / 5 |
| `mixedlm` | 1 / 5 | 3 / 5 |
| `ols` | 1 / 5 | — (no FWER correction available) |

This shows the exact-peak-voxel clause is a low-probability event in this
regime (roughly 20–40 % per run), not an estimator defect. **The criterion was
not relaxed, the effect was not enlarged and the verdict rests on the single
pre-registered run.**

**How the C4 result must be read — interpretation only, not a result.** The
C4 verdicts above stand exactly as computed: **C4 FAIL** for `pooled_delta_t`,
`ancova` and `mixedlm`, and not evaluable for `ols`. The following reading is
an **interpretation offered by this document**, not an additional result and
not a revision of any criterion: the failure is driven by a single clause
(peak effect voxel exactly at the blob centre) whose probability of being met
per run is low in this noise regime, while the sign is correct, the effect is
detected with 14–23 FWER-significant voxels and the significant-cluster
centroid sits 0.52–0.69 voxels from the blob centre, well inside the
2.0-voxel tolerance. It is therefore **not evidence of an estimator defect** —
that is an interpretation, and it does not soften the FAIL. Two things would be
needed for a future design, and **neither is done here**: (a) a **preregistered
location tolerance** for the peak voxel instead of an exact-voxel requirement,
and (b) **more pre-registered effect seeds** so the C4 verdict does not rest on
one run. The historical Stage 4 C4 criterion is **unchanged** by this study —
it was copied, not reinterpreted, and it is still the criterion the verdicts
above were computed against. Every output remains `NOT CALIBRATED`; no
real-cohort or whole-brain claim is made anywhere in this document.

### 7.5 Verdicts

| estimator | C1 | C2 | C3 | C4 | overall |
|---|---|---|---|---|---|
| `pooled_delta_t` | 7 — pass | 3 / 4 — pass | 0.04971 — pass | **FAIL** | **FAIL** |
| `ancova` | 1 — pass | 1 / 0 — pass | n/a (0.05012 observed) | **FAIL** | **FAIL** |
| `mixedlm` | 3 — pass | 1 / 2 — pass | n/a (0.05016 observed) | **FAIL** | **FAIL** |
| `ols` | not evaluable | not evaluable | n/a (0.02175 observed) | not evaluable | **not evaluable** |

**MixedLM C4 remains a failure.** In this study it fails on the
exact-peak-location clause (Stage 4's MixedLM C4 failed on the
no-significant-cluster clause: max |Z| 3.769 against an FWER threshold of
3.903). The historical Stage 4 numbers were context, not targets, and were
neither reproduced nor manipulated.

---

## 8. Deviations and limitations (stated, not hidden)

1. **`ols` C1/C2 cannot be evaluated** (§6). This is the one place where the
   "C1/C2 for every estimator" contract is not met literally; it is a
   structural property of the shipped pipeline, and no substitute FWER
   criterion was invented. The 200 `ols` null runs therefore provide **no
   inferential evidence** (§7.3). Needs approval.
2. **Bounded subvolume, not whole brain.** 5 710 in-mask voxels out of the
   292 019 of the project dilated mask. From the **observed** MixedLM cost —
   200 null runs, mean 154.9 s each over 5 710 voxels = 0.0271 s per in-mask
   voxel — a whole-brain MixedLM run would take ≈ 2.2 h and the mandatory 200
   runs ≈ **440 h**; that was **not attempted**. The C1/C2 thresholds are
   absolute counts out of 200 and were not rescaled. Whole-brain dilated-mask
   calibration remains outstanding.
3. **Preregistration omission closed after the fact (no criterion, seed,
   effect, mask, cohort or estimator configuration changed).** The
   preregistered ANCOVA spec declares a baseline covariate named
   `baseline_score`, and the shipped compiler additionally requires a column of
   that name in the analysis table as a cohort pre-check. The first ANCOVA run
   failed with `[missing_column] model variable 'baseline_score' is not present
   in the analysis table`. The generator was then given a declared
   `baseline_score` column drawn from a **separate RNG stream**
   (`default_rng([seed, 20261222])`), with constants
   `BASELINE_SCORE_MEAN = 100.0`, `BASELINE_SCORE_SD = 15.0`,
   `BASELINE_SCORE_STREAM_TAG = 20261222`. The scalar is **inert**: it is a
   cohort pre-check only, and the engine still rebuilds the per-voxel baseline
   regressor from the baseline map. The **earliest retained run postdates the
   fix** (fix 02:17:52Z, earliest retained artefact 02:18:14Z). Recorded in
   `docs/developer/cal-voxel-deviations.json` (`DEV-01`); the preregistration
   was **not** edited.
   * *What was verified at the time:* immediately after the fix, the
     regenerated effect-seed-21000 dataset was compared map by map against the
     pre-fix dataset and all 77 maps were bit-identical. That comparison ran in
     a temporary directory and the pre-fix dataset has since been deleted, so
     it is **not universally auditable now** and is reported as a statement of
     what was checked at the time.
   * *What is independently reconstructible:* the current generator can be
     re-run for any sampled seed and compared bit-for-bit against the retained
     dataset (`cal_voxel_harness.py verify-dataset`). During this closeout five
     sampled seeds were reconstructed — null 20000, 20050, 20100, 20199 and
     effect 21000 — and every one reproduced **77/77 maps bit-identical** with
     an identical participant table. This makes the retained results auditable
     for the sampled seeds; it does **not** re-prove the original pre-fix
     comparison for seeds that were not sampled.
4. **Harness corrections after preregistration** (`DEV-02`): a run refused by
   the failure-fraction policy is now reported as
   `inference_refused_by_failure_policy` and is **not** silently dropped from
   the C1/C2 denominator (no run hit that state); the per-contrast df map is
   read from `contrast_df.nii.gz`; the evidence records executed-versus-
   preregistered code hashes; `aggregate` accepts `--output` so the retained
   evidence file is never overwritten; and an **integrity gate** now runs
   before `prepare` (when a preregistration exists), `run-one` and `run-all`.
   * **The harness that actually executed the study is not the harness in this
     worktree.** The executed version is the intermediate one whose SHA-256 is
     `8a98ad7b8dbc803d04b431708b172936dc0278146538dad01b929ddb39b3fbbc`,
     recorded as `code_hashes.executed["script/cal_voxel_harness.py"]` in the
     retained evidence file. **Its source is not archived**: the file was edited
     again during the closeout and the intermediate content was not preserved.
     The current harness (`b5a33107…`, pinned by `DEV-02`) is a later version
     and must not be read as the code that produced the retained records.
   * **How record-level equivalence was established.** Not by retaining the
     intermediate harness, but by (a) **independent recomputation from the
     retained maps** — the generator was re-run for sampled seeds and every map
     compared bit-for-bit (§8.3, five seeds, 77/77 each) — and (b) **exact
     re-aggregation**: the retained per-seed records were re-aggregated with the
     current, frozen-threshold code and produced verdicts, null summaries and
     effect entries identical to the retained evidence (§12). That is a
     statement about the retained records being reproducible from the retained
     inputs and records; it is not a claim that the intermediate source can be
     re-inspected.
5. **Integrity gate (closeout + final review).** Before preparing or running,
   the harness compares the current code hashes, criteria constants, seed sets,
   estimator-spec hashes **and every bound design constant** against the frozen
   preregistration and **refuses on any uncovered drift**. The bound design
   constants are the complete machine-comparable set — geometry, planted
   effect, cohort and generator (28 constants, including `BLOB_AMPLITUDE`,
   `SUBJECT_SD` and `N_SINGLE_WAVE_SUBJECTS`), not an ad-hoc subset; free-text
   statements in the preregistration are not machine-comparable and are
   documented as unbound. Criteria, seeds, specs and design constants must
   match exactly — there is no deviation mechanism for them. Code-hash drift is
   tolerated only when a record in `docs/developer/cal-voxel-deviations.json`
   names the file, carries `reviewed: true` plus a non-empty `authorisation`,
   **and pins the content hash it approved** (`approved_file_hashes`), so a
   covered file cannot drift indefinitely: a covered file whose current hash
   differs from its pin is refused, and a covered file with no pin is refused
   too. Verdict thresholds are read from the **frozen preregistration**, never
   from the live `design.CRITERIA` mapping. Re-aggregating the retained records
   with the frozen-threshold code reproduces the retained verdicts **exactly**
   (see §12); the retained evidence file was not overwritten.
6. **Pilot seeds: what was and was not computed.** Seeds 19000–19009 were
   declared for a generator/plumbing check only. What was computed: ten pooled
   null runs and one MixedLM null run, used to confirm that the generator, the
   mask crop, the pTFCE chain and the MixedLM gating behaved as declared. What
   was **not** computed: no C1, C2, C3 or C4 outcome was ever derived from
   them, and no pilot record, map, run directory or log is retained — the pilot
   artefacts were deleted before the study runs, so **no retained pilot
   evidence exists** and none may be cited. Because those artefacts are gone,
   the pilot outputs **and their timing are not independently auditable**;
   only this statement of what was run remains, and it is not evidence.
7. **Preregistration `evidence_layout` strings do not match the actual layout.**
   The frozen preregistration says `per_seed_records:
   "records/<estimator>.jsonl"` and `raw_maps: "data/seed-<seed>/"`. The actual
   retained layout is `records/<estimator>/seed-<seed>.json` (one JSON file per
   run, which is what makes concurrent workers safe) and
   `data/{null,effect}-seed-<seed>/` (the effect flag is part of the directory
   name). The preregistration is immutable and was not edited to match; the
   discrepancy is recorded here.
8. **Synthetic smoothness regime.** The smoothness is measured on the Z map
   handed to `smoothest` and is synthetic and declared (≈ 3.46 mm FWHM mean for
   the pooled nulls, 3.06–4.06 mm). No claim is made that it represents the
   real cohort's residual smoothness, and the generator is Gaussian /
   exchangeable / equal-variance with a global null only (§4).
9. **One mask size, one smoothness regime, one contrast per estimator, one
   pre-registered effect seed.** Monte-Carlo uncertainty at n = 200 is reported
   with Wilson and Clopper-Pearson intervals in the evidence.
10. **The preregistration records the absolute external-tool paths used**
    (`tools` block). The repository privacy scanner flags those as
    `absolute_user_path`; the preregistration is immutable and was **not**
    edited to remove them. The finding is reported here instead.

## 9. What this study does and does not establish

* It establishes that, on **synthetic** data on a bounded subvolume of the
  project dilated 2 mm MNI mask, the three pTFCE-capable estimators are
  **conservative** at the any-direction 10 % nominal level (C1/C2 comfortably
  under the pre-registered thresholds) and that the pooled null marginal
  |Z| > 1.96 rate is on target (C3) — and that this holds **for this regime
  only**: a global null (no group, session or interaction effect), Gaussian,
  exchangeable and equal-variance components, near the observed ≈ 3.5 mm Z-map
  smoothness (3.06–4.06 mm for the pooled nulls). It is not evidence about any
  other null structure, about heteroscedastic or heavy-tailed data, about
  non-stationary smoothness, or about a smoother or rougher regime.
* The missingness is **declared simulated missingness**, not demonstrated
  realistic prevalence: the single-wave subjects, the missing-age subjects and
  the non-finite / constant voxels are planted at declared counts, and nothing
  in this study shows that those counts resemble the real cohort's missingness.
* It does **not** establish calibration. Every output stays `NOT CALIBRATED` /
  exploratory; no real-cohort run is enabled.
* It does **not** clear the MixedLM research gate, which stays default-off.
* It does **not** provide a whole-brain calibration.

## 10. Checks

```bash
python -m pytest tests/test_cal_voxel_harness.py -q          # 49 passed (26 original + 14 closeout + 9 final review)
python script/cal_voxel_harness.py verify                    # preregistration hash
python script/cal_voxel_harness.py verify-integrity          # code / criteria / seeds / specs vs frozen
python script/cal_voxel_harness.py verify-dataset --work tmp/cal-voxel --seed 20000
python script/ui_help_registry.py --check                    # REGISTRY CHECK OK
python script/generate_ui_page_inventory.py --check          # OK
python script/scan_user_facing_strings.py --gate             # GATE OK
python -m pytest tests/test_group_model_spec.py tests/test_group_voxel_model_engine.py \
  tests/test_group_voxel_run.py tests/test_group_ptfce_adapter.py tests/test_group_voxel_fdr.py \
  tests/test_group_voxel_pipeline.py tests/test_group_voxel_builder_ui.py \
  tests/test_group_custom_voxel_cli.py tests/test_group_voxel_stage4.py \
  tests/test_group_custom_hpc.py tests/test_group_custom_run_results.py \
  tests/test_group_ptfce_local_config.py -q                  # 649 passed, 2 skipped
```

## 11. Evidence layout (session-local, not committed)

| artefact | path |
|---|---|
| preregistration + hash | `docs/developer/cal-voxel-preregistration.json`, `.sha256` |
| cropped analysis mask | `tmp/cal-voxel/mask/analysis_mask_subvolume.nii.gz` |
| raw simulated maps, manifests, participant tables | `tmp/cal-voxel/data/{null,effect}-seed-<seed>/` |
| run directories (all outputs, pTFCE metadata) | `tmp/cal-voxel/derivatives/<estimator>-seed-<seed>/` |
| per-seed records | `tmp/cal-voxel/records/<estimator>/seed-<seed>.json` |
| per-run CLI logs | `tmp/cal-voxel/logs/<estimator>-seed-<seed>.log` |
| aggregated evidence + verdicts | `tmp/cal-voxel/evidence/cal-voxel-evidence.json` |

## 12. Closeout of 2026-12-22 (scientific review / validator notes)

Nothing was rerun: the 800 null runs, the effect runs, every input map, every
run result, every raw record and the immutable preregistration are unchanged.

* **Integrity gate added** (§8.5): `prepare` (when a preregistration already
  exists), `run-one` and `run-all` now refuse on uncovered drift in code
  hashes, criteria, seeds or estimator specs. `verify-integrity` prints the
  full comparison.
* **Verdict thresholds now come from the frozen preregistration.** Re-
  aggregating the retained records with the new code produced verdicts,
  null summaries and effect entries **identical** to the retained evidence
  file; the re-aggregation was written to
  `tmp/test-results/cal-voxel-closeout-fixes-20261222/evidence-reaggregation.json`
  and the retained `cal-voxel-evidence.json` was **not** overwritten.
* **Sampled-seed reconstruction** of five seeds (null 20000, 20050, 20100,
  20199; effect 21000): 77/77 maps bit-identical and identical participant
  tables in every case (§8.3).
* **Deviation records** `DEV-01` (baseline_score column and constants) and
  `DEV-02` (harness integrity/aggregation) are in
  `docs/developer/cal-voxel-deviations.json`; the preregistration was not
  edited.
* **New focused tests**: 14 added at the closeout (criteria drift refusal,
  seed drift refusal, spec drift refusal, uncovered code drift refusal,
  reviewed/authorised record requirement, absent deviation file,
  shipped-record audit, baseline constants recorded, frozen-criteria authority,
  no live criterion constant in the harness, malformed frozen criteria, missing
  retained dataset) and 9 added at the final review (binding-table
  completeness, no design-constant drift, `BLOB_AMPLITUDE` / `SUBJECT_SD` /
  `N_SINGLE_WAVE_SUBJECTS` refusal, covered file drifting beyond its approved
  pin, record without pinned hashes, every shipped record pinning its files,
  `DEV-01` still explicitly authorised) — **49 focused tests in total, all
  passing**.

## 13. Final review of 2026-12-22 (nonblocking notes applied)

Nothing was rerun: the 800 null runs, the effect runs, every input map, every
run result, every raw record and the immutable preregistration are unchanged.

* **Integrity gate added** (§8.5): `prepare` (when a preregistration already
  exists), `run-one` and `run-all` now refuse on uncovered drift in code
  hashes, criteria, seeds or estimator specs. `verify-integrity` prints the
  full comparison.
* **Verdict thresholds now come from the frozen preregistration.** Re-
  aggregating the retained records with the new code produced verdicts,
  null summaries and effect entries **identical** to the retained evidence
  file; the re-aggregation was written to
  `tmp/test-results/cal-voxel-closeout-fixes-20261222/evidence-reaggregation.json`
  and the retained `cal-voxel-evidence.json` was **not** overwritten.
* **Sampled-seed reconstruction** of five seeds (null 20000, 20050, 20100,
  20199; effect 21000): 77/77 maps bit-identical and identical participant
  tables in every case (§8.3).
* **Deviation records** `DEV-01` (baseline_score column and constants) and
  `DEV-02` (harness integrity/aggregation) are in
  `docs/developer/cal-voxel-deviations.json`; the preregistration was not
  edited.
* **New focused tests**: 14 added at the closeout (criteria drift refusal,
  seed drift refusal, spec drift refusal, uncovered code drift refusal,
  reviewed/authorised record requirement, absent deviation file,
  shipped-record audit, baseline constants recorded, frozen-criteria authority,
  no live criterion constant in the harness, malformed frozen criteria, missing
  retained dataset) and 9 added at the final review (binding-table
  completeness, no design-constant drift, `BLOB_AMPLITUDE` / `SUBJECT_SD` /
  `N_SINGLE_WAVE_SUBJECTS` refusal, covered file drifting beyond its approved
  pin, record without pinned hashes, every shipped record pinning its files,
  `DEV-01` still explicitly authorised) — **49 focused tests in total, all
  passing**.

## 14. Closeout record — structural gaps (deep-audit conditions, 2026-12-22)

**Everything in this study remains `NOT CALIBRATED` / exploratory. No
real-cohort inference is enabled, no whole-brain calibration is claimed, and
nothing here authorises a real run.**

### 14.1 Structural gaps accepted as *not evaluated* — never as passes

| gap | status | why |
|---|---|---|
| `ols` **C1** | **STRUCTURAL GAP — NOT EVALUATED** | the shipped compiler refuses `inference='ptfce'` for `ols`, so no `ols` run can produce an FWER-significant voxel; C1 counts exactly those |
| `ols` **C2** | **STRUCTURAL GAP — NOT EVALUATED** | same cause |
| `ols` **C4 centroid clause** | **STRUCTURAL GAP — NOT EVALUATED** | the clause needs a significant cluster, which requires the FWER correction `ols` cannot be given |

These three are recorded as **`pass: null` / not evaluable** in the evidence and
in §7.5. They are **not passes, not near-misses and not partial credit**: no
criterion was substituted, relaxed or invented for them, and no `ols` verdict of
any kind exists. The 200 `ols` null runs are characterised descriptively only
(§7.2, §7.3) and carry no inferential evidence.

### 14.2 Accepted limitation for study closeout

This closeout records the three gaps above as an **accepted limitation of the
study as designed**, on the basis that the cause is a deliberate, tested
property of the shipped pipeline (`unsupported_inference` for `ols` + `ptfce`,
enforced by `tests/test_group_model_spec.py::test_ptfce_is_rejected_for_plain_ols`
and by `tests/test_cal_voxel_harness.py::test_the_shipped_compiler_still_refuses_ols_with_ptfce`)
rather than a study defect.

**This acceptance is subject to explicit user approval of that exception.** It
is recorded here as a proposal for the record, not as a self-granted waiver: no
new criterion was invented, no existing criterion was relaxed, and the
acceptance does not change any verdict, any evidence file or the immutable
preregistration.

### 14.3 What this closeout does not do

* It does not clear the `NOT CALIBRATED` stamp on any output.
* It does not enable a real-cohort run, a whole-brain calibration or any real
  inference.
* It does not change C4: **C4 remains FAIL** for `pooled_delta_t`, `ancova` and
  `mixedlm`, and the "not an estimator defect" reading stays an
  **interpretation only** (§7.4).
* It does not commit or push anything; the study files are uncommitted.

### 14.4 Executed-harness and interim-aggregation disclosures

Recorded in §8.4 (executed harness `8a98ad7b…`, source not archived;
record-level equivalence established by independent recomputation from retained
maps and exact re-aggregation) and §2 (interim aggregation ≈02:37Z during the
MixedLM batch, overwritten 04:48Z, with no code/design/spec change after
02:17:58Z and therefore no possibility of tuning).

Nothing was rerun: the 800 null runs, the effect runs, every input map, every
run result, every raw record and the immutable preregistration are unchanged.

* **Integrity gate strengthened.** The gate now also compares the complete
  bound set of design constants — geometry, planted effect, cohort and
  generator, 28 constants in all — against the frozen preregistration, and
  every deviation record must pin the content hash it approved
  (`approved_file_hashes`), so a covered file cannot drift indefinitely. A
  covered file whose current hash differs from its pin, or that has no pin at
  all, is refused. `DEV-01` remains explicitly authorised and is now pinned to
  the approved `cal_voxel_design.py` / `cal_voxel_generate.py` content.
* **Pilot timing wording corrected.** §2 and §8.6 now state that the immutable
  preregistration preceded any **study** map or result — not every exploratory
  step — and that the pilot artefacts **and their timing are not independently
  auditable** because they were deleted.
* **Summary qualified.** §9 now scopes the conservatism finding to this
  global-null, Gaussian, exchangeable, equal-variance regime near the observed
  ≈ 3.5 mm Z-map smoothness (3.06–4.06 mm for the pooled nulls), and describes
  the missingness as **declared simulated missingness, not demonstrated
  realistic prevalence**.


