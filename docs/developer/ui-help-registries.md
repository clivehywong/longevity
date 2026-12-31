# UI help registries (Track A, stage A3)

**Status:** A3, revised after the `builder-reviewer` A3 review. Registries and
static checks only — **no Track B rollout has occurred**. No production page
content was edited in A3.

| Artifact | Path |
|---|---|
| Canonical help text | `neuconn_app/utils/ui_help.py` |
| Page registry | `neuconn_app/config/ui_help/page_registry.json` |
| High-risk action registry | `neuconn_app/config/ui_help/high_risk_actions.json` |
| Committed exception registry | `neuconn_app/config/ui_help/exception_registry.json` |
| Ratchet baseline (append-only history) | `neuconn_app/config/ui_help/ratchet_baseline.json` |
| JSON schemas | `neuconn_app/config/ui_help/schemas/*.schema.json` |
| Discovery / generation / check | `script/ui_help_registry.py` |
| Tests | `tests/test_ui_help_registries.py` |
| A1 inventory (unchanged) | `docs/developer/ui-page-inventory.md` |
| A2 lane/privacy doc | `docs/developer/ui-e2e-privacy.md` |

## Ownership and reviewer model

* `owner` and every exception's `reviewer` are **`builder-reviewer`**.
* A3 records this attribution; the final independent review verifies it.
* A3 owns the committed exception registry and its ratchet. A2 reported
  findings; A3 makes them exact and enforceable.

### Attribution is an assertion, not proof

`--write` **requires** an explicit `--reviewer builder-reviewer`. The script no
longer stamps attribution silently, and it accepts no other value.

Every ratchet history entry and the baseline itself carry an `attribution` /
`attribution_note` field reading:

> reviewer attribution is an auditable assertion verified by
> `builder-reviewer`, not cryptographic proof of authorship

This is deliberate. The flag records *who claims to have reviewed the change*;
it does not and cannot prove who ran the command. The claim is verified by
`builder-reviewer` during review. Treat a mismatch between the recorded
attribution and the actual reviewer as a process failure, not as something the
tool can detect.

## Commands

```bash
# Regenerate the three registries (refuses without --reviewer, and refuses an
# increase without a specific --ratchet-reason)
python script/ui_help_registry.py --write \
  --reviewer builder-reviewer \
  --ratchet-reason "<specific reviewed change>"

# Verify (CI gate)
python script/ui_help_registry.py --check

# A3 user-facing string privacy gate
python script/scan_user_facing_strings.py --gate

# A2 report generation (still available)
python script/scan_user_facing_strings.py

# Focused static tests
python -m pytest tests/test_ui_help_registries.py \
  tests/test_privacy_scan.py tests/test_scan_user_facing_strings.py -q
```

## Current counts

| Registry | Before A3 review | After A3 review |
|---|---|---|
| Pages (34 custom + 8 native) | 42 | **42** |
| A1 app-level shared renderers | 2 | **2** |
| A3 page-internal shared helper sources | 0 (implicitly omitted) | **5** |
| Reviewed exclusions | 0 (undocumented) | **5** |
| Actionable widget calls in scope | not reconciled | **680** |
| Actionable controls discovered | 609 | **680** |
| High-risk actions | 120 | **161** |
| Canonical help keys defined / used | 49 / 38 | **61 / 48** |

High-risk by family (a control may belong to more than one family):
`external_side_effect` 74, `destructive` 39, `gating` 34, `admin` 28.

### Exception ratchet

| Family | Before | Committed limit |
|---|---|---|
| `actionable_control_help` | 609 | **680** |
| `canonical_text` | 116 | **120** |
| `high_risk_documentation` | 0 | **0** |
| `page_documentation` | 0 | **0** |
| `privacy` | 4 | **4** (preserved) |
| **Total** | 729 | **804** |

The increase is recorded in ratchet history revision 2 with a specific reason
naming this A3 review repair. `privacy` did **not** increase.

## Discovery scope

### Receivers

Discovery follows widget receivers instead of only accepting `st` /
`st.sidebar`. A widget call is discovered when its receiver provably resolves
to:

