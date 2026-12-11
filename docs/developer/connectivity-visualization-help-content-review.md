# Connectivity visualization + reviewed shared helpers — help rollout review packet (stage B1)

**Date:** 2026-12-09
**Scope:** Track B connectivity visualization only — the five registered
`neuconn_app/pages_connectivity/` sources plus the four reviewed shared helpers
(`matrix_renderer.py`, `xcpd_qc.py`, `connectivity_viewer.py`,
`group_stats_ui.py`). No Antigravity, QSIRecon, preprocessing, Settings,
ingest/QC or dMRI module was edited; `papaya_wrapper.py` and the unreferenced
dMRI pages were deliberately not touched.

> RA signoff: **APPROVED** — Clive, 2026-12-09.
> Admin signoff: **APPROVED** — Clive, 2026-12-09.
> `builder-reviewer` independent technical review: **APPROVED** — no remaining findings.
>
> RA and admin approvals were supplied by Clive in the project conversation on
> 2026-12-09 and are recorded here with the independent technical review.

## Baseline and final counts

| Metric | Baseline | After B1 |
|---|---|---|
| In-scope controls | 110 | **110** |
| In-scope high-risk | 22 | **22** |
| In-scope `actionable_control_help` exceptions | 110 | **0** (after B2) |
| In-scope `canonical_text` exceptions | 14 | **0** |
| In-scope `privacy` exceptions | 0 | **0** |
| High-risk actions (global) | 162 | **162** |

Global registry state after B1:

| Family | Before | After |
|---|---|---|
| `actionable_control_help` | 132 | **22** |
| `canonical_text` | 15 | **1** |
| `high_risk_documentation` | 0 | 0 |
| `page_documentation` | 0 | 0 |
| `privacy` | 0 | 0 |
| **Total** | **147** | **23** |
| Ratchet baseline revision | 13 | **15** |
| Canonical keys | 112 | **118** |

Every family decreased or stayed flat; nothing increased. The regeneration used
an explicit `--reviewer builder-reviewer` and a specific `--ratchet-reason`.

## Per-source counts

| Source | Controls | High-risk | Ordinary | Remaining exceptions |
|---|---|---|---|---|
| `01_fALFF_ReHo.py` | 8 | 0 | 8 | 6 |
| `02_Seed_Connectivity.py` | 7 | 0 | 7 | 6 |
| `03_Group_Seed_Connectivity.py` | 32 | 2 | 30 | 28 |
| `04_Group_Results_Summary.py` | 30 | 8 | 22 | 14 |
| `network_connectivity.py` | 3 | 0 | 3 | 3 |
| `utils/matrix_renderer.py` | 11 | 4 | 7 | 5 |
| `utils/xcpd_qc.py` | 5 | 5 | 0 | 0 |
| `utils/connectivity_viewer.py` | 3 | 0 | 3 | 2 |
| `utils/group_stats_ui.py` | 11 | 3 | 8 | 5 |
| **Total** | **110** | **22** | **88** | **78** |

## All 22 high-risk mappings

