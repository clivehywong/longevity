# fMRI / HPC preprocessing help rollout — content review packet

**Date:** 2026-12-08
**Scope:** Track B fMRI/HPC preprocessing only. Exactly the five registered
preprocessing sources. No Antigravity, QSIRecon, Settings, visualization/dMRI,
other page families, staging, commit, reset or clean operations.

> RA signoff: **APPROVED** — Clive, 2026-12-08.
> Admin signoff: **APPROVED** — Clive, 2026-12-08.
> `builder-reviewer` independent technical review: **APPROVED** — no remaining findings.
>
> RA and admin approvals were supplied by Clive in the project conversation on
> 2026-12-08 and are recorded here with the independent technical review.

## Scope and baseline

| Source | Controls | High-risk | Ordinary | Remaining exceptions |
|---|---|---|---|---|
| `00_fmri_dashboard.py` | 2 | 0 | 2 | 1 |
| `01_hpc_submit.py` | 47 | 17 | 30 | 11 |
| `02_qc_reports.py` | 3 | 0 | 3 | 3 |
| `06_xcpd_pipeline.py` | 37 | 12 | 25 | 8 |
| `07_xcpd_qc_reports.py` | 3 | 0 | 3 | 3 |
| **Total** | **92** | **29** | **63** | **26** |

Baseline before this stage: **29** in-scope high-risk actions, **92**
`actionable_control_help` exceptions, **50** `canonical_text` exceptions and
**1** `privacy` exception, all in scope. Every number above comes from committed
discovery, not from an estimate.

## What changed

### 1. All 29 in-scope high-risk controls

Each received the exact canonical key registered for it in
`high_risk_actions.json`, attached as
`help=ui_help.resolve_tooltip("<registered key>")` on the exact control matched
by `source` + `widget` + `label`/`key`, plus an unconditional
`st.caption(ui_help.inline_guidance("<registered key>"))` immediately preceding
the control's statement. Control keys, callbacks, `disabled` predicates and
HPC/local behaviour are unchanged.

15 distinct high-risk keys are used:

| Key | Controls |
|---|---|
| `destructive.remove_remote_files` | 6 |
| `side_effect.submit_hpc_job` | 3 |
| `side_effect.upload_to_hpc` | 3 |
| `side_effect.scan_hpc` | 2 |
| `destructive.cancel_job` | 2 |
| `destructive.clear_job_state` | 2 |
| `side_effect.download_from_hpc` | 2 |
| `destructive.remove_pipeline_outputs` | 2 |
| `gating.confirm_destructive_action` | 1 |
| `destructive.kill_hpc_job` | 1 |
| `side_effect.restart_hpc_job` | 1 |
| `gating.force_enable_persisted` | 1 |
| `gating.approve_threshold` | 1 |
| `side_effect.start_pipeline_run` | 1 |
| `destructive.stop_pipeline_run` | 1 |

No revoke or recovery control was invented. The existing semantics are
described as they are: fMRIPrep upload / submit / cancel / restart / download /
cleanup / reset, and XCP-D start / stop / download / cleanup / gate /
force-enable.

**One documented exception to the adjacent-caption rule.** The
`📤 Upload fMRIPrep to HPC` control in `06_xcpd_pipeline.py` is only reachable
inside the **Start** button's failure handler (`if st.button(... start ...)` →
`except` → `if "no remote fMRIPrep directory" in err_msg and run_on_hpc:`). An
immediately preceding caption there would be hidden inside a click-only block,
which the requirement forbids. It therefore receives the exact registered
`help=ui_help.resolve_tooltip("side_effect.upload_to_hpc")` and no adjacent
caption; the key's unconditional visible guidance is provided by the sibling
`Upload fMRIPrep derivatives` control, which is rendered unconditionally in the
`📤 Upload fMRIPrep to HPC` expander. A static test pins both facts.

### 2. All 50 noncanonical inline help strings replaced

Every in-scope control that carried a literal `help=` string now carries a
canonical call. `tests/test_b1_fmri_hpc_help.py` asserts that discovery finds
**zero** controls with a literal `help_text` in scope.

Ordinary keys assigned to the 37 ordinary controls that previously had literal
help:

| Key | Controls |
|---|---|
| `control.select_action_scope` | 10 |
| `control.set_job_option` | 9 |
| `control.enter_number` | 8 |
| `control.rescan` | 2 |
| `control.filter_list` | 2 |
| `side_effect.query_remote_partitions` | 2 |
| `control.reconcile_status` | 2 |
| `control.reset_selection` | 1 |
| `control.select_execution_target` | 1 |

### 3. Six new canonical entries

Added because no existing key described the control accurately:

| Key | Why |
|---|---|
| `control.select_action_scope` | Subject/session/atlas selectors that scope an action; `control.select_subject_session` claims "the view reloads", which is wrong for a submission scope. |
| `control.set_job_option` | One HPC/pipeline job option (partition, output spaces, flags, anatomical method, skip-validation); nothing is submitted or written. |
| `control.select_execution_target` | The `Run on HPC` toggle chooses local vs remote; the existing `side_effect.submit_hpc_job` would claim a submission. |
| `control.reset_selection` | `↩ Reset` restores the default selection; it is not a display toggle or a refresh. |
| `control.reconcile_status` | `🔍 Scan Local Only` rewrites recorded completion status from disk; `control.refresh` claims "no change is made to stored data", which is false. |
| `side_effect.query_remote_partitions` | `Fetch Partitions` / `Fetch` is a read-only remote query for scheduler partitions; `side_effect.scan_hpc` says "matching outputs", which is wrong. |

`canonical keys in ui_help.py`: 89 → **95**.

### 4. Two reviewed context annotations

Two in-scope controls derived their risk classification or their transfer
origin **only** from the literal help string that requirement 4 removes:

* `01_hpc_submit.py` / `render_monitor` / `🌐 Scan Local + Remote HPC` — its
  `external_side_effect` family came from the word "download" in
  `"Also SSH to HPC to find subjects ready for download"`. Removing that string
  would silently demote a real remote scan to an ordinary control.
* `01_hpc_submit.py` / `render_download_cleanup` / `Download Results` — its
  `side_effect.download_from_hpc` origin came from the word "HPC" in
  `"Download fMRIPrep outputs from HPC"`. Removing that string would regress it
  to `side_effect.download_to_local`, which is factually wrong for a cluster →
  local transfer.

Both now carry a reviewed `CONTEXT_ANNOTATIONS` entry in
`script/ui_help_registry.py`, which is the registry's own mechanism for exactly
this situation. The notes are truthful and are the deciding evidence. No
`KEY_RULES` mapping changed and no control changed risk classification, so the
high-risk count is unchanged by evidence, not by forcing.

### 5. Page documentation captions

All five sources gained a collapsed `st.expander("About this page")` containing
`st.caption(ui_help.resolve_documentation("page.preprocessing"))`, and a
`from utils import ui_help` import. No tooltip Markdown links were introduced
and no redesign was performed.

### 6. Privacy fix

The flagged example path in the `Example HPC Configuration` block was an
absolute user-home path under a placeholder account name, which matches the
`absolute_user_path` rule. It is now `base: "/remote/project"`, which keeps the
example YAML valid, keeps the `${base}` references meaningful and does not match
the rule. A static test parses the example block with `yaml.safe_load` and
asserts the new value. Concrete connection values remain only in
`longevity_config.yaml`.

Two pre-existing code comments in scope carried a real-range example
participant ID (a root-level fMRIPrep report filename and an inline example in
the report discovery loop). They are not user-facing strings and were not
flagged by the A2/A3 scanner, but they are real-range IDs in scope, so they
were changed to the synthetic `sub-901`. Comment-only; no behaviour change.

## Actual browser evidence (no skipped rollout tests)

`tests/e2e/test_b1_fmri_hpc_help.py` (2 tests, both passing) runs the **real
production app** on an isolated synthetic project: controlled HOME/XDG/config/
data/auth roots, dynamic port, headless Chromium at 1920x1080, no real HPC and
no real imaging data. The HPC host points at `127.0.0.1` port `1`, so every
remote attempt fails immediately and nothing can reach a cluster.

Explicit synthetic state, written through the project's own conventions:

* `bids/sub-901/ses-01` and `ses-02` with synthetic T1w volumes and a valid
  `participants.tsv`;
