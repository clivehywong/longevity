# Python E2E lane, quarantine and privacy gates (Track A, stage A2)

**Status:** A2. The committed exception registry / ratchet belongs to **A3** and
is **not** created here.

| Artifact | Path |
|---|---|
| CI workflow | `.github/workflows/playwright.yml` |
| Shared safe lane | `tests/e2e/conftest.py` |
| Privacy scanner + artifact gate | `script/privacy_scan.py` |
| User-facing string scanner | `script/scan_user_facing_strings.py` |
| A3 handoff (machine-readable) | `docs/developer/a2-user-facing-string-findings.json` |
| Scanner tests | `tests/test_privacy_scan.py`, `tests/test_scan_user_facing_strings.py` |
| Lane safety tests | `tests/e2e/test_conftest_safety.py` |
| A4 mechanics + Papaya evidence | `docs/developer/ui-mechanics.md` |
| A1 inventory (unchanged) | `docs/developer/ui-page-inventory.md` |

## Commands

```bash
# Source privacy gate (active E2E lane must be clean)
python script/privacy_scan.py --scan-ports --gate --paths \
  tests/e2e/conftest.py tests/e2e/__init__.py \
  tests/e2e/test_ingest_e2e.py tests/e2e/test_papaya_browser.py \
  tests/e2e/papaya_test_page.py tests/e2e/test_conftest_safety.py \
  tests/e2e/test_retired_native_routes.py \
  tests/e2e/a4_mechanics_matrix.py tests/e2e/a4_mechanics_fixture.py \
  tests/e2e/a4_papaya_fixture.py tests/e2e/test_a4_mechanics.py \
  tests/e2e/test_a4_papaya_live_controls.py tests/e2e/fixtures \
  tests/ui_inventory tests/test_a4_static.py \
  script/privacy_scan.py script/scan_user_facing_strings.py \
  script/ui_help_registry.py script/generate_ui_page_inventory.py \
  neuconn_app/utils/ui_help.py neuconn_app/utils/papaya_wrapper.py \
  neuconn_app/utils/connectivity_viewer.py neuconn_app/utils/group_stats_ui.py \
  neuconn_app/utils/matrix_renderer.py neuconn_app/utils/xcpd_qc.py \
  neuconn_app/config/ui_help \
  docs/developer/ui-page-inventory.json docs/developer/ui-page-inventory.md \
  docs/developer/ui-native-route-evidence.json \
  docs/developer/ui-e2e-privacy.md docs/developer/ui-mechanics.md

# A3 registry check and user-facing string gate
python script/ui_help_registry.py --check
python script/scan_user_facing_strings.py --gate

# Active synthetic lane (CI command; quarantined modules explicitly ignored)
python -m pytest tests/e2e tests/ui_inventory \
  --ignore=tests/e2e/test_submit_flow.py \
  --ignore=tests/e2e/test_group_stats.py \
  --ignore=tests/e2e/test_motor_seed_voxel_report.py \
  --ignore=tests/e2e/test_multimodal_report.py \
  -q

# Artifact privacy gate (run before upload)
python script/privacy_scan.py --gate --paths docs/test-results/python-e2e-2026-12-08

# A3 handoff / report for user-facing strings across A1 canonical pages
python script/scan_user_facing_strings.py

# Focused non-browser checks
python -m pytest tests/test_privacy_scan.py \
  tests/test_scan_user_facing_strings.py \
  tests/test_ui_help_registries.py \
  tests/e2e/test_conftest_safety.py -q
```

## Active vs quarantined scope

Collected in `tests/e2e` and `tests/ui_inventory` = **92 tests**:
**90 passed + 2 skipped** (the two named quarantine skips), 0 failures.

| Module | Tests | State |
|---|---|---|
| `test_ingest_e2e.py` | 33 | **active** (2 of them quarantined, see below) |
| `test_papaya_browser.py` | 13 | **active** (isolated synthetic server only) |
| `test_conftest_safety.py` | 28 | **active** (no browser, no servers) |
| `test_a4_mechanics.py` | 7 | **active** (A4 Streamlit mechanics spike) |
| `test_a4_papaya_live_controls.py` | 5 | **active** (A4 Papaya live-controls spike) |
| `tests/ui_inventory` | 6 | **active** (A1 zero-native probe) |
| `test_retired_native_routes.py` | 4 | **active** (real-app retired-route proof) |

### Quarantined modules — never collected