| Source | Control | Canonical key |
|---|---|---|
| `03_Group_Seed_Connectivity.py` | `🔍 Run Cluster Analysis` (seed) | `side_effect.run_local_analysis` |
| `03_Group_Seed_Connectivity.py` | `🔍 Run Cluster Analysis` (ALFF/ReHo) | `side_effect.run_local_analysis` |
| `04_Group_Results_Summary.py` | `▶ Re-run Cluster Analysis` | `side_effect.run_local_analysis` |
| `04_Group_Results_Summary.py` | `✅ Confirm delete` | `destructive.delete_analysis_result` |
| `04_Group_Results_Summary.py` | `🗑️ Delete this analysis` | `destructive.delete_analysis_result` |
| `04_Group_Results_Summary.py` | `🔍 Generate missing (N selected)` | `side_effect.run_local_analysis` |
| `04_Group_Results_Summary.py` | `🔄 Regenerate all (N selected)` | `side_effect.regenerate_analysis_results` |
| `04_Group_Results_Summary.py` | `⬇️ Download Report` | `side_effect.download_to_local` |
| `04_Group_Results_Summary.py` | `✅ Confirm delete all selected` | `destructive.delete_analysis_result` |
| `04_Group_Results_Summary.py` | `🗑️ Delete N selected analysis result` | `destructive.delete_analysis_result` |
| `utils/group_stats_ui.py` | `Download Cluster Table (CSV)` | `side_effect.download_to_local` |
| `utils/group_stats_ui.py` | `CSV File` (download) | `side_effect.download_to_local` |
| `utils/group_stats_ui.py` | `Text Report` (download) | `side_effect.download_to_local` |
| `utils/matrix_renderer.py` | `📥 Download Visualization` | `side_effect.download_to_local` |
| `utils/matrix_renderer.py` | `Download PNG` | `side_effect.download_to_local` |
| `utils/matrix_renderer.py` | `Download SVG` | `side_effect.download_to_local` |
| `utils/matrix_renderer.py` | `Download HTML` | `side_effect.download_to_local` |
| `utils/xcpd_qc.py` | `Download FC outputs` | `side_effect.download_from_hpc` |
| `utils/xcpd_qc.py` | `Download FC+GSR outputs` | `side_effect.download_from_hpc` |
| `utils/xcpd_qc.py` | `Download EC outputs` | `side_effect.download_from_hpc` |
| `utils/xcpd_qc.py` | `Approve and Proceed` | `gating.approve_threshold` |
| `utils/xcpd_qc.py` | QC HTML download | `side_effect.download_to_local` |

No undo or recovery control was invented. Deletion, regeneration, cluster
analysis, matrix export, the XCP-D gate and the result-summary exports are
described exactly as they behave.

## Two refined keys and two reviewed annotations

`🔄 Regenerate all` previously resolved to `side_effect.run_local_analysis`,
whose consequence says only "A local analysis runs and writes new derived
outputs" — it does not mention that existing results are **overwritten**, which
is the whole point of that control and the reason it is classified destructive.
A new key was added:

* `side_effect.regenerate_analysis_results` — consequence: "A local analysis runs
  for every selected row and overwrites any existing results for them; no job is
  submitted."; recovery: "Re-run the analysis to produce a clean set of results.
  There is no undo; the previous results are replaced."

Two other new keys were added for ordinary controls:
`control.select_analysis_item` (the Seed and Pipeline result selectors) and
`control.set_display_option` (heatmap colormap and auto-scale).

**Classification evidence had to be preserved.** Both autorun controls derived
their risk families *and* their canonical key only from the inline help string
that requirement 4 removes:

* `🔍 Generate missing ( selected)` — `external_side_effect` and
  `side_effect.run_local_analysis` came from "Run cluster analysis only for rows
  that don't have results yet".
* `🔄 Regenerate all ( selected)` — `destructive` + `external_side_effect` came
  from "Re-run cluster analysis for ALL selected rows, overwriting existing
  results."

Without intervention, removing those strings would have demoted both controls
(22 → 20 high-risk) and re-keyed them to a generic submit fallback. Two reviewed
`CONTEXT_ANNOTATIONS` entries now carry that evidence explicitly, and a test
pins both the families and the keys.

Two anchored `KEY_RULES` were added so the registry registers the refined keys.
They are anchored on the full label shape including the opening parenthesis,
because an unanchored version leaked into the General QC family and re-mapped
`Generate Missing Only` in `00_dataset_overview.py` from
`side_effect.generate_local_derivatives` to `side_effect.run_local_analysis`.
That leak was caught and fixed; a test now pins the General QC control's key.

## Six documented deviations: click-block download controls

Six high-risk `download_button` controls render **only inside the click block of
a generator button**:

| Source | Control | Enclosing generator |
|---|---|---|
| `04_Group_Results_Summary.py` | `⬇️ Download Report` | `📥 Generate HTML Report` |
| `utils/group_stats_ui.py` | `CSV File` | `Download Cluster Table (CSV)` |
| `utils/group_stats_ui.py` | `Text Report` | `Generate Report (TXT)` |
| `utils/matrix_renderer.py` | `Download PNG` / `SVG` / `HTML` | `📥 Download Visualization` |

An immediately preceding caption there would be hidden inside a click-only
block, which requirement 1 forbids. They therefore carry the exact registered
`help=` and **no** adjacent caption. The key `side_effect.download_to_local`
still has unconditionally visible guidance from the outer generator controls in
`group_stats_ui.py` and `matrix_renderer.py`, which are not inside a click block.
A test asserts exactly six click-block controls exist and that each carries its
registered key.