* `.neuconn/hpc_workflow_state.json` with `job_id: "reconciled"` and
  `current_step: "download"`, so the monitor treats the job as local-only and
  the download section renders;
* `.neuconn/xcpd_pipeline_state.json` with `approvals.fd_gate.approved: true`,
  so the XCP-D Runs tab renders its controls.

| Area | Test | Evidence |
|---|---|---|
| fMRIPrep disabled submit | `test_fmriprep_disabled_submit_and_download_show_guidance` | real **Submit Job** control reached and **disabled**; exact canonical consequence + recovery already visible before enablement |
| fMRIPrep download | same | real **Download Results** control reached with guidance visible; never clicked |
| fMRIPrep cancel | same | real **Cancel Job** control reached and **disabled** for a reconciled local-only state; guidance visible |
| XCP-D start | `test_xcpd_start_and_cleanup_controls_show_guidance` | real **Start FC (no GSR) XCP-D** control reached with guidance visible; never clicked |
| XCP-D cleanup | same | real **Remove all XCP-D outputs** reached with guidance; clicked only to open the confirmation panel (it sets a session flag and reruns); the confirmation panel's **Also remove HPC files** and **Yes, delete** controls are reached with guidance and the test asserts no deletion happened |
| Page documentation | both | the `About this page` expander is opened and the exact `page.preprocessing` documentation text is asserted visible |

The disabled-before-enablement requirement is met by the fMRIPrep Submit Job
control: it is rendered disabled because the synthetic state is not at the
submit step, and its canonical consequence + recovery text is already visible.

No scheduler job was submitted, no remote transfer was started and no output was
deleted.

## Checks run

```bash
python -m pytest tests/test_b1_fmri_hpc_help.py -q
python -m pytest tests/e2e/test_b1_fmri_hpc_help.py -q
python -m pytest tests/test_ui_help_registries.py tests/test_privacy_scan.py \
  tests/test_scan_user_facing_strings.py tests/test_ui_page_inventory.py \
  tests/test_a4_static.py tests/test_b1_ingest_help.py \
  tests/test_b1_connectivity_qc_help.py tests/test_b1_fmri_hpc_help.py -q
python script/ui_help_registry.py --check
python script/scan_user_facing_strings.py --gate
python script/generate_ui_page_inventory.py --check
python script/privacy_scan.py --scan-ports --gate --paths <CI source paths>
python script/privacy_scan.py --gate --paths docs/test-results/python-e2e-2026-12-08
```

Static evidence in `tests/test_b1_fmri_hpc_help.py` (32 tests):

* exactly 29 in-scope high-risk entries in the committed registry;
* every one carries its exact registered canonical `help=` key;
* every high-risk key has an unconditionally visible inline guidance caption
  (captions inside a click-only block do not count);
* every high-risk control except the one documented click-block control has an
  immediately preceding caption carrying its own key, checked with the
  registry's own `_preceding_guidance_key`;
* the click-block control still carries its exact registered `help=`;
* all five sources carry `page.preprocessing` and none uses `page.ingest`,
  `page.qc`, `page.analysis` or `page.settings`, and all import `ui_help`;
* zero controls in scope keep a literal `help_text`;
* zero flagged privacy findings and zero real-range IDs in scope, and no
  absolute user path example remains;
* the example HPC YAML block still parses and `remote_paths.base` is
  `/remote/project`;
* the eleven new canonical entries exist, are non-empty, carry a `docs/`
  caption, and their tooltips contain no Markdown links, URLs or doc paths;
* **B2: zero in-scope exceptions remain, in every family**;
* **B2: all 92 in-scope controls carry a real canonical key**;
* **B2: all 26 closed ordinary controls carry their exact expected key**,
  matched by source + widget + label + key so a line shift cannot re-map one;
* **B2: the three remote-read keys state read-only and "nothing on the cluster
  is changed"; the local-report key states no submission; the connection-option
  key states nothing is written yet**;
* **B2: the 29 high-risk controls are undisturbed and both reviewed context
  annotations survive**;