* `st`,
* `st.sidebar`, or an alias of it (`sidebar = st.sidebar` in `app.py`), or
* a `DeltaGenerator` produced by `st.columns` / `st.tabs` / `st.container` /
  `st.form` / `st.expander` / `st.sidebar` / `st.empty` / `st.popover` —
  including tuple-unpacked names (`col1, col2 = st.columns(2)`) and subscripted
  aliases (`cols[0]`, `filter_cols[1]`, `session_columns[session_offset]`).

A name is only usable as a receiver when **every** binding of it in the module
resolves to a known kind. One unknown binding makes the name unexplained.

**Reconciliation is mandatory.** `widget_call_audit()` counts every actionable
widget call in scope and every discovered control, and both `--check` and
`--write` fail when:

* any call has an unexplained receiver, or
* the two counts disagree.

`st.data_editor` and `st.link_button` were added to `ACTIONABLE_WIDGETS`; both
were previously invisible to discovery.

### A3 shared helper sources (explicitly reviewed)

These five page-internal helper modules are imported by in-scope A1 routes and
render their own Streamlit controls. They are **A3's** scope, kept deliberately
separate from A1's two app-level shared renderers (`neuconn_app/app.py` and
`neuconn_app/utils/auth.py`), and A1 is not edited.

| Helper | Widgets | Imported by | Reviewed effect |
|---|---|---|---|
| `utils/matrix_renderer.py` | 11 | `pages/05_matrix_demo.py` | browser download only |
| `utils/xcpd_qc.py` | 5 | `06_xcpd_pipeline.py`, `07_xcpd_qc_reports.py` | cluster download, QC gate approval, browser download |
| `utils/papaya_wrapper.py` | 4 | `01_fALFF_ReHo.py`, `02_review_commit.py`, `06_verify_identity.py` | display only |
| `utils/connectivity_viewer.py` | 3 | five connectivity viewer pages | navigation selectors only |
| `utils/group_stats_ui.py` | 11 | `pages/06_📊_Group_Statistics.py` | browser download only |

`utils/auth.py` is an A1 shared renderer, so its **login form** (Project
selectbox, Username, Password, `Sign in` form submit) and its `Sign out` button
are already in scope and are covered.

`--check` verifies that each helper still exists, still exists on disk for every
declared importer, and is still actually imported by it.

### Reviewed exclusions (exact, never silent)

| Source | Actionable widget calls | Reason |
|---|---|---|
| `neuconn_app/utils/04_submit_group_stats.py` | 45 | Legacy untracked duplicate; A1 documents it as never imported and never dynamically loaded |
| `neuconn_app/pages_fmri/connectivity/04_Export_Report.py` | 31 | A1 unreferenced page module |
| `neuconn_app/pages_fmri/subject_level/01_local_measures.py` | 1 | A1 unreferenced page module |
| `neuconn_app/pages_fmri/subject_level/02_seed_connectivity.py` | 4 | A1 unreferenced page module |
| `neuconn_app/pages_general_qc/02_anat_papaya_viewer.py` | 4 | A1 unreferenced page module |

`--check` re-counts each excluded file and fails if the count drifts, so an
exclusion can never quietly absorb new widgets.

## Classification evidence

Classification is deterministic text matching. Each control carries three
evidence tiers:

1. **primary** — literal `label` + literal `key`, underscores normalised to
   spaces. **Hyphens are preserved**; the risk verbs use a `(?<![\w-])` guard,
   which is what stops `Band-stop min` and `drag-and-drop` from matching `stop`
   and `drop`.
2. **secondary** — `help=` (literal and resolved dynamic fragments), resolved
   dynamic label/key fragments, enclosing `st.expander` / `st.popover`
   captions, reviewed context annotations, and widget-name evidence.
3. **function name** — used **only** for annotation matching and never for
   classification or key selection. Using it classified every selector inside
   `_render_submit_tab` / `_render_kill_restart` as a high-risk action.

`_classify` takes the first non-empty tier. `_select_key` consults, in order:
`WIDGET_KEY_OVERRIDES`, origin disambiguation, `KEY_RULES` over primary, then
`KEY_RULES` over secondary, then the family fallback.