## All 14 noncanonical inline help strings replaced

Discovery now finds **zero** controls in scope with a literal `help_text`.

| Canonical key | Controls |
|---|---|
| `control.navigate_queue` | 2 (`◀` / `▶` subject navigation) |
| `control.select_analysis_item` | 2 (`Seed`, `Pipeline`) |
| `side_effect.run_local_analysis` | 2 (`🔍 Load atlas labels`, `📥 Generate HTML Report`) |
| `control.enter_number` | 1 (`Max clusters with brain overlay`) |
| `control.set_display_option` | 2 (`Heatmap Colormap`, `Auto-scale color range`) |
| `destructive.delete_analysis_result` | 2 (the two delete buttons, high-risk) |
| `side_effect.run_local_analysis` | 1 (`🔍 Generate missing`, high-risk) |
| `side_effect.regenerate_analysis_results` | 1 (`🔄 Regenerate all`, high-risk) |
| **Total** | **14** |

## Page and helper documentation

All five pages gained a collapsed `st.expander("About this page")` containing
`st.caption(ui_help.resolve_documentation("page.analysis"))`. All four helpers
gained `st.expander("About this helper")` containing
`st.caption(ui_help.resolve_documentation("page.shared_helper"))`, placed at the
top of the helper's main render entry point so it never encloses an existing
control. No tooltip Markdown links and no redesign.


## Stage B2 — the remaining 78 ordinary controls (family closed)

B2 attached an accurate, label/action-specific canonical key to every remaining
in-scope ordinary control. 77 are help-capable widgets and use a direct
`help=ui_help.resolve_tooltip("<key>")` call; the single help-incapable
`st.data_editor` in `04_Group_Results_Summary.py` uses the narrow
inline-guidance caption fallback. No filler text was used.

| Source | B2 controls closed | Final in-scope exceptions |
|---|---|---|
| `01_fALFF_ReHo.py` | 6 | 0 |
| `02_Seed_Connectivity.py` | 6 | 0 |
| `03_Group_Seed_Connectivity.py` | 30 | 0 |
| `04_Group_Results_Summary.py` | 19 | 0 |
| `network_connectivity.py` | 3 | 0 |
| `utils/connectivity_viewer.py` | 2 | 0 |
| `utils/group_stats_ui.py` | 8 | 0 |
| `utils/matrix_renderer.py` | 4 | 0 |
| **Total** | **78** | **0** |

### All 78 ordinary mappings, by key

| Canonical key | Controls | Used for |
|---|---|---|
| `control.select_analysis_item` | 21 | Atlas / Network / Measure / Seed / Contrast / Subject / Session / Map type / Result source selectors that choose which analysis result the view shows |
| `control.set_display_option` | 17 | Display-only controls: T-stat threshold and vmax, Z-threshold display min/max, Top N, Top edges, sorting, layout, node labels, export format, and the four group-stats threshold sliders |
| `control.set_analysis_option` | 9 | Options consumed when the cluster analysis runs: corrp-threshold preset, smoothness estimation, tail |
| `control.enter_number` | 16 | Numeric cluster-analysis parameters: corrp / cluster-Z / min-cluster-voxels / Z / FWE-p thresholds |
| `control.filter_list` | 4 | "Show significant only" toggle and the Map type / Contrast / Source multiselect filters |
| `control.rescan` | 3 | The three `🔄 Rescan` / `🔄 Rescan results` buttons |
| `control.cancel` | 2 | The per-card and bulk delete-confirmation cancel buttons |
| `control.set_all_selection` | 2 | `✅ Select all` / `⬜ Deselect all` |
| `control.edit_table` | 1 | The help-incapable results `st.data_editor`, via the narrow caption fallback |
| `side_effect.run_local_analysis` | 1 | `Generate Report (TXT)`, which builds the report locally |
| **Total** | **78** | |

### Two new canonical entries

| Key | Why no existing key fits |
|---|---|
| `control.set_analysis_option` | Cluster-analysis options (smoothness, tail, corrp preset) are consumed when the analysis runs, not by a settings form and not by the view. `control.set_display_option` would claim the view is redrawn, which is false for them. |
| `control.set_all_selection` | `✅ Select all` / `⬜ Deselect all` replace the selection state for **every** listed row. `control.add_selection` and `control.remove_item` are singular and would misdescribe them. |

