# Publication readiness — local quarantine and blocking remediation (2026-12-11)

Status: **remediation in progress. This document does not assert ethics approval,
data-transfer permission, or publishability.** It records what was changed
locally, why, and what still blocks a public push. Publication strategy remains
a pending user decision.

## 1. Scope

This pass addressed the blocking findings from an independent audit of the
unpublished commit range on `feature/connectivity-analysis`
(`origin/feature/connectivity-analysis` → local `HEAD`). It was deliberately
disjoint from the concurrently active visualization lane.

No staging, commit, push, fetch, or history rewrite was performed. Original
local Git history is preserved.

Baseline for the measurements below is `5481b9d`. While this pass was running,
the concurrent visualization lane added `1cf90c2` on top of it; that commit
touches none of the paths in this document, and the privacy-scan baseline is
identical when measured against either commit.

### Subject-identifier ranges treated as potentially real

The independent publication audit found tracked QC reports covering:

- longevity subjects in the range **033–082** (also documented in `AGENTS.md`),
- loneliness subjects in the range **001–040**,
- longevity subjects in the range **101–113**.

An earlier draft of this work assumed that the low-numbered longevity labels and
the 101–113 longevity labels were synthetic simply because `AGENTS.md` documents
only 033–082 for longevity. **That assumption was wrong and has been removed.**
Every subject label in the union range **001–113** is now treated as potentially
real. No real data was inspected to decide this.

## 2. Quarantined files (untracked, gitignored, local only)

Five tracked paths were moved with a plain `mv` (no `git mv`, nothing staged)
into:

```
tmp/publication-quarantine-2026-12-11/
```

`tmp/` is already covered by `.gitignore`, so the quarantine is untracked by
construction. The working tree shows these as **unstaged deletions**; the
deletion from the next commit is intentional and must be staged deliberately by
the user.

| Quarantined path (was) | Kind | Rationale |
|---|---|---|
| `docs/reports/protocol_dicom_recovery_2026-12-05.tsv` | subject-level QC report | One row per protocol finding, keyed by study subject/session. Per-subject operational detail, not a publishable artifact. |
| `docs/reports/protocol_dicom_recovery_2026-12-05.md` | subject-level QC report | Narrative companion to the TSV above; names specific study sessions. |
| `docs/reports/protocol_recovery_execution_2026-12-05.md` | subject-level QC report | Per-session recovery execution status for specific study sessions. |
| `docs/reports/identity-safety-remediation-2026-12-09.md` | subject-level report | Per-project backfill counts and backup paths tied to study sessions. |
| `tmpdifumo02.nii.gz` | binary at repository root | Unreferenced data file at the repository root, which the root whitelist in `AGENTS.md` §1 forbids. The privacy scanner could not verify it as a synthetic fixture. |

A sixth quarantine entry, `tfce-cluster-fsldir-portability.patch`, is a
preserved local patch, not a quarantined tracked file (see section 5).

No subject rows or identifiers from the quarantined reports were read into, or
copied into, any new file. The files remain intact on disk inside the
quarantine; nothing was deleted.

### Reference cleanup

The only tracked cross-reference was the sibling link from
`protocol_dicom_recovery_2026-12-05.md` to its own `.tsv`; both were quarantined
together. After the moves, `git grep` finds **no** tracked reference to any of
the five paths.

## 3. Subject-label remediation in `tests/ingest`

Every subject label in the potentially-real range **001–113** was replaced with
an unambiguous `9xx` synthetic label. The mapping is injective and
**order-preserving**, so any test that depends on sorted subject order keeps
behaving identically.

The mapping is given as bare numeric values (the BIDS `sub-` prefix is omitted
here so that this document does not itself restate a possibly-real label):

| Original number | Replacement | | Original number | Replacement |
|---:|---:|---|---:|---:|
| 1 | 902 | | 89 | 939 |
| 2 | 903 | | 90 | 940 |
| 3 | 904 | | 100 | 960 |
| 4 | 905 | | 101 | 961 |
| 21 | 921 | | 102 | 962 |
| 33 | 933 | | 112 | 963 |
| 34 | 934 | | | |

`sub-998` and `sub-999` were already synthetic and are unchanged.

Bare numeric participant/patient identifiers that participate in subject-digit
comparison were remapped with the **same** table, so every match / mismatch
outcome is preserved exactly:

- DICOM `PatientID` literals in `test_bids_recovery.py`, `test_dashboard_cache.py`,
  `test_data_checks.py`, `test_ingest_summary.py`, `test_metadata_index.py`.
- The BIDS `entities.sub` value in `test_reassign.py`.
- Participant IDs inside CSV/TSV blobs in `test_participants.py`, including the
  single-digit `1` used to exercise numeric-equivalence resolution.

`test_paths_auth.py::test_normalize_subject_id` was rewritten rather than
remapped, so that it exercises the same three normalization branches
(exact match, zero-padding of an unregistered label, and numeric-equivalence
resolution of a padded input) using only `9xx` labels plus a padded *input*
string.

### Patient identifiers and personal names

