# Data Ingest help rollout — content review packet

**Date:** 2026-12-08
**Scope:** Data Ingest only; B1/B2 and all closeout findings complete.

> RA signoff: **APPROVED** — Clive, 2026-12-08.
> Admin signoff: **APPROVED** — Clive, 2026-12-08.
> `builder-reviewer` independent technical review: **APPROVED** — no remaining findings.
>
> RA and admin approvals were supplied by Clive in the project conversation on
> 2026-12-08 and are recorded here with the independent technical review.

## What changed

For **all 56** registered ingest high-risk actions
(`high_risk_actions.json`, anchors under `neuconn_app/pages_ingest/`):

* `help=ui_help.resolve_tooltip("<registered key>")` attached to the exact
  control, matched by `source` + `widget` + `label`/`key`.
* A visible `st.caption(ui_help.inline_guidance("<registered key>"))` placed
  **before** the control's statement, so it is not hidden inside a click-only
  block and stays visible when the control is disabled or not clicked.

Control keys, callbacks, `disabled` predicates, ordering and identity logic are
unchanged.

### Per-page high-risk counts

| Page | High-risk controls |
|---|---|
| `00_ingest_dashboard.py` | 15 |
| `01_upload.py` | 1 |
| `02_review_commit.py` | 21 |
| `03_jobs.py` | 1 |
| `04_participants.py` | 3 |
| `05_mri_protocol.py` | 4 |
| `06_verify_identity.py` | 8 |
| `07_compare_series.py` | 3 |
| **Total** | **56** |

## Key mappings

All 56 controls use the key registered for them in
`high_risk_actions.json`. The 24 distinct keys used are:

| Key | Controls |
|---|---|
| `gating.provide_decision_reason` | 13 |
| `side_effect.download_to_local` | 4 |
| `side_effect.save_review_decision` | 4 |
| `gating.force_enable_session` | 4 |
| `destructive.uncommit_to_review` | 3 |
| `destructive.remove_upload` | 3 |
| `gating.confirm_attestation` | 3 |
| `gating.confirm_destructive_action` | 1 |
| `gating.accept_not_acquired` | 3 |
| `side_effect.run_local_analysis` | 3 |
| `destructive.cancel_job` | 2 |
| `side_effect.apply_subject_swap` | 1 |
| `side_effect.apply_subject_migration` | 1 |
| `side_effect.apply_bids_recovery` | 1 |
| `side_effect.commit_to_bids` | 1 |
| `side_effect.start_local_ingest` | 1 |
| `side_effect.reassign_ingest_job` | 1 |
| `side_effect.update_participants_metadata` | 1 |
| `side_effect.apply_exclusions_to_jobs` | 1 |
| `side_effect.prepare_brain_overlay` | 1 |
| `gating.restore_expected` | 1 |
| `gating.accept_protocol_deviation` | 1 |
| `admin.add_exclusion_rule` | 1 |
| `admin.update_identity_key` | 1 |

### New canonical entry added in B1

| Key | Why |
|---|---|
| `control.select_input_files` | No existing key described selecting the upload input files (`01_upload.py` file uploader). |

`inline_guidance(key)` was added to `neuconn_app/utils/ui_help.py`; it returns
plain `Consequence: … Recovery: …` text with no Markdown links and no
documentation paths. Documentation stays separate in captions/expanders.

## Other changes in this stage

* **About documentation caption** added to all 8 ingest pages using
  `ui_help.resolve_documentation("page.ingest")` inside a collapsed
  `st.expander("About this page")`. No tooltip Markdown links.
* **6 noncanonical inline help strings replaced** with canonical keys:
  * `00_ingest_dashboard.py` "🔄 Rescan all checks" → `control.rescan`
  * `02_review_commit.py` "🔄 Rescan sessions" → `control.rescan`
  * `01_upload.py` "🔄 Rescan session status" → `control.rescan`
  * `00_ingest_dashboard.py` "Not expected (dropout)" → `gating.accept_not_acquired`
  * `02_review_commit.py` "Allow replacing existing BIDS files (backed up first)" → `gating.confirm_destructive_action`
  * `01_upload.py` "Drag one session ZIP or DICOM files here" → `control.select_input_files`
* **3 privacy findings resolved** by replacing real-range example IDs with
  synthetic ones. The raw offending values are deliberately not reproduced
  here; the exact anchors are `02_review_commit.py` (1 finding, placeholder
  text) and `04_participants.py` (2 findings, example TSV rows), all replaced
  with `sub-901` / `sub-902` style IDs outside the reserved study range.
* **Registry discovery** (`script/ui_help_registry.py`) now recognises a direct
  `help=ui_help.resolve_tooltip("<key>")` call as attached canonical help and
  records the exact key. Unknown keys and noncanonical text still fail.

## Checks run