* **B2: the disabled-state caption and the two unused locals are preserved**;
* **reviewer follow-up: the Refresh Status disabled-state caption is guarded by
  `if not is_real_job`; the blocked parallel-submit caption is guarded by
  `any_active`; neither disabled explanation is an unconditional statement; and
  `submit_help` / `btn_help` are absent (dead code is not pinned)**;
* negative tests for missing help, wrong key, guidance hidden inside a
  click-only block, guidance visible before the control, and a noncanonical
  help string.

`tests/e2e/test_b1_fmri_hpc_help.py`,
`tests/test_b1_fmri_hpc_help.py` and
`docs/developer/fmri-hpc-help-content-review.md` were added to the
`Source privacy gate` path list and the `A3 static tests` step in
`.github/workflows/playwright.yml`. `script/privacy_scan.py` raises
`MissingScanPath` for a nonexistent explicit path, so a missing entry fails the
gate closed rather than silently scanning nothing.

## Stage B2 — the remaining 26 ordinary controls (family closed)

B2 attached an accurate, label/action-specific canonical key to every remaining
in-scope ordinary control. All 26 are help-capable widgets, so each uses a direct
`help=ui_help.resolve_tooltip("<key>")` call; the narrow caption fallback was not
needed and no filler text was used.

| Source | B2 controls closed | Final in-scope exceptions |
|---|---|---|
| `00_fmri_dashboard.py` | 1 | 0 |
| `01_hpc_submit.py` | 11 | 0 |
| `02_qc_reports.py` | 3 | 0 |
| `06_xcpd_pipeline.py` | 8 | 0 |
| `07_xcpd_qc_reports.py` | 3 | 0 |
| **Total** | **26** | **0** |

### All 26 ordinary mappings

| Source | Widget | Label | Canonical key |
|---|---|---|---|
| `00_fmri_dashboard.py` | selectbox | `Filter` | `control.filter_list` |
| `01_hpc_submit.py` | number_input | `Start index` | `control.enter_number` |
| `01_hpc_submit.py` | number_input | `End index` | `control.enter_number` |
| `01_hpc_submit.py` | text_input | `Host` | `control.set_connection_option` |
| `01_hpc_submit.py` | text_input | `User` | `control.set_connection_option` |
| `01_hpc_submit.py` | text_input | `Remote Base` | `control.enter_path` |
| `01_hpc_submit.py` | text_input | `Singularity Image` | `control.enter_path` |
| `01_hpc_submit.py` | button | `🔁 Retry N Failed Subject(s)` | `control.retry` |
| `01_hpc_submit.py` | button | `🔄 Refresh Cluster Status` | `side_effect.query_remote_status` |
| `01_hpc_submit.py` | button | `Refresh Status` | `side_effect.query_remote_status` |
| `01_hpc_submit.py` | multiselect | `Select subjects to restart` | `control.select_action_scope` |
| `01_hpc_submit.py` | button | `Test Connection` | `side_effect.test_remote_connection` |
| `02_qc_reports.py` | button | `⬅ Prev` | `control.navigate_queue` |
| `02_qc_reports.py` | selectbox | `Select subject` | `control.select_subject_session` |
| `02_qc_reports.py` | button | `Next ➡` | `control.navigate_queue` |
| `06_xcpd_pipeline.py` | button | `Generate / Refresh FD Summary` | `side_effect.generate_local_report` |
| `06_xcpd_pipeline.py` | number_input | `FC Pipeline FD Threshold` | `control.enter_number` |
| `06_xcpd_pipeline.py` | number_input | `EC Pipeline Exclusion Threshold` | `control.enter_number` |
| `06_xcpd_pipeline.py` | number_input | `Minimum Remaining Scan Time (s)` | `control.enter_number` |
| `06_xcpd_pipeline.py` | button | `❌ Cancel` (delete confirmation) | `control.cancel` |
| `06_xcpd_pipeline.py` | button | `📥 Fetch HPC log` | `side_effect.fetch_remote_log` |
| `06_xcpd_pipeline.py` | button | `🔄 Refresh status` (HPC variant) | `side_effect.query_remote_status` |
| `06_xcpd_pipeline.py` | button | `🔄 Refresh status` (local variant) | `control.refresh` |
| `07_xcpd_qc_reports.py` | button | `⬅ Prev` | `control.navigate_queue` |
| `07_xcpd_qc_reports.py` | selectbox | `Session` | `control.select_subject_session` |
| `07_xcpd_qc_reports.py` | button | `Next ➡` | `control.navigate_queue` |