| File | Change |
|---|---|
| `test_identity_cases.py` | Foreign patient ID/name and the main patient ID replaced with synthetic `SYNTH-FOREIGN-900123` / `SYNTH-MAIN-0902` and `SYNTHPATIENT ALPHA` / `SYNTHPATIENT OMEGA`. The "foreign identifier must not reach committed history" check was widened from one assertion to two (name **and** ID). |
| `test_identity_safety.py` | Same identifier/name replacements across the note-guard, override-reason, backfill and ledger-redaction cases. |
| `test_ingest_summary.py` | Placeholder personal names replaced with `SYNTHPATIENT ALPHA/BETA/GAMMA`, including the punctuation-normalization and spelling-variant pairs. |
| `test_subject_swap.py` | Placeholder personal names replaced with `SYNTHPATIENT DELTA/EPSILON`. |
| `test_identity_history.py` | Placeholder personal-name spelling trio replaced with `SYNTHPATIENT ZETA/-ZETA/ETA`. |
| `test_participants.py` | Two placeholder personal names with Chinese characters replaced with `SYNTHPATIENT ALPHA/BETA` and `合成測試甲` / `合成測試乙`, preserving the non-ASCII column-preservation behaviour under test. |

Synthetic identifiers were chosen so that the identity-anchor logic (which
compares the digits of `PatientID` against the digits of the target subject
label) keeps producing the same match / no-match outcomes, and so that the
review-note guard still rejects each identifier through the same code path.

## 4. Real-data defaults removed (`tests/ingest`)

No test in `tests/ingest` now defaults to a real study path, a developer home
directory, a real DICOM directory, or a real subject ID.

`tests/ingest/conftest.py` defines an opt-in gate. Real-data integration tests
**skip by default** and only run when the operator opts in:

| Variable | Purpose |
|---|---|
| `NEUCONN_TEST_REAL_DATA_ROOT` | Project root containing `bids/` and `dicom/`. Master switch. |
| `NEUCONN_TEST_REAL_SAMPLE_SUBJECT` | BIDS label of the sample subject. |
| `NEUCONN_TEST_REAL_SAMPLE_SESSION` | Session label of the sample session (default `ses-01`). |
| `NEUCONN_TEST_REAL_SAMPLE_DICOM_DIR` | Sample DICOM session directory, relative to the root. |
| `NEUCONN_TEST_REAL_OTHER_SUBJECT` | BIDS label of the "different subject" scan for T1 separation. |
| `NEUCONN_TEST_REAL_OTHER_SESSION` | Second session of the same-subject pair (default `ses-02`). |
| `NEUCONN_TEST_FSL_DIR` | FSL installation used by `compare_t1`. |
| `NEUCONN_TEST_ELASTIX_PYTHON` | ITK-Elastix interpreter used by `compare_t1`. |

Per-file outcome:

- `conftest.py` — hardcoded tool paths replaced with paths under the temporary
  project root; the real-DICOM fixture is now opt-in; the synthetic
  `participants.tsv` now lists only `9xx` labels.
- `test_golden.py` — remains a real-data round-trip test, now fully opt-in. All
  expected paths are derived from the configured subject/session instead of
  being hardcoded.
- `test_t1_identity.py` — the two real-data calibration tests are opt-in; the
  two deterministic synthetic tests are unchanged and still run by default.
- `test_mapping.py` — the rules file is resolved from the repository root
  instead of an absolute developer path.
- `test_paths_auth.py` — `test_project_roots_do_not_collide` now uses a
  deterministic synthetic registry (and additionally asserts non-nesting in both
  directions); a new opt-in `test_configured_project_roots_do_not_collide`
  preserves the original deployed-registry check.

The opt-in real-data tests were **not** executed in this pass.

## 5. Canonical-script duplication resolved

The three shell scripts added under the unpublished top-level `scripts/`
directory were compared byte-for-byte against the pre-existing tracked
`script/fsl/` counterparts (compared as `HEAD` blobs, so the comparison is
authoritative):

| Unpublished file | Canonical counterpart | Verdict |
|---|---|---|
| `scripts/cluster.sh` | `script/fsl/cluster.sh` | **byte-identical duplicate** |
| `scripts/tfce-cluster.sh` | `script/fsl/tfce-cluster.sh` | **byte-identical duplicate** |
| `scripts/tfce-cluster2.sh` | `script/fsl/tfce-cluster.sh` | **functionally distinct** |

Resolution:

- `scripts/cluster.sh` and `scripts/tfce-cluster.sh` are **not** re-added under
  `script/`. Their working-tree copies are unstaged deletions, and no second
  copy exists. Nothing unique was lost: the byte-identical canonical files
  `script/fsl/cluster.sh` and `script/fsl/tfce-cluster.sh` remain on disk and
  were **not modified** (their SHA-256 values are unchanged).
- `scripts/tfce-cluster2.sh` was moved to `script/tfce-cluster2.sh` and is
  retained there, because it is functionally distinct from the canonical
  `script/fsl/tfce-cluster.sh`:
  - it requires `corrpthr` and `cluszthr` as explicit positional arguments
    instead of defaulting `corrpthr` to 0.95 and deriving `cluszthr` from the
    data range;
  - it performs a single combined `fslmaths … -thr … -bin -mul …` into the
    output directory instead of building a separate mask, multiplying, and
    `immv`-ing two images;
  - it invokes `fsl-cluster` **without** `-p 1`;
  - it has no `fstat` handling and a different output-directory / `-k` argument
    contract.
  No cluster algorithm was changed.