### Deliberately narrow rules

The review asked for high-risk additions without a naive rule that flags benign
controls. Concretely:

* The pipeline start/stop rules are scoped to XCP-D
  (`(?<![\w-])(start|re-?run|launch)\b[^.]{0,40}\bxcp-?d\b`), so a generic
  "start" word never classifies a control.
* `^run on\b` and `^select\b` are non-high-risk: execution-target and scope
  selectors choose *where* or *what* an action runs on, they do not perform it.
  A scope selector that names the destructive verb it scopes
  (`^select\b.*\bto (kill|delete|remove)\b`) is re-admitted as `gating`.
* `^cancel\b` stays non-high-risk, but a deterministic override re-admits a
  control whose evidence shows it cancels a real job / run / queued submission.
* `discard` requires an object (`discard … data/results/outputs/files/scans`),
  so "volumes to discard" in a help string is not destructive.
* `drop` is guarded so `drag-and-drop` is not destructive.

### Context annotations

Five reviewed `CONTEXT_ANNOTATIONS` entries supply origin evidence for controls
whose own text carries none. Each is keyed by `source::function` **plus** an
exact `label` filter, so an annotation can never leak onto a neighbouring
control in the same function. Renaming the function or relabelling the control
drops the annotation and forces a regeneration; `--check` fails if an
annotation targets a function that no longer exists.

## High-risk additions from the A3 review

| Control | Anchor | Canonical key |
|---|---|---|
| Cleanup Remote | `01_hpc_submit.py:1640` | `destructive.remove_remote_files` |
| BIDS data / Derivatives / Work directories (cleanup scope) | `01_hpc_submit.py:1634/1636/1638` | `destructive.remove_remote_files` |
| Reset Workflow | `01_hpc_submit.py:1676` | `destructive.clear_job_state` |
| Upload fMRIPrep derivatives | `06_xcpd_pipeline.py:561` | `side_effect.upload_to_hpc` |
| Start / Re-run XCP-D (dynamic label) | `06_xcpd_pipeline.py:929` | `side_effect.start_pipeline_run` |
| Stop XCP-D | `06_xcpd_pipeline.py:988` | `destructive.stop_pipeline_run` |
| Cancel queued job | `06_xcpd_pipeline.py:904` | `destructive.cancel_job` |
| Regenerate all | `04_Group_Results_Summary.py:1135` | `side_effect.run_local_analysis` |
| Generate missing | `04_Group_Results_Summary.py:1118` | `side_effect.run_local_analysis` |
| ✅ Confirm delete | `04_Group_Results_Summary.py:1066` | `destructive.delete_analysis_result` |
| ✅ Confirm delete all selected | `04_Group_Results_Summary.py:1628` | `destructive.delete_analysis_result` |
| Apply not-expected status | `00_ingest_dashboard.py:125` | `gating.accept_not_acquired` |
| Accept documented deviation | `00_ingest_dashboard.py:424` | `gating.accept_not_acquired` |
| Restore expected | `00_ingest_dashboard.py:172` | `gating.restore_expected` |
| Cancel job (ingest) | `03_jobs.py:104`, `00_ingest_dashboard.py:937` | `destructive.cancel_job` |
| Cancel submitted HPC job | `02_submit_seed_connectivity.py:808`, `04_submit_group_stats.py:1714` | `destructive.cancel_job` |
| Sign in | `utils/auth.py:406` | `admin.sign_in` |
| XCP-D QC download / approve | `utils/xcpd_qc.py:108/118/128/176` | `download_from_hpc` / `gating.approve_threshold` |

New canonical entries added: `destructive.stop_pipeline_run`,
`destructive.cancel_job`, `side_effect.start_pipeline_run`,
`gating.restore_expected`, `admin.sign_in`, `page.shared_renderer`,
`page.shared_helper`.

### A3 re-review follow-ups

**Force-enable split.** The persisted `⚡ Force Enable Download` control
(`01_hpc_submit.py:1550`) calls `_save_state_to_disk`, so a reload does **not**
clear it; the three `Identity reviewer override: …` checkboxes and the
`Administrator override: commit despite unresolved identity cases` checkbox
(`02_review_commit.py:1430`, `1440`, `1448`, `1493`) are session-only and write
nothing. A single key could not describe both, so `gating.force_enable` is
removed and replaced by:

| Key | Controls | Consequence | Recovery |
|---|---|---|---|
| `gating.force_enable_persisted` | `01_hpc_submit.py:1550` | step advanced, override written to stored workflow state on disk, survives a reload | reset the workflow or clear the stored workflow state |
| `gating.force_enable_session` | `02_review_commit.py:1430/1440/1448/1493` | action available, **nothing is written to disk** | reload the page |

Rules: `(?<![\w-])force\b[^.]{0,40}\benable\b[^.]{0,40}\bdownload\b` and
`(?<![\w-])(administrator|identity reviewer) override\b`. Both mappings and both texts are pinned by
`test_force_enable_split_is_pinned_to_the_right_controls`,
`test_force_enable_controls_in_the_registry_use_the_split_keys`,
`test_force_enable_persisted_text_states_the_stored_write` and
`test_force_enable_session_text_restores_reload_to_clear`.

**Documented protocol deviation.** `00_ingest_dashboard.py:424` calls
`accept_protocol_missing`, which writes a protocol-exception record plus an
audit entry for one exact `(participant, session, code, sequence)` finding and
does not touch BIDS, DICOMs or the global protocol rules. It no longer borrows
the not-expected text; `gating.accept_protocol_deviation` states the
protocol-exception write and that **there is no revoke control** (the exceptions
file is backed up before the write). `Apply not-expected status`,
`Not expected (dropout)` and `Accept as not acquired` keep
`gating.accept_not_acquired`.

**Recovery / swap / migration.** None of these commit converted files, and none
may claim the Uncommit recovery that only applies to a real BIDS commit:

| Control | Key | What it actually does |
|---|---|---|
| `02_review_commit.py:463` "Apply recovery" | `side_effect.apply_bids_recovery` | creates a **recovered committed job** from staged NIfTI copies and linked source DICOMs; BIDS files, inbox folders and archived DICOMs are **not modified** |
| `02_review_commit.py:964` "Apply subject swap" | `side_effect.apply_subject_swap` | exchanges the subjects on both pending jobs and resets their T1 identity checks; backup first; no BIDS files or DICOM sources moved |
| `02_review_commit.py:1035` "Apply committed migration" | `side_effect.apply_subject_migration` | rewrites the committed BIDS subject folder and filenames, `participants.tsv`, QC keys and the identity registry; backup first |

`Commit to BIDS` (`02_review_commit.py:1519`) keeps `side_effect.commit_to_bids`
and is now the only control using it.

**Page metadata.** `custom/fmri-analysis/preprocessing/fmriprep-submit` declared
`downloaded results` as an output but listed no download side effect; it now
declares "downloads fMRIPrep results from the cluster to local storage".

## Semantic audit of canonical mappings

Every high-risk action's `canonical_help_key` is audited against the concrete
control, not just checked for key existence.

### Corrected factual defects

| Entry | Was | Now |
|---|---|---|
| `gating.force_enable` | one key for two different storage semantics | **Split** into `gating.force_enable_persisted` (stored workflow state, survives reload) and `gating.force_enable_session` (nothing written, reload clears it). The generic key is removed. |
| "Accept documented deviation" | `gating.accept_not_acquired` | `gating.accept_protocol_deviation` — a documented deviation is a different decision from "never acquired" |
| "Apply recovery" / "Apply subject swap" / "Apply committed migration" | `side_effect.commit_to_bids` | `side_effect.apply_bids_recovery` / `side_effect.apply_subject_swap` / `side_effect.apply_subject_migration` — none of them commit converted files, and none may claim the Uncommit recovery |
| `gating.approve_threshold` recovery | "Reopen the gate page to revoke the approval" | **There is no revoke control**; re-running the pipeline invalidates the approval |
| `destructive.remove_remote_files` recovery | "Re-upload the inputs to recreate the remote working files" | Re-upload **and re-run**; re-uploading alone does not bring deleted outputs back |
| `admin.apply_settings` consequence | "The configuration file is rewritten" | Names the **on-disk configuration file rewrite** explicitly |
| `side_effect.download_from_hpc` | "Downloads the selected results from the cluster" | Explicitly a **cluster-to-local transfer, not a browser download** |
| `side_effect.download_to_local` | "The file is written to the browser download location" | Adds that **nothing is read from or written to the cluster** |
| `destructive.delete_analysis_result` | singular | plural; the bulk confirm-delete control deletes several |