### Five new canonical entries added in B2

`canonical keys in ui_help.py`: 95 → **100**.

| Key | Why no existing key fits |
|---|---|
| `side_effect.generate_local_report` | Builds the FD summary and writes plot files locally. `side_effect.generate_local_derivatives` says "derived images" and its recovery names a "Clear Cache" control that does not exist on this page. |
| `side_effect.query_remote_status` | Re-reads job/cluster status from the scheduler. `side_effect.scan_hpc` says "matching outputs", which is wrong for a status query. |
| `side_effect.test_remote_connection` | Runs a read-only host/account check. No existing key describes a connection test. |
| `side_effect.fetch_remote_log` | Copies a run log from the cluster to local storage. Not a download of results and not a status query. |
| `control.set_connection_option` | Host and User are connection settings, not job-script options (`control.set_job_option`) and not paths (`control.enter_path`). |

The three remote-read keys all state explicitly that the operation is read-only
and that nothing on the cluster is changed.

### Information preserved, not dropped (reviewer follow-up applied)

The monitor's `Refresh Status` control previously carried a **conditional**
`help=` expression:

```python
help="Check SLURM job status (disabled for reconciled/local-only state)"
     if not is_real_job else ""
```

That expression is not a literal, so it was not one of the 50 noncanonical
strings B1 replaced, and B2 replaced it with the canonical call. To avoid losing
the disabled-state explanation, a caption was added immediately before the
control. The reviewer asked for it to be **conditional**, so it is now:

```python
with col1:
    if not is_real_job:
        st.caption("Disabled for a reconciled or local-only state.")
    refresh_btn = st.button(
        "Refresh Status",
        type="primary",
        disabled=not is_real_job,
        help=ui_help.resolve_tooltip("side_effect.query_remote_status"),
    )
```

It is shown **only** while the control is disabled and is absent when Refresh
Status is enabled. A test proves both the guard (`if not is_real_job`) and that
no disabled explanation leaks into an enabled state.

### Blocked parallel submit: explanation preserved, dead code removed

`submit_help` was a conditional whose enabled branch was never rendered and
whose disabled branch was only ever a tooltip. The reviewer asked for the
blocked explanation to stay visible while the dead assignment is removed. It is
now a caption guarded by `any_active`, placed **before** the canonical guidance
caption so the guidance caption remains the immediately preceding statement the
registry requires:

```python
if any_active:
    st.caption(
        "Cannot submit — one or more pipelines are currently running or queued."
    )
st.caption(ui_help.inline_guidance("side_effect.submit_hpc_job"))
if st.button(
    "🚀 Submit all incomplete (FC, FC+GSR, EC in parallel)",
    disabled=any_active,
    help=ui_help.resolve_tooltip("side_effect.submit_hpc_job"),
    key="submit_xcpd_parallel_btn",
):
```

Tests prove the caption is guarded by `any_active` and that neither disabled
explanation is an unconditional statement.

`btn_help` was likewise removed: the re-run/start meaning is already carried by
the existing `st.warning` / `st.info` blocks above the control plus the
canonical `side_effect.start_pipeline_run` tooltip and inline guidance.

Both assignments are now gone, and the previous test that pinned their presence
was **replaced** by a test asserting they are absent — dead code must not be
pinned.

### Context-annotation rationale

`01_hpc_submit.py` carries **five** reviewed `CONTEXT_ANNOTATIONS` in total, not
two. Three of them (`BIDS data`, `Derivatives`, `Work directories` in
`render_download_cleanup`) are pre-existing from A3 and were never touched by
this family. Two were added in B1:

* `🌐 Scan Local + Remote HPC` got `external_side_effect` from the word
  "download" in its old help string. Removing it would have silently demoted a
  real remote scan to an ordinary control.
* `Download Results` got `side_effect.download_from_hpc` from the word "HPC" in
  its old help string. Removing it would have regressed a cluster → local
  transfer to `side_effect.download_to_local`, which is factually wrong.