`script/tfce-cluster2.sh` previously hardcoded a personal FSL installation
path. That line was replaced with a portable resolution:

1. `NEUCONN_FSLDIR` (explicit override; mirrors the app's
   `external_tools.fsl_dir`),
2. an `FSLDIR` already exported by a sourced FSL environment,
3. common system-wide install roots,
4. otherwise fail closed with a clear message.

The same portability change was prepared for `tfce-cluster.sh` but is **not
applied**: the canonical `script/fsl/tfce-cluster.sh` is pre-existing tracked
content that this cleanup was told not to modify, and no tracked caller
requires it. The prepared change is preserved locally as
`tmp/publication-quarantine-2026-12-11/tfce-cluster-fsldir-portability.patch`
so it can be applied deliberately if the user chooses.

### Reference checks

`git grep` finds **no** tracked reference to `scripts/cluster.sh`,
`scripts/tfce-cluster.sh`, `scripts/tfce-cluster2.sh`, `script/cluster.sh` or
`script/tfce-cluster.sh`. All existing tracked references already point at the
canonical `script/fsl/` path (`.github/extensions/README.md`,
`.github/extensions/skill-statsmodels-fsl.md`, and the docstrings/comments in
`neuconn_app/utils/group_cluster_analysis.py`, which is a Python
reimplementation and does not execute these shell scripts). No reference needed
updating.

**Known external-caller risk:** any untracked or out-of-repository caller that
still invokes the old `scripts/…` paths will break. This cannot be detected
from inside the repository.

## 6. Verification performed

- `pytest tests/ingest` — **297 passed, 4 skipped** (all four are the opt-in
  real-data tests). Baseline before this pass was 299 passed, 1 skipped.
- `pytest tests/test_privacy_scan.py tests/test_a4_static.py
  tests/test_scan_user_facing_strings.py tests/test_ui_page_inventory.py` —
  **109 passed**.
- `bash -n` on the retained script — clean; fail-closed FSLDIR path verified.
- Privacy scan of an exported "intended next commit" tree (all tracked paths
  still present on disk, plus the one relocated script and this document),
  611 files:

  | Rule | Before (HEAD) | After |
  |---|---:|---:|
  | `patient_identifier` | 10 | **0** |
  | `real_subject_id` | 443 | 385 |
  | `absolute_user_path` | 308 | 290 |
  | `unverified_binary_or_data` | 5 | 4 |
  | `patient_name_literal` | 29 | 28 |
  | `birth_date_literal` | 3 | 3 |
  | `email_address` | 45 | 45 |
  | `real_credentials_path` | 2 | 2 |
  | `real_data_reference` | 1 | 1 |
  | **Total** | **846** | **758** |

  Within `tests/ingest` alone the scan drops from 84 findings to 28, and the
  remaining 28 are exclusively `patient_name_literal` / `birth_date_literal`
  hits on obviously synthetic literals (`TEST PERSON`, `REFERENCE NAME`,
  `SYNTHPATIENT …`). Those context rules cannot distinguish synthetic from
  real and will keep firing on identity fixtures.

- **Ad-hoc audit-range scan** (read-only, `script/privacy_scan.py` not
  modified) over the same exported tree using the union range 001–113:
  **0 hits inside `tests/ingest`**; **1205 hits across 115 tracked files
  outside it** (`script/` 454, `neuconn_app/` 353, `tests/` 184, `docs/` 104,
  `logs/` 74, `.github/` 32, root 4). See remaining risks.

- Root/layout check: the only tracked root files that will remain after the
  intended deletions are `.gitignore`, `AGENTS.md`, `CLAUDE.md`,
  `QUICK_START.md`, `pytest.ini`, and `run.sh`. The top-level `scripts/`
  directory holds no tracked content once the three relocated scripts are
  staged as deletions; it retains only untracked local material.

No E2E or full active-lane suite was run in this pass; another task owns that lane.

### CI coverage for the synthetic ingest suite

The Playwright workflow (`.github/workflows/playwright.yml`) now runs the
synthetic `tests/ingest` suite as a dedicated step, `A4 synthetic ingest tests`,
immediately after the `A3 static tests` step:

```yaml
- name: A4 synthetic ingest tests
  env:
    NEUCONN_TEST_REAL_DATA_ROOT: ""
  run: |
    python -m pytest tests/ingest -q
```

`NEUCONN_TEST_REAL_DATA_ROOT` is forced empty for this step, so the four
opt-in real-data tests stay skipped on CI. The step records **297 passed,
4 skipped**, the same outcome reproduced locally.

**Update (privacy-scanner coverage pass).** `tests/ingest` is now **also**
gated by the source privacy gate: the scanner's subject range was widened to
the audited study ranges, its label boundaries were corrected so that BIDS
filename forms and raw escaped-string source are detected, and a narrow,
test-only synthetic-literal exemption was added for the two context rules.
`tests/ingest` therefore scans **0 findings** instead of 28. The source gate
now scans 309 files (258 from the explicit path list plus 51 from
`tests/ingest`, no overlap) with 0 findings. See
`docs/developer/privacy-scanner-coverage.md` for the rules, the exact
allowlist scope and the collected evidence.

The workflow's `push` trigger now also covers
`feature/connectivity-analysis`, so the eventual sanitized descendant pushed to
that same remote branch gets CI. `main` / `master` push and `pull_request`
behaviour are unchanged.

