# Track C closeout — final reconciliation

**Date:** 2026-12-10
**Scope:** Final audit only; no new UI help content or rollout family.

## Final status

**PASS with documented pre-existing failures.** This is not a claim of zero
total failures. No regression attributable to the Track A/B/C UI guidance and
privacy work was found.

Baseline commit: `3663aae` (`Add canonical UI guidance and privacy lanes`).
Closeout edits are uncommitted and unstaged.

## Coverage reconciliation

- **162 high-risk actions** are registered. All have canonical tooltips and
  visible consequence/recovery guidance or an explicitly documented
  click-only/failure-handler guidance path.
- **16 actionable-control exceptions** remain: 13 app-level navigation
  selectors in `neuconn_app/app.py` and 3 login fields in
  `neuconn_app/utils/auth.py`. Their rationale is "App-level navigation
  selector or login field without attached help; retained as an exact reviewed
  exception."
- **1 canonical-text exception** remains for the login project selector in
  `neuconn_app/utils/auth.py:396`. Its literal help was reviewed and is
  intentionally retained as an exact exception.
- **0 privacy exceptions** and **0 in-scope exceptions** remain in the rollout
  families: Data Ingest, Connectivity submission, General QC, fMRI/HPC,
  Settings, Connectivity visualization and Papaya.
- Ratchet history revision **17** records the sign-in/sign-out closeout fix.
  The registry check passes.

The seven controls in `matrix_renderer.py` and `group_stats_ui.py` have no
repo-wide caller and are documented as static-only coverage; no browser
coverage is claimed for them.

## Validation evidence

| Check | Actual result |
|---|---|
| Full static suite (CI 11-file list) | **432 passed** |
| Exact active Python E2E lane | **115 passed, 2 named quarantine skips, 0 failed** |
| A1 pre/post-lane reconciliation | `OK: canonical payload up to date` |
| Registry check | `REGISTRY CHECK OK` |
| User-facing string gate | `GATE OK: 0 finding(s), 0 exact privacy exception(s)` |
| Source privacy gate | **87 files, 0 findings** |
| Artifact privacy gate | **73 files, 0 findings** |
| Missing explicit scan path | exits `2`, `SCAN FAILED (fail-closed)` |
| `test_mark_not_expected_and_restore` | passed with explicit `<details open>` guard |

The active lane contains role-based sign-in locators, the standalone uploader
uses the correct isolated `PYTHONPATH`, and the Restore expected locator clicks
the expander summary only when its `<details>` element is closed before waiting
for the button to become visible.

## Fresh non-E2E baseline

The isolated per-file/per-test runner fully accounts for **1,248** tests:

- **1,235 passed**
- **7 failed**
- **3 skipped**
- **0 resource-killed**
- **3 timeouts**
- **1,248 accounted outcomes**

All **198 new Track B/C tests passed**. A further **29 previously unresolved
heavy tests passed**. No timeout is counted as a pass.

### Five established baseline assertion failures

- Three `test_connectivity_workflow.py` command-builder expectations for
  `python` versus `python3`.
- `test_seed_connectivity.py::TestZMapComputation::test_fisher_z_transform_range`.
- `tests/test_validation.py::TestStatisticalTableValidity::test_cluster_table_coordinate_format`.

### Two latent pre-existing numerical failures

These were previously resource-killed rather than passing, and now complete:

- `tests/test_seed_connectivity.py::TestSeedExtraction::test_seed_timeseries_standardized`
  — float32 mean differs from zero beyond the absolute `1e-10` tolerance.
- `tests/test_seed_connectivity.py::TestZMapComputation::test_zmap_normalization`
  — Z-map standard deviation is not unit variance.

The rollout did not modify `test_seed_connectivity.py` or its analysis
implementation. These are pre-existing numerical issues, not rollout
regressions, and require separate analysis-owner review.

### Three environment timeouts

- `tests/test_seed_connectivity.py::TestSeedConnectivityMaps::test_seed_map_shape`
- `tests/test_seed_connectivity.py::TestSeedConnectivityMaps::test_seed_map_values_valid`
- `tests/test_seed_connectivity.py::TestSeedConnectivityMaps::test_seed_map_file_validity`

Each reached the external 300-second timeout and is recorded as an environment
outcome, not a test failure or pass.

## Remaining documented limitations

- `nilearn` is not installed, so `Run Cluster Analysis` is unavailable. It was
  not installed for this closeout.
- The two external-tool E2E tests remain quarantined: DICOM conversion with the
  worker, and interactive brain-overlay registration/brain extraction. Their
  coverage is not claimed.
- Seven zero-caller helper controls are static-only, as noted above.
- The intermittent Restore expected test required a locator guard; the current
  `<details open>` implementation passed in the full lane.

## Signoff and review evidence

- RA signoff: **APPROVED — Clive**, recorded in all six rollout packets.
- Admin signoff: **APPROVED — Clive**, recorded in all six rollout packets.
- `builder-reviewer` independent technical review: **APPROVED** for the
  committed rollout and the final closeout changes.
- `builder-validator`: **PASS** for the final static suite, active lane,
  registry/privacy gates and dirty-tree integrity.

## Dirty-tree evidence

HEAD at the final closeout remains `3663aae` with **0 staged files**. The
baseline identity commit and the 104-file rollout commit are preserved
separately. Unrelated files and the legacy untracked duplicate
`neuconn_app/utils/04_submit_group_stats.py` remain outside the rollout commit.
