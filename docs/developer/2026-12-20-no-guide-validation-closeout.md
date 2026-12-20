# No-guide validation closeout — 2026-12-20

Documentation-only closeout of the validated no-guide state. Key commands,
counts and hashes are recorded inline so the record remains useful after the
gitignored `tmp/` evidence is cleaned up. No commit, push, credential use,
atlas-pack edit, real-data/HPC run or live integration was performed in the
validated-tree lane itself; the only pushed commit is the workflow-only REL-01
trigger commit described below, made under explicit approval.

## Commit identity and patch

- **Base validated commit (validated-tree HEAD):**
  `3e78fe4ee3bbc33c74be7104434629f7de43ea90`
  (`Add analyst roles, atlas prep and group model`).
- **Workflow-only trigger commit (REL-01):**
  `43175966085acc3b992794a93d6d6ad26ecc7a8e` (`Trigger CI for remediation
  branch`), a direct child of `3e78fe4` whose only change is one line in
  `.github/workflows/playwright.yml` (adds
  `remediation/neuconn-handoff-20261218` to `push.branches`). No other content
  differs between the two commits.
- **Patch SHA256:** `0c03a1e603a028e42d28daf565a69c61a82be60ffdb7baee1bbcde7f0013ade9`.
  `git apply --reverse --check --binary` against base validated `3e78fe4`
  exits 0, i.e. the validated tree matches the final patch.
- **Changed paths:** 224 (154 added, 70 modified).
- **Allowlist:** 226 selected paths. Two allowlisted files have no delta because
  their only Set A change was guide-family content and they are byte-identical to
  HEAD: `docs/developer/ui-page-inventory.md` and
  `tests/test_ui_page_inventory.py`.
- **Guide family (Set B):** 128 files deferred; 0 Set B paths in the delta, 0
  paths outside the allowlist, 0 forbidden paths.
- **Final `VALIDATION-META.txt` SHA256:**
  `087108a18d6cb69880b25765a7bcf8fbba647afc347f3ce74c86073b5a48720c`.

## Full selected-tree unit validation

Run once against the validation tree (HEAD plus the exact patch above) with:

```bash
python -m pytest tests \
  --ignore=tests/e2e \
  --ignore=tests/archive \
  --ignore=tests/test_xcpd_outputs.py \
  --ignore=tests/test_compute_network_connectivity_xcpd.py \
  -q -p no:cacheprovider
```

Result: **2699 collected, 2662 passed, 20 failed, 17 skipped**, 256 warnings,
570.69s, exit 1.

The current 20 failures match the adjudicated `accepted20` baseline exactly:
**0 new and 0 disappeared** within selected-tree scope. `accepted20` consists of:

- **3 deterministic assertions** in `tests/test_connectivity_workflow.py`
  (`python`/`python3` command assertions);
- **1 deterministic assertion** in `tests/test_validation.py`
  (`TestStatisticalTableValidity::test_cluster_table_coordinate_format`,
  coordinate dtype `int64`);
- **16 absent-real-data failures** in `tests/test_seed_catalog.py`
  (seed/atlas assets are not present in the worktree).

The earlier closeout baseline of 37 failures is 37 minus **17 out-of-scope
untracked `tests/test_motor_*` IDs** that are absent from the commit, giving the
20 above. This is a scope reduction, not a hidden regression. The hermetic guard
`test_live_checkout_is_not_referenced_as_a_write_target` passes in this tree.
The QSIRecon packaging suite passes 83/83, the atlas tree 291/291, the group
matrix submission test 29/29, and the A1 native-route probe 9/9.

## Pack-less CI selection

The pack-less CI selection passes **166 tests and explicitly skips 60**
pack-dependent tests in a checkout without the prepared atlas pack directories
(the six tracked `atlases/tian` files remain). This selection is deliberately
narrower than the full selected-tree validation above. Remote CI has since run
on the workflow-only trigger commit; see "Remote CI (REL-01)" below.

## Remote CI (REL-01)

- **Push branch:** `remediation/neuconn-handoff-20261218`; no force push and no
  shared-branch change.
- **Trigger SHA:** `43175966085acc3b992794a93d6d6ad26ecc7a8e` (workflow-only
  change on top of base validated `3e78fe4`).
- **Actions run:** ID `50619488488`, URL
  `https://github.com/clivehywong/longevity/actions/runs/50619488488`, event
  `push`, `headSha` exactly
  `43175966085acc3b992794a93d6d6ad26ecc7a8e`, status `completed`, conclusion
  `success` (recorded in source
  `tmp/test-results/rel01-trigger-preparation-20261220/gh-run-final.json`).