## 7. Remaining blockers and risks

1. **A cleanup commit does not erase earlier unpublished commits.** The
   quarantined content, the replaced identifiers and the replaced subject
   labels are all still present in the existing local history. Any public push
   requires a sanitized squash branch or a history rewrite, chosen by the user.
2. **`script/privacy_scan.py`'s subject range has been widened.** It now uses
   the audited ranges (loneliness 001–040 and longevity 033–082 plus 101–113,
   i.e. the union 1–82 and 101–113) instead of only `sub-0NN` for NN in
   33–82, and it matches any zero-padding width for a number inside a range.
   Its label boundaries were also corrected: the trailing boundary is
   digit-only so that BIDS filename forms are detected, and the leading
   boundary accepts a label that follows a known Python string escape while
   still rejecting a label glued to an identifier. This closes the detection
   gap described in the previous revision of this document. The residual
   real-range labels outside the source gate are reported, not suppressed —
   see `docs/developer/privacy-scanner-coverage.md` section 5.
3. **Residual subject-label matches outside `tests/ingest` were independently
   triaged.** Most are already on the remote base; the newly introduced matches
   are synthetic fixtures, scanner tests, code examples, or placeholders. The
   two new documentation examples tied to potentially real labels were sanitized
   in this cleanup. No additional per-subject results table was introduced in
   the unpublished range. Pre-existing pseudonymous subject records remain an
   owner decision if the repository itself will become public for the first time.
4. **Real-range subject labels remain in tracked content outside the source
   gate.** The base commit recorded 385 `real_subject_id`, 291
   `absolute_user_path` and 45 `email_address` findings. After the coverage
   pass the full-tree counts (excluding gitignored `tmp/` artifacts) are
   **589 `real_subject_id`**, **291 `absolute_user_path`** and **44
   `email_address`**, for a total of 930 findings against 759 on the base
   commit. The `real_subject_id` increase is intentional and is **reported,
   not suppressed**: the scanner now detects the loneliness and
   longevity-extension ranges, any padding width, the BIDS filename forms it
   previously missed because `_` left no `\b` boundary, and the raw
   escaped-string source it previously missed because a string escape's last
   character is a letter. These remain outside the source gate.
5. **`run.sh` is still tracked at the repository root**, which the root
   whitelist forbids. It predates this pass and was left untouched.
6. **`neuconn_app/config/projects.yaml` is tracked and contains absolute
   developer paths** for both project roots. It is application configuration
   rather than a test default, so it was left untouched, but it is a
   publication decision for the user.
7. **`script/fsl/tfce-cluster.sh` still contains a personal FSL path.** It is
   pre-existing tracked content that this cleanup was told not to modify; the
   prepared portability fix is preserved as a local patch (section 5).
8. The `tests/ingest` synthetic findings are now covered by a narrow,
   test-only, exact-literal exemption and `tests/ingest` is gated by the
   source privacy gate. The exemption is a closed list of exact literals
   applied only to the two context rules and only inside a `tests` directory
   component; it is not a legacy-violation suppression mechanism. See
   `docs/developer/privacy-scanner-coverage.md`.
9. No ethics approval, data-transfer permission, or publishability is claimed or
   implied by this document.

## 8. Recommended minimal commit inventory

Stage exactly these paths, and nothing else:

```
# Intentional deletions (quarantined content)
docs/reports/identity-safety-remediation-2026-12-09.md
docs/reports/protocol_dicom_recovery_2026-12-05.md
docs/reports/protocol_dicom_recovery_2026-12-05.tsv
docs/reports/protocol_recovery_execution_2026-12-05.md
tmpdifumo02.nii.gz

# Canonical-script deduplication (deletions only; no re-add under script/)
scripts/cluster.sh
scripts/tfce-cluster.sh
scripts/tfce-cluster2.sh

# The one functionally distinct variant, relocated to the approved directory
script/tfce-cluster2.sh

# Test-fixture remediation, subject-label remap and opt-in real-data gate
tests/ingest/conftest.py
tests/ingest/test_bids_recovery.py
tests/ingest/test_commit.py
tests/ingest/test_cross_session_identity.py
tests/ingest/test_dashboard_cache.py
tests/ingest/test_dashboard_retry.py
tests/ingest/test_data_checks.py
tests/ingest/test_exclusion_rules.py
tests/ingest/test_golden.py
tests/ingest/test_identity_cases.py
tests/ingest/test_identity_history.py
tests/ingest/test_identity_navigation.py
tests/ingest/test_identity_safety.py
tests/ingest/test_inbox_import.py
tests/ingest/test_ingest_inventory_cache.py
tests/ingest/test_ingest_navigation.py
tests/ingest/test_ingest_sessions.py
tests/ingest/test_ingest_summary.py
tests/ingest/test_ingest_validation.py
tests/ingest/test_mapping.py
tests/ingest/test_metadata_index.py
tests/ingest/test_metadata_index_script.py
tests/ingest/test_participant_editor.py
tests/ingest/test_participants.py
tests/ingest/test_paths_auth.py
tests/ingest/test_project_job_isolation.py
tests/ingest/test_protocol_checks.py
tests/ingest/test_protocol_exceptions.py
tests/ingest/test_reassign.py
tests/ingest/test_review_navigation.py
tests/ingest/test_review_protocol_focus.py
tests/ingest/test_session_attempts.py
tests/ingest/test_session_keys.py
tests/ingest/test_session_status.py
tests/ingest/test_subject_migration.py
tests/ingest/test_subject_swap.py
tests/ingest/test_t1_identity.py
tests/ingest/test_t1_identity_dedup.py
tests/ingest/test_uncommit.py
tests/ingest/test_upload_status.py
tests/ingest/test_uploader.py
tests/ingest/test_verify_identity_defaults.py
tests/ingest/test_within_session_identity.py

# Review-requested documentation clarifications
docs/developer/dicom-ingest-architecture.md
docs/user/workflows/dicom-ingest.md

# This document
docs/developer/publication-readiness-2026-12-11.md
```