The notes are truthful and are the deciding evidence. No `KEY_RULES` mapping
changed and no control changed risk classification in any stage, so the
high-risk count is unchanged by evidence, not by forcing. All five annotations
survive the reviewer follow-ups.

### The documented failure-handler upload exception (unchanged by B2)

`📤 Upload fMRIPrep to HPC` in `06_xcpd_pipeline.py` is only reachable inside the
**Start** button's failure handler (`if st.button(... start ...)` → `except` →
`if "no remote fMRIPrep directory" in err_msg and run_on_hpc:`). An immediately
preceding caption there would be hidden inside a click-only block, which the
requirement forbids. It therefore carries the exact registered
`help=ui_help.resolve_tooltip("side_effect.upload_to_hpc")` and **no** adjacent
caption; the key's unconditional visible guidance is provided by the sibling
`Upload fMRIPrep derivatives` control in the `📤 Upload fMRIPrep to HPC`
expander. Static tests pin both facts.

**This is a semantic concern for the reviewer:** the guidance for that specific
control is only reachable after clicking Start and hitting the missing-remote-
fMRIPrep error. Moving the control out of the failure handler would fix it, but
that is a behaviour change and was deliberately not made.

### Unused locals: removed (reviewer follow-up)

B2 originally kept `submit_help` and `btn_help` in `06_xcpd_pipeline.py` as
unused locals, on the grounds that no pre-existing hunk should be removed merely
because a local becomes unused. The reviewer overruled that: dead code must not
be pinned. Both assignments are now deleted, the blocked-submit explanation is
preserved as a conditional visible caption, and the test that pinned the locals
was replaced by one asserting they are absent.

## Registry and A1 state

`script/ui_help_registry.py --write --reviewer builder-reviewer` was run once
with a specific reason. The committed registries now record:

| Metric | Before B1 | After B1 | After B2 | **After follow-ups** |
|---|---|---|---|---|
| `actionable_control_help` | 360 | 294 | 268 | **268** |
| `canonical_text` | 103 | 53 | 53 | **53** |
| `high_risk_documentation` | 0 | 0 | 0 | 0 |
| `page_documentation` | 0 | 0 | 0 | 0 |
| `privacy` | 1 | 0 | 0 | **0** |
| **Total exceptions** | **464** | 347 | 321 | **321** |
| High-risk actions (global) | 162 | 162 | 162 | **162** |
| In-scope high-risk | 29 | 29 | 29 | **29** |
| In-scope exceptions | 142 | 26 | 0 | **0** |
| Ratchet baseline revision | 9 | 10 | 11 | **11** (no new entry) |
| Canonical keys | 89 | 95 | 100 | **100** |
| Reviewed annotations on `01_hpc_submit.py` | 3 | 5 | 5 | **5** |

Every family decreased or stayed flat; nothing increased. The B1 and B2
regenerations used an explicit `--reviewer builder-reviewer` and a specific
`--ratchet-reason`. The follow-up regeneration shifted anchors only, so
`script/ui_help_registry.py --write` reported
`ratchet baseline unchanged (no history entry appended)` — counts and digest are
identical, so no ratchet revision was created.

A1 was regenerated because the five in-scope sources are recorded inputs whose
`sha256` changed. It was regenerated **after** the browser lane so the recorded
`docs/developer/ui-native-route-evidence.json` hash matches freshly produced
evidence.

## Reviewer checklist

- [x] RA signoff — Clive, 2026-12-08 — APPROVED
- [x] Admin signoff — Clive, 2026-12-08 — APPROVED
- [x] `builder-reviewer` independent technical review — APPROVED
- [x] Each caption is accurate for its exact control
- [x] No required caption is hidden behind a click or authorization gate
- [x] No legacy help/caption conflicts with canonical text
- [x] Counts decrease only; no exception added; ratchet reason recorded
- [x] Zero in-scope exceptions in every family (B2)
- [x] One documented deviation (click-block upload control) reported, not hidden
- [x] Reviewer follow-ups applied: both disabled explanations are conditional,
  `submit_help` / `btn_help` dead code removed and no longer pinned
- [x] Reviewer semantic concerns recorded: failure-handler guidance reachability