Reasons are in `QUARANTINED_MODULES` in `tests/e2e/conftest.py`. Enforced twice:
`pytest_ignore_collect` in the conftest, and explicit `--ignore` flags in CI
(so untracked legacy files present locally still cannot be picked up).

| Module | Reason |
|---|---|
| `test_submit_flow.py` | Attaches to the real app on a fixed `APP_URL` with real project config/data. Not rewritten or moved. |
| `test_group_stats.py` | Attaches to the real app on a fixed `APP_URL` with real group-stats fixture data. Not rewritten or moved. |
| `test_motor_seed_voxel_report.py` | Validates a real generated report and reads real `derivatives/analysis` stats. Untracked legacy module. |
| `test_multimodal_report.py` | Validates a real generated multimodal report. Untracked legacy module. |

**Coverage is not claimed to be preserved** for any of these. They were not
rewritten, moved or deleted.

### Quarantined tests — collected but skipped

Reasons are in `QUARANTINED_TESTS`; node ids are normalised first because
pytest-playwright appends a browser parameter (`...[chromium]`).

| Test | Reason / reduced coverage |
|---|---|
| `test_ingest_e2e.py::test_ingest_e2e` | Needs a real DICOM→NIfTI converter (`dcm2niix`) and the ingest worker subprocess. **Reduced coverage:** the full upload → convert → commit path is not exercised. |
| `test_ingest_e2e.py::test_verify_identity_interactive_brain_overlay` | Needs external registration/brain-extraction tools (FSL flirt/BET or DeepBet) and the Papaya overlay. Papaya production work is A4. **Reduced coverage:** the interactive brain overlay is not exercised. |

### Papaya

The three tests that previously attached to the main app on port 8500 were
**removed**. The remaining 13 tests run only against the dedicated
`papaya_test_page.py` on an isolated synthetic server with a dynamic port.
Production Papaya behaviour is unchanged (A4).

## Lane safety guarantees

* **Dynamic ports only** — `allocate_port()` binds port 0 and rejects 8500/8501.
* **Isolated environment** — `isolated_env()` builds a from-scratch env with
  controlled `HOME`, `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`, `XDG_DATA_HOME`, and
  synthetic config/data/auth roots inside `tmp_path`. No real credentials.
* **No real password fallback** — the `.neuconn/auth/*password*` fallback and
  `NEUCONN_E2E_PASSWORD` are gone.
* **No fixed `APP_URL`** — the legacy names (`APP_URL`, `SCREENSHOTS_DIR`,
  `navigate_sidebar`, `login_if_needed`) remain importable only as sentinels
  that raise a named error if used.
* **Process-group termination** — servers start with `start_new_session=True`
  and are killed by process group, so no orphan Streamlit survives.
* **Captured logs** — server output is captured; a sanitized copy (absolute
  home paths redacted) is written to
  `docs/test-results/python-e2e-2026-12-08/logs/`.
* **Headless 1920×1080** — enforced by `browser_type_launch_args` and
  `browser_context_args`.

## Screenshot policy

* Failure screenshots go **only** to
  `docs/test-results/python-e2e-2026-12-08/images/`.
* File names are sanitized node ids (`sanitize_node_id`, bounded to 180 chars).
* A screenshot **must exist and be non-empty**; `capture_failure_screenshot`
  raises otherwise.
* Any screenshot-capture error **fails the test loudly** — the
  `pytest_runtest_makereport` hook sets `report.outcome = "failed"` and prefixes
  `SCREENSHOT CAPTURE FAILED: ...`. There is no workaround path.
* Screenshots are **not assumed safe**: the artifact gate inspects PNG
  `tEXt`/`iTXt`/`zTXt` chunks and flags any embedded text.

## Privacy scanning

`script/privacy_scan.py` rules: absolute user paths, real subject IDs
(the audited study ranges — loneliness 001–040 and longevity 033–082 plus
101–113, i.e. the union 1–82 and 101–113, matched at any zero-padding
width), hospital-style identifiers, email
addresses, labelled
phone numbers, real credential paths, real data references, patient names in
patient context, birth dates in birth context, and forbidden ports.

* Text is decoded with `errors="replace"`; binary text is reported, not skipped.
* Imaging/DICOM/data files and images are **never assumed safe**. They are
  verified by inspecting their own headers (`verify_binary`): a NIfTI fixture
  must have an empty `descrip` and a small shape; a PNG must have no embedded
  text chunks; a DICOM must carry no identifying patient tags. Anything
  unverified is flagged.
* `__pycache__` / `.pytest_cache` / `.git` / `node_modules` are skipped as tool
  caches, not sources or artifacts.