The quarantine directory must never be staged; it is gitignored.

## 9. Fresh-clone packaging failures (follow-up pass, 2026-12-11)

This section records a **later** pass. It does not restate, revise or validate the
earlier sections, and it makes **no claim that commit `48b72e5` (the sanitized
worktree commit) was validated**: that commit will be regenerated after this
fix. Nothing was staged, committed, pushed or fetched in this pass, and the
sanitized worktree was not edited.

### 9.1 Finding

A fresh sanitized export — the tracked tree at `d300122` with no untracked
local files — failed the A3 gates and one E2E safety test. The cause was a
single class of defect: **three committed checks required untracked local-only
files to exist.**

| Failing gate | Required file | Nature of the file |
|---|---|---|
| `python script/ui_help_registry.py --check` | `neuconn_app/utils/04_submit_group_stats.py` | untracked legacy duplicate, recorded as an A3 *reviewed exclusion* |
| `tests/test_ui_page_inventory.py::test_legacy_duplicate_differs_from_live_page` | same | same |
| `tests/test_ui_page_inventory.py::test_legacy_duplicate_classification_is_content_based` | same | same |
| `tests/e2e/test_conftest_safety.py::test_quarantined_legacy_modules_exist_on_disk` | `tests/e2e/test_motor_seed_voxel_report.py`, `tests/e2e/test_multimodal_report.py` | untracked quarantined legacy modules |

These three files must stay untracked (prior decision: local legacy/quarantine
material). They were **not** tracked, **not** deleted and **not** modified.

Observed before the fix, in the fresh export: `REGISTRY CHECK FAILED: 1
problem(s) — reviewed exclusion no longer exists:
neuconn_app/utils/04_submit_group_stats.py`; A3 static lane **609 passed, 3
failed**; `tests/e2e/test_conftest_safety.py` **27 passed, 1 failed**.

### 9.2 Resolution

**Registry (A3).** The single reviewed exclusion for the legacy duplicate now
carries an explicit, narrowly scoped `optional_local_file: true` property:

- `script/ui_help_registry.py` declares `OPTIONAL_LOCAL_EXCLUSION_PATHS` (exactly
  one path) and, in `_check_scope`, allows an *absent* file only for an entry
  flagged `optional_local_file`. Both directions are enforced: a flagged path
  that is not declared, and a declared path that is not flagged, each produce a
  problem.
- When the file **is** present the widget count (45) is still verified exactly,
  so nothing is weakened for a developer working tree.
- Every other reviewed exclusion remains strictly fail-closed: a missing
  ordinary exclusion still produces `reviewed exclusion no longer exists`.
- `neuconn_app/config/ui_help/schemas/page_registry.schema.json` accepts the
  property only as `const: true` and, via `if`/`then`, only on that exact
  `source_path`. `neuconn_app/config/ui_help/page_registry.json` was
  regenerated with the existing generator; the only diff is the added key.

**A1 evidence tests.** The two file-requiring tests were reworked so the real
content classification is proven on synthetic `tmp_path` fixtures in *both*
states:

- `test_legacy_duplicate_divergence_is_content_based` (new) and
  `test_legacy_duplicate_classification_is_content_based` (rewritten) build a
  synthetic legacy-shaped module and a synthetic live-shaped module, and assert
  the shared content classifier accepts the divergent pair and **rejects a
  byte-identical copy** (negative control, so it is not a tautology). The
  rewritten classification test also drives the shared reference scanner with a
  clean tree (no offenders) and a tree with a planted path-qualified reference
  (offender reported).
- `test_live_group_stats_page_carries_the_documented_model_layer` (new) keeps
  the **live-page** half of the classification unconditional in every clone.
- `test_legacy_duplicate_differs_from_live_page` remains as the real-file
  comparison and now skips **explicitly, with a named reason**, when the
  local-only file is absent.
- `test_legacy_duplicate_has_no_runtime_or_test_reference` now calls the shared
  scanner and is existence-independent; it runs in both states.

**E2E quarantine.** `test_quarantined_legacy_modules_exist_on_disk` was
replaced (not deleted) by two existence-independent tests:

- `test_quarantine_blocks_every_listed_module_present_or_absent` drives
  `pytest_ignore_collect` for every quarantined name in both a present-file and
  a fresh-absence state, asserts the `A2-QUARANTINE` warning is emitted each
  time, and asserts an unlisted module is never ignored (present or absent).
- `test_ci_lane_ignores_every_quarantined_module` asserts the workflow's
  `--ignore=` list covers every quarantined module name.