### The four HPC result downloads

`01_hpc_submit.py:1577`, `02_submit_seed_connectivity.py:1040`,
`06_xcpd_pipeline.py:1073` and `04_submit_group_stats.py:1771` all live in HPC
download tabs and rsync from the cluster. They previously resolved to
`side_effect.download_to_local` (a browser download), which was factually wrong.
All four are now `side_effect.download_from_hpc`, pinned by
`test_the_four_hpc_result_downloads_are_cluster_transfers`.

The origin is decided by `_origin_key`: the verb must be in the control's
**primary** text and the origin word (`hpc` / `remote`) somewhere in the wider
evidence. Requiring both words in the full evidence made
"🗑️ Clean up HPC files" resolve to a download, because its expander caption
mentions downloading.

### `check()` re-derives, it does not just look up

`--check` rebuilds every control from current source and current rules and fails
on:

* `stale canonical_help_key for <id>` — committed key differs from re-derived;
* `stale risk families for <id>` — committed families differ from re-derived;
* `committed key_rules / classification_rules / non_high_risk_rules /
  high_risk_overrides / widget_key_overrides / context_annotations do not match
  the current source rules`.

Editing `KEY_RULES` therefore fails the check until the registry is regenerated
(`test_negative_editing_key_rules_makes_the_committed_mapping_stale`).

## Exact-anchor matching

Every control anchor is exact and stable:

```json
{ "source": "neuconn_app/pages_ingest/02_review_commit.py",
  "line": 1519, "widget": "button",
  "label": "Commit to BIDS", "key": null, "occurrence": 1 }
```

`control_id` is `ctl_` plus the first 16 hex characters of the SHA-256 of that
canonical anchor JSON. Consequences:

* Moving a control to a different line changes its `control_id`, so the
  committed exception becomes **stale** and the control becomes **uncovered** —
  both fail the check. Nothing disappears silently.
* Relabelling or re-keying a control has the same effect.
* `occurrence` disambiguates two identical `(widget, label, key)` triples in
  the same file.

The anchor contains **only** literal label / key. Resolved dynamic fragments are
classification evidence and never enter the anchor, so a f-string key does not
make an anchor unstable.

**No wildcard exceptions exist.** The check rejects any exception whose
`source` contains `*`. The JSON schema cannot express that rule, so
`test_wildcard_source_anchor_is_rejected_by_the_check` proves the check does.

## Canonical text rules

* `neuconn_app/utils/ui_help.py` is the single source for shared canonical
  tooltip / inline consequence / recovery / documentation text.
* `tooltip` must contain **no Markdown links and no URLs**; documentation paths
  live only in `documentation`, which is caption/expander text. This is enforced
  by tests.
* Unknown keys raise `KeyError` — a typo fails loudly instead of rendering
  empty help.
* A3 attaches **nothing** to production widgets. `actionable_control_help`
  exceptions record that canonical help is not yet attached; rollout and
  verification belong to Track C.

### `page.*` documentation points at workflows

A caption on a page must send the reader to the workflow, not to the audit trail
of the help registries. `page.ingest` / `page.qc` / `page.preprocessing` /
`page.analysis` / `page.settings` now point at
`docs/user/workflows/{dicom-ingest,bids-validation-and-qc,fmriprep-hpc-workflow,connectivity-analysis,neuconn-app}.md`.
`page.native` points at the A1 route inventory.

`page.shared_helper` is the single documented exception: it documents the A3
review scope itself, which only exists in this document. Enforced by
`test_page_documentation_points_at_workflow_docs_not_the_registry_doc`.

A1's two shared renderers use `page.shared_renderer`
(`docs/developer/ui-mechanics.md`); the five A3 helper modules use
`page.shared_helper`. The two keys are distinct and tested as such.