* The port rule is **AST-based and Python-only**, so docstrings, comments and
  vendored assets (e.g. `fixtures/papaya.js`) are not misflagged, while
  executable port constants and `localhost:<port>` URLs are.
* The subject-label boundaries are deliberate: the trailing boundary is
  digit-only so that BIDS filename forms are detected, and the leading
  boundary accepts a label that follows a known Python string escape while
  still rejecting a label glued to an identifier.
* `tests/test_privacy_scan.py` and `tests/test_scan_user_facing_strings.py`
  embed detector-evading fixtures assembled from parts, so they do not trip the
  gate they test; both are still included in the A2 source gate path list.
* The two context rules have a **narrow, test-only** exemption: exact
  synthetic patient-name and birth-date literals, applied only when the
  scanned path has a `tests` directory component (any whole `tests`
  directory component, including the application's own `neuconn_app/tests/`
  tree). It never covers
  `real_subject_id`, identifiers, paths, e-mails, credentials, ports or
  binaries. See `docs/developer/privacy-scanner-coverage.md`.

### Gates

1. **Source gate** (before tests) — active E2E sources, A1 probe, both scripts
   and `tests/ingest`. Must be zero findings. Currently **0 findings / 150
   files**.
2. **Artifact gate** (after tests) — scans
   `docs/test-results/python-e2e-2026-12-08` and must pass; upload is
   conditioned on `steps.artifact_scan.outcome == 'success'`.
3. **Upload** — only `.../python-e2e-2026-12-08/images` and `.../logs`.
   Older `docs/test-results` artifacts are untouched and out of scans/uploads.

## Remaining A3 user-facing-string findings

`script/scan_user_facing_strings.py` AST-parses the **A1 canonical inventory**
plus A3's reviewed shared helpers. The retired native modules were **DELETED** in the retired-script cleanup;
`neuconn_app/legacy_pages` no longer exists and nothing about them is in scope.
and scans string literals passed to `st.<display>` / `st.sidebar.<display>`
calls. Modules are never imported.

**A3 update:** the scanner now covers **42** sources (34 custom + **8 native** +
2 shared renderers), **fails closed** on syntax/read/decode/missing-source
errors, and provides a `--gate` mode that fails any finding not registered as
an exact `privacy` exception in
`neuconn_app/config/ui_help/exception_registry.json` (and fails stale or extra
exceptions). See `docs/developer/ui-help-registries.md`.

Report generation without `--gate` is unchanged and still available.

Current registered findings: **4** (unchanged from A2; native pages added none).

| Source | Line | Rule | `detail_sha256` (raw value deliberately not recorded) |
|---|---|---|---||
| `neuconn_app/pages_fmri/preprocessing/01_hpc_submit.py` | 1718 | `absolute_user_path` | `3dcba2876c72425a9ff0c7eb5b42cec6` |
| `neuconn_app/pages_ingest/02_review_commit.py` | 385 | `real_subject_id` | `0ed87784309ec3c3d303cabea39533e1` |
| `neuconn_app/pages_ingest/04_participants.py` | 316 | `real_subject_id` | `7ce2578012cb499546f4530533636607` |
| `neuconn_app/pages_ingest/04_participants.py` | 326 | `real_subject_id` | `7ce2578012cb499546f4530533636607` |

These are **production page sources**, not test sources; A2 does not modify
them. A3 owns the committed exception registry and ratchet.

### The exception anchor hash is not disclosure protection

A3's `privacy` exception anchors store `detail_sha256` — the first 32 hex
characters of the SHA-256 of the raw detail — instead of the raw detail, so the
registry itself stays privacy-clean.

**Read this correctly: the truncated hash is an exact matching anchor, not a
disclosure control.** The detail is short and low-entropy (a BIDS subject id
drawn from the study's small numeric range has only a few dozen candidates; a
path fragment a handful), so anyone holding
`neuconn_app/config/ui_help/exception_registry.json` can brute-force the
original detail by hashing candidates and comparing. The hash keeps the anchor
exact and stable without the registry printing the value; it does not make the
value secret.

The disclosure surface for these four findings is the **Detail column of the
table above**, not the registry. The privacy gates are unchanged and are not
weakened by this: `privacy_scan.py --gate` and
`scan_user_facing_strings.py --gate` still fail any finding that is not exactly
registered, and still fail stale or extra exceptions.

Quarantined legacy E2E modules also still contain violations (for example
`test_submit_flow.py` contains a real email address and real absolute paths).
They are out of the active lane and are not scanned by the source gate.