The quarantine registry, its named reasons, and the ignore-hook behaviour are
unchanged; only the disk-state claim was removed.

### 9.2b Review follow-up additions

An independent review asked for three additional checks. No production or
registry behaviour was changed by them; each was added as test coverage only,
and none of them exposed a defect.

- **Declared path must keep the flag.**
  `test_declared_local_exclusion_must_carry_the_optional_flag` writes the
  declared path with exactly its declared number of actionable widget calls,
  strips `optional_local_file` from the entry, and asserts
  `declared local-only exclusion is not flagged optional_local_file` is
  reported while `reviewed exclusion no longer exists` is **not** — so the
  allowance cannot be dropped silently even when the file is present. The
  existing `test_absent_ordinary_exclusion_still_fails_closed` is unchanged and
  still proves ordinary exclusions stay fail-closed.
- **Schema rejects the flag in both wrong forms.** The existing schema test is
  now parametrized over two invalid documents: `optional_local_file: true` on an
  exclusion that is not the declared path, and `optional_local_file: false` on
  the declared path itself (the property is `const: true`, so the allowance can
  never be expressed as a no-op).
- **Tracked quarantined modules must exist and be git-tracked.**
  `test_tracked_quarantined_modules_exist_and_are_git_tracked` asserts
  `tests/e2e/test_submit_flow.py` and `tests/e2e/test_group_stats.py` exist and
  are tracked by `git ls-files --error-unmatch`, while the present-or-absent
  behaviour test still covers the two local-only modules in both states.

### 9.3 Verification (both states)

Run with the same interpreter and pins as the CI lane.

| Check | Original working tree (local files present) | Fresh intended clone (no local-only files) |
|---|---|---|
| `script/ui_help_registry.py --check` | `REGISTRY CHECK OK` | `REGISTRY CHECK OK` |
| `script/scan_user_facing_strings.py --gate` | 0 findings | 0 findings |
| A3 static lane (15 files) | **622 passed** | **621 passed, 1 skipped** |
| A3 static lane + `tests/e2e/test_conftest_safety.py` | **652 passed** | **651 passed, 1 skipped** |
| `tests/e2e/test_conftest_safety.py` | **30 passed** | **30 passed** |
| Source privacy gate (workflow path list) | 102 files, 0 findings | 102 files, 0 findings |
| Whole-tree privacy scan of the export | — | 611 files, 758 findings (unchanged) |
| Artifact privacy gate | 78 accumulated artifact files, 0 findings | no result directory to scan |

The single skip in the fresh clone is the explicitly optional actual-file
comparison `test_legacy_duplicate_differs_from_live_page`; all synthetic
content-classification coverage runs in both states. The full browser lane was
**not** run in this pass.

The fresh state was produced twice, deliberately: a **local clone** of the
repository at `d300122` with these edits overlaid (used for the test runs,
because the git-tracked assertion needs a real checkout), and a plain
`git archive` **export** with the same edits overlaid (used for the 611-file /
758-finding privacy scan, so that no `.git` content is scanned). Both contain
the same 611 committed paths and none of the three local-only files.

### 9.4 Files changed by this pass (none staged)

```
script/ui_help_registry.py
neuconn_app/config/ui_help/schemas/page_registry.schema.json
neuconn_app/config/ui_help/page_registry.json
tests/test_ui_help_registries.py
tests/test_ui_page_inventory.py
tests/e2e/test_conftest_safety.py
docs/developer/publication-readiness-2026-12-11.md
```

No production application behaviour was changed: the three app-facing files
touched are a static-analysis script, a JSON schema and a generated registry,
none of which is imported by `neuconn_app/app.py` or any page module.

### 9.5 Remaining risks

1. The optional-file allowance is deliberately narrow but it is an allowance:
   if the legacy duplicate is later **committed**, the flag must be revisited,
   because a committed file must be required to exist. The bidirectional check
   makes the flag impossible to widen or drop silently, but it does not make it
   correct for a committed file.
2. `test_legacy_duplicate_differs_from_live_page` no longer runs in a fresh
   clone. Its content claims are covered synthetically and by the live-page
   test, but a real-file comparison is only exercised where the local file
   exists.
3. `test_tracked_quarantined_modules_exist_and_are_git_tracked` shells out to
   `git ls-files`, so it requires a real checkout (as CI has). A plain file
   export with no `.git` would fail it; that is intentional, because the claim
   being tested is that the two modules are *tracked*.
4. The 758 whole-tree privacy findings and the accumulated E2E artifacts are
   unchanged by this pass and remain the subject of sections 6 and 7.

## 10. Post-publication CI dependency conflict (follow-up pass, 2026-12-11)

### 10.1 Finding

Two post-publication CI runs failed at the **Pin recorded test runtime versions**
step:

- run `48704647875`
- run `48704655430`

Both stopped at `python -m pip check`. The workflow installs
`neuconn_app/requirements.txt` first, then pins the recorded test runtime
(`streamlit==1.51.0`, `pytest==8.4.2`, `pytest-playwright==0.7.2`,
`playwright==1.58.0`).

### 10.2 Root cause