## Risk classification

Classification is deterministic text matching over the evidence tiers above.

* Risk patterns, non-high-risk rules, high-risk overrides, widget key overrides
  and key-selection rules are **committed in the registry**, so the rules are
  reviewable and the counts reproducible.
* Display-only labels (`Show only …`, `Filter …`, `Display …`, `Hide …`,
  `Select all …`, `Deselect all …`, `Run on …`, `Select …`) are excluded
  deterministically so a filter checkbox is not registered as a gating action.
* Dynamic-label controls are classified from their resolved fragments and their
  `help=`; a test proves the deterministic outcome.

`high_risk_documentation` and `page_documentation` limits are **0**: A3 makes
the documentation *requirement* machine-readable rather than excepting it.
Those families exist so a future genuinely-unavoidable gap can be registered
exactly.

## Ratchet update semantics

**What this ratchet is:** a *reviewed, auditable* ratchet. It is **not** an
absolute cap — a deliberate, attributed increase is possible, but it cannot be
silent.

`ratchet_limits` in `exception_registry.json` alone would allow silent
inflation (raise the limit and the equality check passes). The committed
`ratchet_baseline.json` closes that hole by pinning `current`,
`exception_id_digest`, `attribution_note` and an **append-only** `history`.

### `--write` refusals

| Situation | Result |
|---|---|
| no `--reviewer` | **REFUSED**, exit 2, nothing written |
| `--reviewer` other than `builder-reviewer` | argparse error, exit 2 |
| any family increases, no `--ratchet-reason` | **REFUSED**, exit 2, nothing written |
| boilerplate reason (`Regenerated by script/ui_help_registry.py --write`) | **REFUSED** |
| reason shorter than 20 characters | **REFUSED** |
| reason identical to the previous revision's reason | **REFUSED** |
| unexplained widget receiver in scope | **REFUSED** |

The refusal happens **before** any file is written, so a refused write leaves
the committed registries byte-identical
(`test_write_refuses_increase_without_a_reason` asserts the output directory
stays empty).

A decrease followed by a re-inflation is still an increase relative to the
committed baseline, so it needs its own **new** reason; the previous revision's
reason is refused
(`test_decrease_then_reinflation_requires_a_new_reason`).

### No-op writes

A regeneration that changes neither the per-family counts nor the exception id
digest appends **no** history entry and leaves `ratchet_baseline.json`
byte-identical. A no-op therefore cannot be used to launder a later increase
(`test_noop_write_does_not_append_history`,
`test_noop_write_leaves_the_committed_file_identical`).

### `--check` invariants

1. actual per-family counts **equal** `ratchet_limits`;
2. `ratchet_limits` **equal** `ratchet_baseline.current`;
3. the exception id-set digest **matches** the baseline digest;
4. history is non-empty, strictly increasing, fully attributed (`reviewer`,
   non-empty `reason`, non-empty `attribution`);
5. the **latest history entry** matches `current` **and** its digest matches the
   baseline digest, so history / digest / current stay mutually consistent;
6. `attribution_note` matches the committed assertion text.

Both directions of limit change are covered by negative tests.

## Page registry quality

`purpose`, `inputs`, `outputs` and `side_effects` are **curated per page** for
all 42 routes.

`metadata_scope` is **derived, not constant**. It used to be the literal
`"page_specific"` for every route, which made asserting it a tautology.
`_metadata_scope()` now returns `family_default` for the six static native
placeholder routes — whose inputs/outputs/side_effects really are a shared
family default — and `page_specific` for the other 36. `purpose` stays per-page
in both cases.

Tests enforce the claim is *earned*, not merely present:
`test_metadata_scope_claim_is_earned` recomputes the shared-triple set from the
data and asserts it is exactly the reviewed placeholder set, and that scope and
sharing are mutually exclusive for every route;
`test_negative_blanket_metadata_scope_would_be_caught` re-derives the same
relation independently of the generator.

Corrections in this revision:

| Page | Was | Now |
|---|---|---|
| `custom/data-qc/field-maps/visual-check` | `none; read-only` | **writes a QC decision to the QC database** — the page has a `💾 Save` button that calls `set_qc_status` + `save_qc_database` |
| `custom/fmri-analysis/preprocessing/xcp-d-qc-reports` | `none; read-only` | approves the post-XCP-D QC gate, downloads XCP-D outputs from the cluster, downloads QC report HTML (all via `utils/xcpd_qc.py`) |
| `custom/fmri-analysis/preprocessing/xcp-d-pipeline` | no download | downloads XCP-D outputs and QC reports; stops and cancels pipeline jobs |
| `native:matrix_demo` | `none; renders only` | downloads the rendered visualisation to the browser |
| `native:Group_Statistics` | `none; renders only` | downloads the cluster table and report to the browser |
| `custom/data-ingest/dashboard` | 3 side effects | adds restoring expected sessions, accepting documented deviations, retrying and cancelling ingest jobs |

Tests enforce:

* `test_page_purpose_is_not_a_label_echo` — purpose is a sentence (ends with a
  full stop, at least four words), is never the label join or the leaf label,
  and is never a substring of the label join. The previous version ended in
  `or page["purpose"] != joined`, which made the third assertion a tautology.
* `test_page_metadata_is_page_specific_not_blanket` — no two **non-placeholder**
  pages share an identical inputs/outputs/side_effects triple. The six static
  native placeholder pages legitimately share `none; placeholder` /
  `none; no controls`; their purposes remain distinct.
* `test_no_blanket_bids_write_claim_for_every_ingest_page` — exactly one ingest
  page may mention the BIDS tree. The previous version ended in
  `or page["id"] in {...}`, which made the assertion vacuous.
* `test_read_only_pages_declare_no_side_effects` and
  `test_no_page_outside_the_reviewed_set_claims_read_only` — a page may claim
  read-only only if it is in the reviewed set.
* `test_field_maps_visual_check_saves_qc_status` and
  `test_preprocessing_pages_declare_download_side_effects`.

## Negative tests

`tests/test_ui_help_registries.py` proves the gates actually fail:

| Scenario | Expected failure |
|---|---|
| New uncovered control | `uncovered actionable control` |
| New unregistered high-risk control | `unregistered high-risk control` |
| Extra exception | `stale actionable_control_help exception` |
| Exception increase, limits unchanged | `ratchet mismatch for <family>` |
| Unauthorised limit increase | `unauthorised ratchet limit change for <family>` |
| Limit + counts raised in lockstep | `unauthorised ratchet limit change` + `ratchet baseline digest` |
| Ratchet history entry without a reason | `ratchet history revision N has no reason` |
| Latest history digest ≠ baseline digest | `latest ratchet history digest does not match` |
| Latest history counts ≠ baseline current | `latest ratchet history entry does not match` |
| Missing attribution note | `ratchet baseline is missing the attribution note` |
| `--write` without `--reviewer` | exit 2 |
| `--write` increase without a reason | exit 2, nothing written |
| `--write` with a boilerplate reason | exit 2, nothing written |
| Moved / changed anchor | `uncovered actionable control` + `stale … exception` |
| Unexplained widget receiver | `unexplained Streamlit widget receiver` |
| `KEY_RULES` edited | `stale canonical_help_key` + `committed key_rules` |
| `RISK_PATTERNS` edited | `committed classification_rules` |
| Committed canonical key changed | `stale canonical_help_key` |
| Committed risk families changed | `stale risk families` |
| Context annotation targets a renamed function | `context annotation targets a missing function` |
| Reviewed exclusion widget count drift | `re-review the exclusion` |
| Unregistered privacy finding | `unregistered privacy finding` |
| Stale privacy exception | `stale privacy exception` |

## A3 privacy integration

* `script/scan_user_facing_strings.py` scans **47** canonical sources: 34 custom
  + **8 native** + 2 shared renderers + the **5 A3 shared helper modules**.
  A2 omitted native pages. The A2 owner extended the scanner to read
  `shared_helpers` from this stage's `page_registry.json`; A3 did not edit the
  scanner, and `page_registry.json` must therefore keep a non-empty
  `shared_helpers` list or the scanner fails closed.