### B2 did not disturb the high-risk work

All 22 high-risk controls still carry their exact registered key, the six
click-block download controls still carry `help=` only, and both reviewed
annotations plus the two autorun risk families are intact — each asserted by a
test.


## Reviewer wording correction (closeout)

`utils/xcpd_qc.py`'s **Approve and Proceed** control advances the **post-XCP-D
quality-control gate**, not a threshold. It previously carried
`gating.approve_threshold`, whose tooltip reads "Approves the current thresholds
and advances the pipeline gate" and whose consequence says "The gate is marked
approved" — accurate for `Approve Thresholds and Proceed` in
`06_xcpd_pipeline.py`, but wrong for this control.

A dedicated key was added:

| Field | Text |
|---|---|
| `gating.approve_qc_gate` tooltip | "Approves the post-XCP-D quality-control gate." |
| consequence | "The post-XCP-D quality-control gate is marked approved and the subject-level and group-level stages stop warning about it." |
| recovery | "There is no revoke control. Re-running XCP-D invalidates the approval and requires a new quality-control review." |

The word "threshold" does not appear anywhere in the entry, and no revoke or
undo control is invented — the recovery names the real invalidation path
(re-running XCP-D), which the pipeline page already states.

The registry key-selection rule was anchored so the two approvals stay distinct:

```
(r"^approve and proceed$", "gating.approve_qc_gate"),
(r"\bapprove\b", "gating.approve_threshold"),
```

`Approve Thresholds and Proceed` in `06_xcpd_pipeline.py` still resolves to
`gating.approve_threshold` and still carries it as `help=` and as its preceding
caption — asserted by a test. Counts are unchanged: **22 actionable / 1
canonical / 0 privacy = 23**, high-risk **162**, zero in-scope exceptions.

### Semantic tests added

* `test_approve_and_proceed_uses_the_dedicated_qc_gate_key`
* `test_qc_gate_key_never_says_threshold`
* `test_qc_gate_key_invents_no_revoke_control`
* `test_threshold_approval_key_is_untouched_for_the_other_control`
* `test_qc_gate_control_carries_its_own_caption_and_help`
* `test_qc_gate_key_rule_does_not_leak`

## Concurrent ingest repair — resolved

An ingest repair ran concurrently with this family and shifted ingest anchors.
Its sources were **not** edited by this stage; the registry regeneration above
reconciled the shifted anchors automatically, and the committed registries now
match discovery. The workflow's source-privacy path list also grew as part of
that repair, so the exact current list is used and reported below.

## Actual browser evidence

`tests/e2e/test_b1_connectivity_visualization_help.py` runs the **real app** on
an isolated synthetic project: controlled HOME/XDG/config/data/auth roots,
dynamic port, headless Chromium at 1920x1080, synthetic NIfTI results only, no
real imaging data and no HPC jobs. The HPC host points at `127.0.0.1` port `1`
so every remote attempt fails immediately.

Synthetic state written through the project's own conventions: a valid
`participants.tsv`, a synthetic T1w volume, and one synthetic ALFF group result
under
`bids/derivatives/connectivity/fc/group/alff/2x2_mixed/randomise_outputs/`
(`randomise_tstat1.nii.gz` + `randomise_tfce_corrp_tstat1.nii.gz`) so the
Results Summary page has a real row.

| Area | Test | Evidence |
|---|---|---|
| Deletion | `test_group_results_deletion_and_regeneration_shows_guidance` | real **Delete this analysis** reached with guidance; clicked only to open the confirmation panel, then real **Confirm delete** reached with guidance; nothing deleted (asserted) |
| Bulk deletion | same | real **Delete 1 selected analysis result** reached with guidance |
| Regeneration | same | real **Generate missing (1 selected)** and **Regenerate all (1 selected)** reached with their own distinct guidance; never clicked |
| XCP-D gate | `test_xcpd_qc_gate_and_downloads_show_guidance` | real **Approve and Proceed** reached with guidance; never clicked |
| HPC download | same | real **Download FC outputs** reached with guidance; never clicked |
| Page docs | first test | the `About this page` expander is opened and the exact `page.analysis` text is asserted visible |