The requirement was `nilearn>=0.13.0`. The first install phase resolves it to the
current latest, **nilearn 0.14.1**, whose metadata requires `packaging>=26`. The
second phase installs `streamlit==1.51.0`, whose metadata requires
`packaging<26,>=20`, so pip downgrades `packaging` to 25.0. That leaves the
already-installed nilearn 0.14.1 with an unsatisfied `packaging>=26` requirement,
and the explicit `pip check` fails.

Verified from PyPI metadata (no environment change):

| Distribution | `packaging` requirement |
|---|---|
| `nilearn 0.14.1` | `packaging>=26.0.0` |
| `nilearn 0.13.0` | `packaging` (unbounded) |
| `streamlit 1.51.0` | `packaging<26,>=20` |

`pip install --dry-run -r neuconn_app/requirements.txt` (test pins not yet
applied) selects `nilearn-0.14.1` and `packaging-26.4`, which is the state that
collides with the later `streamlit==1.51.0` pin.

### 10.3 Minimal fix

Pin the requirement to the previously reviewed and locally validated version:

```
nilearn==0.13.0
```

No other requirement was changed, and nilearn was **not** upgraded to "fix"
visualisation. The pin is compatible with the recorded Streamlit/packaging
runtime.

### 10.4 Dry-run evidence (no packages installed)

`pip install --dry-run` (Python 3.13, same interpreter as CI) over the full
requirements file plus the recorded runtime pins resolves the combination
without conflict:

```
nilearn-0.13.0
packaging-25.0
streamlit-1.51.0
```

`packaging 25.0` satisfies both `streamlit 1.51.0` (`packaging<26,>=20`) and
`nilearn 0.13.0` (unbounded), so the recorded-runtime `pip check` no longer has
an unsatisfied requirement to report.

### 10.5 Status

This pass only records the pin and the dry-run evidence. **CI is not claimed
green**: a new remote run must pass the "Pin recorded test runtime versions"
step (including `pip check`) before the fix is confirmed. No staging, commit,
push or fetch was performed for this fix.

Files changed by this pass (none staged):

```
neuconn_app/requirements.txt
docs/developer/publication-readiness-2026-12-11.md
```

## 11. CI runner incompatibility after the dependency fix (follow-up pass, 2026-12-11)

### 11.1 Finding

Two further post-publication CI runs were inspected:

- run `48710040522`
- run `48710048482`

Both runs now **pass** the step that previously failed, `Pin recorded test
runtime versions` — including its assertion loop and `python -m pip check` — so
the nilearn pin from section 10 is confirmed to resolve the `packaging`
conflict in CI, not only in the local dry run.

Both runs then fail at the next step, `Install Chromium`
(`python -m playwright install --with-deps chromium`).

### 11.2 Exact failure

The runner selected by `runs-on: ubuntu-latest` now reports itself as
`ubuntu-26.04-x64`. The pinned Playwright `1.58.0` (section 10.2 records that
pin; it was **not** changed) does not recognise that host platform, so its
`--with-deps` dependency installation cannot proceed: Playwright reports the
platform as unsupported and cannot install the browser system dependencies.
The failure is a runner-image/Playwright host-support mismatch, not a test
failure and not a dependency-resolution failure.

### 11.3 Minimal fix

Change exactly one workflow token:

```diff
-    runs-on: ubuntu-latest
+    runs-on: ubuntu-24.04
```

Ubuntu 24.04 is a Playwright `1.58.0`-supported host and a fixed, versioned
image label rather than the moving `ubuntu-latest` alias, which also keeps the
CI environment reproducible for publication records.

Deliberately **not** changed:

- the Playwright pin `playwright==1.58.0` and the other recorded runtime pins,
- every other workflow line, step, ordering, path list and `if:` condition,
- `neuconn_app/requirements.txt` and all test/source content.

### 11.4 Status

**CI is not claimed green.** Both runs above failed, and no run has yet passed
`Install Chromium` or any later step on the new runner. A new remote run must
reach and pass the full workflow on `ubuntu-24.04` before the CI lane is
described as passing. No install, upgrade, staging, commit, push or fetch was
performed for this fix.

Files changed by this pass (none staged):

```
.github/workflows/playwright.yml
docs/developer/publication-readiness-2026-12-11.md
```

## 12. Fixture-probe failure after the runner fix (follow-up pass, 2026-12-11)

### 12.1 Finding

Two CI runs on the fixed runner (`ubuntu-24.04`, section 11) were inspected:

- run `48710915691`
- run `48710922115`

Both runs now **pass** `Pin recorded test runtime versions` (the dependency pin
from section 10) and **pass** `Install Chromium` on `ubuntu-24.04`, confirming
the runner-image fix from section 11 works.

Both runs then fail at the following step, `Verify Playwright is headless at
1920x1080`.

### 12.2 Exact fixture-probe error

The step's inline Python called the pytest fixture object itself:

```python
args = browser_type_launch_args({"headless": False, "args": []})
```

pytest-wrapped fixture functions are not callable directly. `_pytest.fixtures`
intercepts `FixtureFunctionDefinition.__call__` and raises:

```
Failed: Fixture "browser_type_launch_args" called directly. Fixtures are not
meant to be called directly, but are created automatically when test functions
request them as parameters.
```

The decorated fixture lives at `tests/e2e/conftest.py:490` and only forces
`headless: True` plus `CHROMIUM_ARGS` over the supplied launch args. The failure
is entirely in the inline workflow probe; it is not a test failure and not a
problem with the fixture itself.