* The five helper modules contributed **no** additional user-facing-string
  findings, so the registered `privacy` count is unchanged at 4.
* It **fails closed**: a syntax error, read error, undecodable source or a
  missing canonical source raises `ScanError` and exits non-zero.
* `--gate` fails any finding not exactly registered as a `privacy` exception,
  and fails stale or extra privacy exceptions.
* `neuconn_app/utils/ui_help.py`, every file under `neuconn_app/config/ui_help/`
  and `script/ui_help_registry.py` are included in the A2/A3 source privacy gate.

### Remaining registered privacy findings (4 — unchanged)

All are **production page sources**; A3 must not edit production text.

| Source | Line | Rule |
|---|---|---|
| `neuconn_app/pages_fmri/preprocessing/01_hpc_submit.py` | 1718 | `absolute_user_path` |
| `neuconn_app/pages_ingest/02_review_commit.py` | 385 | `real_subject_id` |
| `neuconn_app/pages_ingest/04_participants.py` | 316 | `real_subject_id` |
| `neuconn_app/pages_ingest/04_participants.py` | 326 | `real_subject_id` |

Native pages contributed **no** additional privacy findings.

### What the detail hash does and does not do

Privacy exception anchors store `detail_sha256` (the first 32 hex characters of
the SHA-256 of the raw detail) rather than the raw detail, because the detail
can contain the offending value and the registry itself must stay
privacy-clean.

**This is an exact matching anchor, not disclosure protection.** The detail is
short and low-entropy — a BIDS subject id drawn from the study's small numeric
range has only a few dozen candidates, and a path fragment a handful. Anyone
holding `exception_registry.json` can therefore brute-force the original detail
by hashing candidates and comparing. The hash exists so that the *anchor* stays
exact and stable without the registry printing the value; it does **not** make
the value secret.

The privacy gates are unchanged and are not weakened: `privacy_scan.py --gate`
and `scan_user_facing_strings.py --gate` still fail any unregistered finding.
`test_privacy_exception_anchors_store_no_raw_detail` asserts the registry
stores no raw detail while the gate keeps passing.

## CI

`.github/workflows/playwright.yml` runs, in order: version pinning, Chromium
install, headless/1920×1080 assertion, the extended source privacy gate, the
user-facing string `--gate`, `ui_help_registry.py --check`, the A3 static tests,
and only then the synthetic Playwright lane. The A2 artifact gate and upload
condition are unchanged.

## Remaining uncertainty

* Risk classification is keyword-based, so it errs toward **inclusion**. Some
  registered controls are arguably lower risk than their family suggests (for
  example the three cleanup-scope checkboxes and the confirmation selectors).
  They are registered rather than excepted, which is the safe direction, but
  family assignment may need narrowing during Track C.
* `admin.apply_settings` covers heterogeneous controls (path/SLURM settings,
  connectivity and study-design sections). Correct family, coarse key; Track C
  may want finer canonical keys.
* Multi-family membership is allowed, so the per-family counts (74/39/34/28) sum
  to more than the 161 distinct actions.
* `CONTEXT_ANNOTATIONS` are reviewed assertions about origin. They are pinned by
  exact `(source, function, label)` and fail the check when they drift, but they
  are not derived from the code — a refactor that keeps the function name and
  label while changing what the control does would not be detected. Track C
  should re-review them when the download tabs change.
* The A2 user-facing-string scanner reads this stage's `shared_helpers` list, so
  A3 and A2 are now coupled through `page_registry.json`: removing or renaming
  `shared_helpers` would make `scan_user_facing_strings.py` fail closed. A3 owns
  the list; A2 owns the scanner.
* `tests/test_scan_user_facing_strings.py::test_report_covers_a1_canonical_sources`
  currently fails because it still asserts `canonical_sources` equals the 42 A1
  sources while the scanner now returns 47 (A1 + A3 helpers). Both the scanner
  and that test are A2-owned and in flight; A3 did not touch either and did not
  cause the mismatch.
* `page_documentation` and `high_risk_documentation` families are empty by
  design; if Track C finds an unavoidable gap, it must be registered exactly.