The XCP-D gate and download controls belong to the reviewed shared helper
`utils/xcpd_qc.py`, which no connectivity route renders. They are reached through
the preprocessing route that imports it. **No preprocessing file was edited.**

Reaching them required explicit synthetic state: a synthetic XCP-D FC QC artifact
(`*_desc-about_bold.html`) so `fc_has_outputs` is true, and a synthetic pipeline
state with an HPC-backed `xcpd_fc` run so the download expander renders. Tab and
expander interactions are driven explicitly, because Streamlit collapses
expanders on every rerun.

## Blockers

### 1. No disabled high-risk control exists in this scope

Requirement 6 asked for at least one **disabled** high-risk action showing its
guidance before enablement. Across all nine sources the only `disabled=`
predicates are:

* `01_fALFF_ReHo.py:268` / `:278` — the `◀` / `▶` subject-navigation buttons,
  which are **ordinary** (`control.navigate_queue`);
* `04_Group_Results_Summary.py` — `st.column_config.CheckboxColumn(disabled=True)`
  and `st.data_editor(disabled=[...])`, which are column configurations on
  ordinary widgets.

**None of the 22 high-risk controls carries a `disabled=` predicate.** Producing
that evidence would require adding a predicate to a high-risk control, which is
a behaviour change and was deliberately not made.

### 2. Seven high-risk controls live in helpers no live route imports

`utils/matrix_renderer.py` (`render_correlation_matrix_streamlit`) and
`utils/group_stats_ui.py` (`render_group_stats_ui` / `render_method_selector` /
`render_export_panel`) have **zero callers anywhere in the repository** — their
only importers were the retired native pages `pages/05_matrix_demo.py` and
`pages/06_📊_Group_Statistics.py`, which were deleted before this stage. The
committed registry already records `imported_by: []` for both.

Consequence: the four `matrix_renderer.py` download controls and the three
`group_stats_ui.py` export controls — including the "matrix export" and
"group-stats export/viewer" evidence the requirement asks for — **cannot be
reached in a browser at all**. They are covered statically only. This is a
pre-existing reachability gap in the app, not something this stage introduced,
and fixing it would mean re-wiring retired pages, which is out of scope.

### 3. The Group Results Viewer cluster-analysis control is not reachable here

The two `🔍 Run Cluster Analysis` controls live in
`03_Group_Seed_Connectivity.py` — one in the Seed FC viewer and one in the
ALFF/ReHo viewer. The ALFF/ReHo viewer raises
`ModuleNotFoundError: No module named 'nilearn'` at render time in this
environment, so that control cannot render. The Seed FC viewer additionally
requires a full synthetic seed-group result tree that this stage does not build.
Both controls are therefore covered **statically only**, and no browser evidence
is claimed for them.

## Checks run

```bash
python -m pytest tests/test_b1_connectivity_visualization_help.py -q
python -m pytest tests/e2e/test_b1_connectivity_visualization_help.py -q
python -m pytest tests/test_ui_help_registries.py tests/test_privacy_scan.py \
  tests/test_scan_user_facing_strings.py tests/test_ui_page_inventory.py \
  tests/test_a4_static.py tests/test_b1_ingest_help.py \
  tests/test_b1_connectivity_qc_help.py tests/test_b1_fmri_hpc_help.py \
  tests/test_b1_settings_help.py \
  tests/test_b1_connectivity_visualization_help.py -q
python script/ui_help_registry.py --check
python script/scan_user_facing_strings.py --gate
python script/generate_ui_page_inventory.py --check
python script/privacy_scan.py --scan-ports --gate --paths <CI source paths>
python script/privacy_scan.py --gate --paths docs/test-results/python-e2e-2026-12-08
```

Static evidence in `tests/test_b1_connectivity_visualization_help.py`
(23 tests):

* exactly 22 in-scope high-risk entries in the committed registry;
* every one carries its exact registered canonical `help=` key;
* every high-risk key has an unconditionally visible inline guidance caption;
* every high-risk control except the six documented click-block download buttons
  has an immediately preceding caption carrying its own key, and exactly six
  click-block controls exist, each carrying its registered key;
* pages use `page.analysis`, helpers use `page.shared_helper`, and none uses the
  other, and all nine import `ui_help`;