### 12.3 Minimal fix

Call the fixture's underlying (undecorated) body through `__wrapped__` so the
probe still tests the real override without invoking a pytest fixture directly:

```diff
-        args = browser_type_launch_args({"headless": False, "args": []})
+        args = browser_type_launch_args.__wrapped__({"headless": False, "args": []})
```

The viewport assertion and the `headless is True` assertion are unchanged. No
production or test fixture was modified; exactly one workflow line changed.

### 12.4 Local probe evidence (no browser launch, no installs)

Executed with the same interpreter as CI (Python 3.13) — the exact revised
inline block:

```
headless=True viewport=1920x1080 confirmed
args = {'headless': True, 'args': ['--disable-dev-shm-usage', '--disable-gpu']}
```

The old direct call was also reproduced locally, raising the same
`Failed: Fixture "browser_type_launch_args" called directly` message, confirming
the failure mechanism and that the `__wrapped__` change is the only delta.

`yaml.safe_load` parses the workflow successfully (`jobs: [test]`,
`runs-on: ubuntu-24.04`, 16 steps).

### 12.5 Status

**CI is not claimed green.** The local probe passes, but no remote run has yet
passed `Verify Playwright is headless at 1920x1080` or any later step. A new
remote run must reach and pass the full workflow before this lane is described
as passing. No install, upgrade, staging, commit, push or fetch was performed
for this fix.

Files changed by this pass (none staged):

```
.github/workflows/playwright.yml
docs/developer/publication-readiness-2026-12-11.md
```

## 13. A3 inventory micro-version mismatch and runtime pin (follow-up pass, 2026-12-11)

### 13.1 Finding

Two further CI runs on the fixed runner were inspected:

- run `48712277376`
- run `48712282740`

Both runs **pass** every earlier stage that had previously failed or gated the
lane:

- `Pin recorded test runtime versions` — assertion loop and `python -m pip check`
  (sections 10 and 11),
- `Install Chromium` on `ubuntu-24.04` (section 11),
- `Verify Playwright is headless at 1920x1080` (section 12),
- `Source privacy gate`, `A3 registry check` and
  `A3 user-facing string privacy gate`.

Both runs then fail on a single assertion in the `A3 static tests` step:

```
tests/test_ui_page_inventory.py::test_committed_baseline_matches_regeneration
```

### 13.2 Exact one-field mismatch

The committed baseline records the full interpreter micro version, because
`script/generate_ui_page_inventory.py` writes
`f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"`
into `environment.python_version`:

| Source | `environment.python_version` |
|---|---|
| Committed `docs/developer/ui-page-inventory.json` | `3.13.9` |
| Regenerated inside the CI job | `3.13.18` |
| `environment.streamlit_version` (both) | `1.51.0` (unchanged) |

The workflow pinned `python-version: "3.13"` — a **minor** series, not a fixed
release — so `actions/setup-python@v5` resolved it to the newest 3.13 patch
available at run time (3.13.18), which differs from the 3.13.9 runtime the
baseline was generated with. The difference is exactly one field; the payload,
its `payload_sha256`, every recorded input hash and the Streamlit version are
identical.

### 13.3 Minimal fix (one workflow field)

```diff
     - name: Set up Python
       uses: actions/setup-python@v5
       with:
-        python-version: "3.13"
+        python-version: "3.13.9"
```

Deliberately **not** changed:

- the committed inventory (not regenerated) and its generator, the tests, or any
  app/source file,
- the Streamlit/pytest/pytest-playwright/Playwright pins and all requirements,
- every other workflow line, step, ordering, path list and `if:` condition.

### 13.4 Local validation (no installs, no Python added)

Run with the locally validated CI-equivalent interpreter
`/home/clivewong/anaconda3/bin/python3.13`:

| Check | Result |
|---|---|
| Interpreter | `Python 3.13.9` |
| Committed `environment.python_version` | `3.13.9` |
| Committed `environment.streamlit_version` | `1.51.0` |
| `python script/generate_ui_page_inventory.py --check` | `OK: canonical payload up to date` |
| `pytest tests/test_ui_page_inventory.py::test_committed_baseline_matches_regeneration` | **1 passed** |
| `yaml.safe_load` of the workflow | `jobs: [test]`, `runs-on: ubuntu-24.04`, 16 steps, `setup-python: {'python-version': '3.13.9'}` |

The failure mechanism was also reproduced without touching any file, by
rendering the committed payload with both micro versions and diffing:

```
python_version=3.13.9  -> NONE (byte-identical to committed baseline)
python_version=3.13.18 -> -    "python_version": "3.13.9",
                          +    "python_version": "3.13.18",
```

That confirms the reported mismatch is the micro-version field alone, and that
pinning the setup to `3.13.9` reproduces the committed runtime.

### 13.5 Status

**CI is not claimed green.** Runs `48712277376` and `48712282740` failed A3, and
no remote run has yet exercised the pinned `3.13.9` setup. A new remote run must
pass the `A3 static tests` step (and everything after it) before this lane is
described as passing. No install, upgrade, staging, commit, push or fetch was
performed for this fix.

Files changed by this pass (none staged, refs unchanged):

```
.github/workflows/playwright.yml
docs/developer/publication-readiness-2026-12-11.md
```
