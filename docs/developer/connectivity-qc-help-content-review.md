# Connectivity submission + General QC help — content review (Track B)

**Scope:** 4 `pages_connectivity_submit` sources + 8 registered `pages_general_qc`
sources. `02_anat_papaya_viewer.py` is unreferenced and deliberately untouched.

> RA signoff: **APPROVED** — Clive, 2026-12-09.
> Admin signoff: **APPROVED** — Clive, 2026-12-09.
> `builder-reviewer` independent technical review: **APPROVED** — no remaining findings.
> RA and admin approvals were supplied by Clive in the project conversation and
> are recorded here with the independent technical review.

## Per-page counts

| Source | High-risk (B1) | Ordinary (B2) |
|---|---|---|
| `02_submit_seed_connectivity.py` | 12 | 29 |
| `04_submit_group_stats.py` | 7 | 36 |
| `03_submit_network_connectivity.py` | 1 | 9 |
| `01_local_measures_coverage.py` | 1 | 1 |
| `00_dataset_overview.py` | 3 | 6 |
| `01_anat_visual_check.py` | 0 | 6 |
| `05_func_visual_check.py` | 0 | 6 |
| `07_fmap_visual_check.py` | 0 | 6 |
| `04_exclusion_manager.py` | 1 | 4 |
| `06_dwi_visual_check.py` | 0 | 3 |
| `08_subject_data.py` | 1 | 3 |
| `03_dimension_table.py` | 1 | 3 |
| **Total** | **27** | **112** |

## What changed

* All **27** high-risk controls: `help=ui_help.resolve_tooltip('<exact registered
  key>')` plus an unconditional preceding
  `st.caption(ui_help.inline_guidance('<key>'))`. Matched by
  source+widget+label/key, never by line. Callbacks, disabled predicates,
  HPC/local behaviour, identity and QC logic preserved.
* All **112** ordinary controls: accurate label/action-specific canonical help.
  No filler text.
* All **11** noncanonical inline help strings replaced with canonical keys.
* About documentation expander on all 12 sources using the correct family key
  (`page.analysis` for connectivity submission, `page.qc` for General QC).
* Real-range example IDs replaced with synthetic `sub-901` / `sub-902`
  (`02_submit_seed_connectivity.py`, `03_submit_network_connectivity.py`,
  `04_exclusion_manager.py` x3, `08_subject_data.py` column help).
* `scan_user_facing_strings.py` extended to extract `st.column_config.*`
  user-facing strings (16 column types) with fail-closed behaviour retained.

### Canonical entries added in this stage (79 -> 86 keys)

`control.enter_path` (B1), then for B2:
`control.add_selection`, `control.remove_item`, `control.enter_number`,
`control.mark_qc_decision`, `control.stop_operation`,
`control.validate_inputs`, `control.track_job`.

## Browser evidence (actual, no skips)

`tests/e2e/test_b1_connectivity_qc_help.py` — 3 tests, all passing, against the
**real production app** on an isolated synthetic project (controlled
HOME/XDG/config/data/auth roots, dynamic port, synthetic BIDS + synthetic QC
database, no real HPC or imaging data):

| Test | Evidence |
|---|---|
| `test_subject_metadata_control_shows_guidance` | Subject Data page renders; `side_effect.update_participants_metadata` guidance present and visible |
| `test_exclusion_control_shows_guidance` | Anatomical -> Mark/Exclude renders from a synthetic failed QC entry; `destructive.move_to_excluded` guidance present and visible |
| `test_submission_disabled_action_shows_guidance` | fMRI Analysis -> Subject-Level -> Submit Network Connectivity renders; `side_effect.submit_hpc_job` guidance present and visible |

Synthetic state created explicitly: `bids/participants.tsv`, one synthetic
`sub-901` anat NIfTI, and `derivatives/qc/qc_status.json` with one `Fail` entry.

## Root causes found and fixed

1. **Non-legacy projects have no "fMRI Analysis" category.** The fixture
   registered the project as `synthetic`; it now registers as `longevity`.
2. **QC modality is a sidebar radio, not a selectbox.** Navigation was rewritten
   to click `[data-testid="stRadio"]` filtered by "Select Category" /
   "Select Modality".
3. **Exclusion needs a failed QC entry.** Added a synthetic
   `derivatives/qc/qc_status.json` with one `Fail` record.
4. **A syntax regression** introduced in the pre-dirty
   `04_exclusion_manager.py` (a trailing comment on `value=True` caused the
   inserted `help=` to land after it) was repaired.
5. **`st.data_editor()` rejects `help=`** on Streamlit 1.51.0
   (`DataEditorMixin.data_editor() got an unexpected keyword argument 'help'`).
   Both in-scope data_editors now use an always-visible inline caption instead;
   help-incapable widgets with a preceding canonical caption count as covered.

## Final checks

```bash
python -m pytest tests/test_b1_connectivity_qc_help.py -q
python -m pytest tests/e2e/test_b1_connectivity_qc_help.py -q
python script/generate_ui_page_inventory.py --check
python script/ui_help_registry.py --check
python script/scan_user_facing_strings.py --gate
```

## Counts

`actionable_control_help` 360 | `canonical_text` 103 |
`high_risk_documentation` 0 | `page_documentation` 0 | `privacy` 1 => **total 464**
| high-risk actions 162 | in-scope exceptions: **0 / 0 / 0**.

## Reviewer checklist

- [x] RA signoff — Clive, 2026-12-09 — APPROVED
- [x] Admin signoff — Clive, 2026-12-09 — APPROVED
- [x] `builder-reviewer` independent technical review — APPROVED
- [ ] Confirm each caption is accurate for its exact control
- [ ] Confirm no caption is hidden behind a click or authorization gate where
      it must remain visible