```bash
python -m pytest tests/test_b1_ingest_help.py -q
python -m pytest tests/test_ui_page_inventory.py tests/test_a4_static.py \
  tests/test_privacy_scan.py tests/test_scan_user_facing_strings.py \
  tests/test_ui_help_registries.py tests/e2e/test_conftest_safety.py -q
python script/privacy_scan.py --scan-ports --gate --paths <CI source paths>
```

Static evidence in `tests/test_b1_ingest_help.py`:

* all 56 ingest high-risk controls carry their exact registered canonical key;
* every one of those keys has an unconditionally visible inline guidance
  caption;
* no registered control keeps a noncanonical help string;
* all 8 pages have a `page.ingest` documentation caption;
* no real-range example IDs remain in ingest pages;
* negative tests for missing help, wrong key, and guidance hidden inside a
  click-only block.

## B2 ordinary-control rollout

All **103** remaining ingest `actionable_control_help` exceptions were resolved
(verified count from discovery, not the 108 estimate). Each received an accurate
canonical key via `help=ui_help.resolve_tooltip('<key>')`.

15 new label/action-specific canonical entries were added (62 -> 77 keys):
`control.select_subject_session`, `control.filter_list`,
`control.navigate_to_page`, `control.set_mapping`, `control.type_confirmation`,
`control.select_decision`, `control.edit_table`, `control.toggle_display`,
`control.open_record`, `control.select_view`, `control.retry`,
`control.copy_link`, `control.navigate_queue`, `control.enter_pattern`,
`control.select_job`. No generic filler text was used.

**Per-page remaining ingest exceptions after B2: 0** for
`actionable_control_help`, `canonical_text` and `privacy`.

### Actual browser evidence — ALL FIVE representative areas (no skips)

`tests/e2e/test_b4_ingest_help.py` (6 tests, all passing) runs against the
**real production app** via the existing `ingest_dashboard_server` fixture
(isolated synthetic project, controlled HOME/XDG/config/data/auth roots,
dynamic port). Job state is created explicitly where a control requires it.

| Area | Test | Evidence |
|---|---|---|
| Uncommit | `test_uncommit_control_reached_with_canonical_help_and_guidance` | real "Uncommit to pending review" control reached; guidance present + visible |
| Uncommit (disabled) | `test_disabled_uncommit_button_shows_guidance_before_enablement` | button **disabled**, exact canonical consequence+recovery already visible, enables only after "Type UNCOMMIT to confirm" |
| Commit to BIDS (disabled) | `test_disabled_commit_button_shows_guidance_before_enablement` | Commit button reached and **disabled** (RA blocked by failing DICOM check); guidance visible before enablement |
| Identity override | `test_identity_override_guidance_visible_for_admin` | T1 identity forced to `fail`; admin override control reached; guidance visible |
| Participant update | `test_participant_update_control_reached_with_guidance` | CSV/TSV import tab + file upload; "Apply participant update" guidance visible |
| Recovery | `test_recovery_control_reached_with_guidance` | BIDS-only session created; "Preview recovery" clicked; "Apply recovery" guidance visible |

### B3/B4 regression root causes and fixes

1. `02_review_commit.py` render guard: the About expander was inserted between
   `st.error("No active project.")` and its `return`, making the return
   unconditional so Review & Commit never rendered. Guard restored.
2. `04_participants.py`: `st.data_editor()` rejects `help=` on Streamlit 1.51.0
   (`DataEditorMixin.data_editor() got an unexpected keyword argument 'help'`),
   which crashed the Participants page. The `help=` was removed and the
   canonical guidance is now an always-visible inline caption; help-incapable
   widgets with a preceding canonical caption count as covered.
3. 111 closing brackets left at column 0 by offset-based insertions were
   re-indented to match their opening line.

## Final closeout state

* **309 static tests passed**; the exact active lane has **102 passed and the
  two established quarantine skips**, with no rollout test skipped or failed.
* High-risk coverage is **162 globally / 56 ingest**, including the BIDS
  replacement confirmation. Exception totals are **507 actionable help / 114
  canonical text / 1 privacy = 622**, with **zero ingest exceptions**.
* The exact CI source gate scans **56 files with zero findings**; the artifact
  gate scans **44 files with zero findings**. A1, registry and post-lane
  evidence checks pass, and nonexistent scan paths fail closed.

## Intermittent test note

During the later Settings rollout, `test_mark_not_expected_and_restore` failed
once with a 30-second timeout while locating the **Restore expected** button in
its collapsed-expander fallback. It then passed in isolation and in the next
three full-lane runs. No root cause was established and no production code was
changed in response. This is a timing-sensitive test observation, not a hidden
failure or a claim of proven production regression.

## Reviewer checklist

- [x] RA signoff — Clive, 2026-12-08 — APPROVED
- [x] Admin signoff — Clive, 2026-12-08 — APPROVED
- [x] `builder-reviewer` independent technical review — APPROVED
- [x] Each caption is accurate for its exact control
- [x] No required caption is hidden behind a click or authorization gate
- [x] No legacy help/caption conflicts with canonical text