- **Jobs/steps:** every existing CI job/step green. The recorded `test` job
  completed with all steps `success`: source privacy gate (active E2E lane
  clean), A3 registry, A3 user-facing string privacy gate, A3 static tests
  (schemas, coverage, ratchets), synthetic QSIRecon packaging / always-on atlas
  YAML / XCP-D atlas tests (no packs, no HPC), A4 synthetic ingest, custom voxel
  group model unit (no R, no FSL, no job), full synthetic Python Playwright lane
  (headless 1920×1080), native-route evidence reconciliation, artifact privacy
  gate, and sanitized E2E artifact upload.
- **Scope distinction:** this CI is narrower than the selected-tree full-unit
  validation above. CI does **not** run the full unit suite and does **not**
  exercise real data; no claim is made that it covers either. The 20 adjudicated
  failures and the full-unit result remain the selected-tree evidence only.

## Targeted E2E at exact HEAD

Run headless in the detached worktree at `3e78fe4` under heavy-helper ticket
`9c66bc5f-c508-46dd-9cc1-da5856ebd731`:

```bash
python -m pytest \
  tests/e2e/test_conftest_safety.py::test_tracked_quarantined_modules_exist_and_are_git_tracked \
  tests/e2e/test_graph_integration.py \
  tests/e2e/test_b1_connectivity_visualization_help.py \
  tests/e2e/test_b1_connectivity_qc_help.py \
  -q -p no:cacheprovider
```

Result: **8 passed** (7 targeted E2E + 1 conftest safety), 114.89s, exit 0.
Headless Chromium at **1920×1080**, synthetic isolated servers on dynamic
ports. **No screenshot failure occurred** (failure-only capture was never
triggered).

## Gates and diff-check

- `script/ui_help_registry.py --check`: `REGISTRY CHECK OK`.
- `script/generate_ui_page_inventory.py --check`: canonical payload up to date.
- `script/scan_user_facing_strings.py --gate`: `GATE OK`, 0 findings, 0 exact
  privacy exceptions, 41/41 canonical sources.
- **167 high-risk actions unchanged**; all exception family counts unchanged.
  Ratchet is **revision 23** in the no-guide tree (re-derived the eleven
  `app.py` navigation-control line anchors after deferred guide routes were
  removed; no count increase).
- `git diff --check` over the patch produces **1250 findings confined to 21
  preserved provenance / generated-label files** under
  `docs/developer/atlas-preparation/{cortical,subcortical}/sources/` and
  `subcortical/label-inventories/` (1241 trailing whitespace, 7 blank-line at
  EOF, 2 upstream leftover conflict markers). Excluded-prefix check: 0 findings.
  **All other paths are clean.** The vendored bytes were not normalized.
- `neuconn_app/config/longevity_config.yaml` SHA256 pre and post, source and
  validated trees:
  `a038bfdb64a9f80268a2813e80be4d735ba12fd0e2fe701dff8652d7ade980cf`.

## Known limits and residuals

- Prepared atlas packs remain **local-only**. King 2019 licensing is unresolved
  (CC BY vs 4S/AtlasPack CC BY-ND conflict), and the 1.0.0 sidecars contain
  absolute `SpatialReference`/`Sources` paths; both block any sharing or commit.
- QSIRecon layout/TSV loading/node naming and anatomical correctness remain
  **unverified**; grid/header/label checks are not anatomical validation.
- Custom voxelwise outputs remain **NOT CALIBRATED / exploratory**; the
  pre-registered MixedLM run **failed C4** (max `|Z|` 3.769 vs FWER threshold
  3.903; 1 of 6 runs recovered a cluster). No real-cohort custom inference is
  permitted.
- The canonical viewer-root fix (`connectivity_viewer.resolve_project_root`) is
  supported by handoff §0.4, final audit §0.14 and the current code, but **no
  live integration is claimed**; the live app was not restarted or modified.

## Snapshot archive

Guide-inclusive state snapshot preserving the deferred Set B files:

- Archive: `/tmp/opencode/neuconn-snapshots/2026-12-20-guide-inclusive/content.tar.gz`
- SHA256: `fbd860daa4435cee8839113cab211621861ed64f45a2b541d9331fe405325dc1`
- 145 files in the union of all 128 Set B files and 24 tracked modified A/B files
  (seven paths overlap), round-trip verified against the manifest.

## REL-00 status

REL-00 (King-derived inventory) is complete: no King 2019 data or derivative is
present in HEAD, and the prepared atlas packs remain **local-only** (uncommitted,
unshared).

## Next action

**Next action: FIX-EC, local synthetic work.** This document itself still needs
explicit commit and push approval. Nothing in this lane authorises a commit,
push, atlas sharing, live integration, or QSIRecon/XCP-D/HPC execution without
that approval.