* zero controls in scope keep a literal `help_text`, and the control count is
  still 110;
* no real-range IDs, no absolute user paths and zero flagged privacy findings in
  scope;
* `papaya_wrapper.py` carries no page or helper documentation caption from this
  stage;
* the three new canonical entries exist and are accurate; the regenerate key
  states the overwrite and does not invent an undo; the selection and display
  keys state nothing is written;
* the refined key rules do not leak, and `Generate Missing Only` in
  `00_dataset_overview.py` keeps `side_effect.generate_local_derivatives`;
* both reviewed annotations are present and both autorun controls keep their
  risk families;
* negative tests for missing help, wrong key, guidance hidden inside a
  click-only block, guidance visible before the control, and for the way the
  generic run-local-analysis key would hide the overwrite.

`tests/test_b1_connectivity_visualization_help.py`,
`tests/e2e/test_b1_connectivity_visualization_help.py` and
`docs/developer/connectivity-visualization-help-content-review.md` were added to
the `Source privacy gate` path list and the `A3 static tests` step in
`.github/workflows/playwright.yml`. `script/privacy_scan.py` raises
`MissingScanPath` for a nonexistent explicit path, so a missing entry fails the
gate closed rather than silently scanning nothing.

A1 was regenerated because all nine sources are recorded inputs whose `sha256`
changed, and it was regenerated **after** the browser lane so the recorded
`docs/developer/ui-native-route-evidence.json` hash matches freshly produced
evidence.


## Closeout results (actual)

The concurrent ingest repair settled; discovery-scope sources were quiet for
17 minutes before regeneration and stayed quiet through the lane. Registries
and A1 were regenerated with `--reviewer builder-reviewer` and a specific
`--ratchet-reason`, reconciling the settled ingest anchors **without editing any
ingest production file**.

| Check | Result |
|---|---|
| Focused `gating.approve_qc_gate` tests | **5 passed** |
| `tests/test_b1_connectivity_visualization_help.py` | **37 passed** |
| Two previously failing navigation tests (`test_b1_connectivity_qc_help.py`) | **3 passed** |
| Full static suite | **411 passed** |
| **Exact active Python E2E lane** | **113 passed, 2 skipped, 0 failed**, exit `0`, 8m36s |
| A1 pre-lane / post-lane | `OK: canonical payload up to date` (both) |
| Registry pre-lane / post-lane | `REGISTRY CHECK OK` (both) |
| String gate | `GATE OK: 0 finding(s), 0 exact privacy exception(s)` |
| Source privacy gate (exact current workflow list, 51 path entries) | `scanned 83 file(s); 0 finding(s)` |
| Artifact privacy gate | `scanned 65 file(s); 0 finding(s)` |
| Nonexistent explicit scan path | exits `2`, `SCAN FAILED (fail-closed)` |

Final counts:

| Metric | Value |
|---|---|
| Global exceptions | **22 actionable / 1 canonical / 0 privacy = 23** |
| High-risk actions (global) | **162** |
| In-scope controls / high-risk / exceptions | **110 / 22 / 0** |
| Ratchet baseline revision | **15** (no new entry; counts and digest unchanged) |
| Canonical keys | **118** |

The lane's 2 skips are the two established quarantine skips
(`test_ingest_e2e.py::test_ingest_e2e` and
`test_ingest_e2e.py::test_verify_identity_interactive_brain_overlay`).

## Reviewer checklist

- [x] RA signoff — Clive, 2026-12-09 — APPROVED
- [x] Admin signoff — Clive, 2026-12-09 — APPROVED
- [x] `builder-reviewer` independent technical review — APPROVED
- [x] Each caption is accurate for its exact control
- [x] No required caption is hidden behind a click or authorization gate
- [x] No legacy help/caption conflicts with canonical text
- [x] Counts decrease only; no exception added; ratchet reason recorded
- [x] Refined key rules do not leak into another family
- [x] Six click-block download deviations reported, not hidden
- [x] Zero in-scope exceptions in every family (B2)
- [ ] Disabled high-risk control evidence — **not producible**, see blocker 1
- [ ] Matrix / group-stats export browser evidence — **not reachable**, see blocker 2
- [ ] Group Results Viewer cluster-analysis browser evidence — **not reachable**, see blocker 3
