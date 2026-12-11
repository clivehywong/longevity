# Settings help rollout — content review packet

**Date:** 2026-12-08
**Scope:** Track B Settings only — exactly
`neuconn_app/pages_settings/settings_page.py`. No Antigravity, QSIRecon, other
families, staging, commit, reset or clean operations.

> RA signoff: **APPROVED** — Clive, 2026-12-09.
> Admin signoff: **APPROVED** — Clive, 2026-12-09.
> `builder-reviewer` independent technical review: **APPROVED** — no remaining findings.
>
> RA and admin approvals were supplied by Clive in the project conversation on
> 2026-12-09 and are recorded here with the independent technical review.

## Baseline and final counts

| Metric | Baseline | After B1 |
|---|---|---|
| In-scope controls | 136 | **136** |
| In-scope high-risk | 26 | **26** |
| In-scope `actionable_control_help` exceptions | 136 | **72** |
| In-scope `canonical_text` exceptions | 38 | **0** |
| In-scope `privacy` exceptions | 0 | **0** |
| High-risk actions (global) | 162 | **162** |

Global registry state after B1:

| Family | Before | After |
|---|---|---|
| `actionable_control_help` | 268 | **204** |
| `canonical_text` | 53 | **15** |
| `high_risk_documentation` | 0 | 0 |
| `page_documentation` | 0 | 0 |
| `privacy` | 0 | 0 |
| **Total** | **321** | **219** |
| Ratchet baseline revision | 11 | **12** |

Every family decreased or stayed flat; nothing increased. The regeneration used
an explicit `--reviewer builder-reviewer` and a specific `--ratchet-reason`.

## Per-section mappings

All 26 high-risk controls received the exact canonical key registered for them
plus an unconditional preceding
`st.caption(ui_help.inline_guidance("<key>"))`. All 11 distinct high-risk keys
are covered by an unconditionally visible caption; no caption sits inside a
click-only block.

| Section | Control | Canonical key |
|---|---|---|
| Global | `Save Configuration` | `admin.save_configuration_file` |
| Global | `Reset to Defaults` | `admin.reset_configuration_to_defaults` |
| Project | `Apply Project Settings` | `admin.apply_section_settings` |
| Paths | `Apply Path Settings` | `admin.apply_section_settings` |
| HPC / Connection | `Apply Connection Settings` | `admin.apply_section_settings` |
| HPC / Remote Paths | `Apply Remote Paths` | `admin.apply_section_settings` |
| HPC / SLURM | `Apply SLURM Settings` | `admin.apply_section_settings` |
| HPC / SLURM | `Apply XCP-D Overrides` | `admin.apply_section_settings` |
| Software | `Apply Local Image Paths` | `admin.apply_section_settings` |
| Software | `Apply HPC Image Paths` | `admin.apply_section_settings` |
| Analysis | `Apply fMRIPrep Settings` | `admin.apply_section_settings` |
| Analysis | `Apply  XCP-D Settings` | `admin.apply_section_settings` |
| Analysis | `Apply Connectivity Settings` | `admin.apply_section_settings` |
| Analysis | `Apply Group Analysis Settings` | `admin.apply_section_settings` |
| Analysis | `Apply External Tool Settings` | `admin.apply_section_settings` |
| Analysis | `Apply EC Method Settings` | `admin.apply_section_settings` |
| Analysis | `Apply Study Design Settings` | `admin.apply_section_settings` |
| ROI | `Save ROI` | `admin.save_roi_definition` |
| ROI | `Delete ROI` | `admin.delete_roi_definition` |
| ROI | `Add ROI` | `admin.add_roi_definition` |
| ROI | `Export roi_config.json` | `side_effect.download_to_local` |
| QC Profiles | `Update Profile` | `admin.update_qc_profile` |
| QC Profiles | `Delete Profile` | `admin.delete_qc_profile` |
| QC Profiles | `Add Profile` | `admin.add_qc_profile` |
| Import/Export | `Download YAML` | `side_effect.download_to_local` |
| Import/Export | `Apply Uploaded Configuration` | `admin.apply_uploaded_configuration` |

## Why the generic `admin.apply_settings` mapping was replaced

Requirement 2 asked for section-specific keys where the generic mapping would be
misleading. The committed `admin.apply_settings` entry says:

> consequence — "The configuration file on disk is rewritten with the edited
> values and takes effect on the next run."
> recovery — "Re-enter the previous values and apply again, **or restore the
> configuration backup**."

Neither half is true for 16 of the 17 controls that used it:

* **15 section `Apply …` buttons** only mutate the in-memory `config` dict and
  set `changes = True`. Nothing reaches disk until `Save Configuration`.
* **`Apply Uploaded Configuration`** only replaces
  `st.session_state.settings_config` and reruns.
* **`Reset to Defaults`** only replaces the in-memory config from
  `default_config.yaml`; the old `admin.reset_defaults` text also claimed "in
  this section", which is wrong — it resets the whole configuration.

And no backup exists anywhere on this page: `utils.config.save_config` opens the
YAML for writing directly, and `utils.roi_config.save_roi_config` does the same
for the ROI JSON. The generic recovery text invented a backup.

### The refined keys and what they actually say

| Key | Controls | On-disk write? | Recovery names |
|---|---|---|---|
| `admin.apply_section_settings` | 15 | no | "Edit the values and apply again, or use Reset to Defaults to discard the session changes." |
| `admin.save_configuration_file` | 1 | **yes** | "Re-enter the previous values and save again. Use **Download YAML** to keep a copy you can restore from." |
| `admin.reset_configuration_to_defaults` | 1 | no | "Re-enter the previous values, or reload the page to discard the reset." |
| `admin.apply_uploaded_configuration` | 1 | no | "Upload the previous configuration again, or reload the page to discard the change." |
| `admin.save_roi_definition` | 1 | **yes** | "Re-enter the previous definition and save again. Use **Export roi_config.json** to keep a copy you can restore from." |
| `admin.add_roi_definition` | 1 | **yes** | "Delete the added ROI to remove it, or use Export roi_config.json …" |
| `admin.delete_roi_definition` | 1 | **yes** | "Add the ROI again with the same definition, or use Export roi_config.json …" |
| `admin.update_qc_profile` | 1 | no | "Edit the values and update again, or use Reset to Defaults …" |
| `admin.add_qc_profile` | 1 | no | "Delete the added profile to remove it." |
| `admin.delete_qc_profile` | 1 | no | "Add the profile again with the same values." |

Every on-disk key states the overwrite and that **no backup copy is created**,
and every recovery names only controls that really exist on this page
(`Download YAML`, `Export roi_config.json`, or a re-entry action). Every
in-memory key states that nothing is written to disk until `Save Configuration`
is used.

The ROI/profile distinction is real, not cosmetic: `Save ROI` / `Delete ROI` /
`Add ROI` call `save_roi_config(...)` immediately, whereas `Update Profile` /
`Delete Profile` / `Add Profile` only mutate `config['group_analysis']['qc_profiles']`.

### KEY_RULES were updated so the registry registers the accurate keys

The registry derives `canonical_help_key` from `KEY_RULES`, so refining the
attached key alone would have left the committed registry still demanding the
generic key. Ten anchored rules were added ahead of the generic admin rules.
Every one is anchored on the exact control label, and a static test proves that
**no label matched by a refined rule occurs outside `settings_page.py`** — the
only other family control that previously used a definition key,
`➕ Add NIfTI ROI` in `02_submit_seed_connectivity.py`, still resolves to
`admin.save_definition` and is pinned by a test.

## All 38 noncanonical inline help strings replaced

Discovery now finds **zero** controls in scope with a literal `help_text`.

| Canonical key | Controls |
|---|---|
| `control.set_config_option` (new) | 22 |
| `control.enter_number` | 10 |
| `control.enter_path` | 3 |
| `control.select_input_files` | 1 |
| **Total** | **38** (2 overlap with high-risk keys is not the case; all 38 are ordinary) |

`control.set_config_option` was added because the settings-form fields behave
identically — they hold a value until the section is applied and write nothing
to disk — which no existing key described. Its consequence says so explicitly.

## Synthetic examples

Two in-scope help strings carried hardcoded cluster examples:
`hpclogin1.eduhk.hk` and port `2222` in an `ssh -p 2222 localhost` snippet. Both
help strings were replaced by canonical tooltips, so the hardcoded host, account
and tunnel port are gone. `script/privacy_scan.py` reports **0 findings** on
`neuconn_app/pages_settings`, and a static test asserts the strings no longer
appear. No concrete project configuration file was changed; concrete values
remain only in `longevity_config.yaml`.

## Page documentation

`settings_page.py` gained a collapsed `st.expander("About this page")` containing
`st.caption(ui_help.resolve_documentation("page.settings"))` and a
`from utils import ui_help` import. No tooltip Markdown links and no redesign.

## Actual browser evidence

`tests/e2e/test_b1_settings_help.py` — **3 tests, all passing**, real app,
isolated synthetic HOME/XDG/config/data/auth roots, dynamic port, headless
Chromium at 1920x1080. No HPC connection, no credentials, no real project data.
The Settings page reads and writes `~/neuconn_projects/longevity.yaml` and the
ROI file it points at, so every path used is inside the isolated HOME. The
`Test Connection` control was never clicked.

| Area | Test | Evidence |
|---|---|---|
| Config save | `test_config_save_and_import_controls_show_guidance` | real **Save Configuration** control reached with guidance; **clicked**, and the test asserts the isolated config file was written and contains the synthetic `group_analysis` block — a real on-disk write |
| Config reset | same | real **Reset to Defaults** control reached with guidance |
| Section apply | same | real **Apply Project Settings** control reached with guidance |
| Config import | same | a synthetic YAML is uploaded through the real file uploader; the real **Apply Uploaded Configuration** control then renders with its guidance |
| ROI | `test_roi_and_profile_controls_show_guidance` | the per-ROI expander is opened; real **Save ROI**, **Delete ROI**, **Add ROI** and **Export roi_config.json** controls reached with guidance; **Save ROI** is clicked and the test asserts `ROI saved` plus the ROI id still present in the isolated ROI file |
| QC profiles | same | the per-profile expander is opened; real **Update Profile**, **Delete Profile** and **Add Profile** controls reached with guidance |
| Page docs | first test | the `About this page` expander is opened and the exact `page.settings` documentation text is asserted visible |
| Authorization | `test_settings_page_is_administrator_only` | an RA session is not offered the Settings category at all |

### Blocker: no disabled high-risk control exists in this source

Requirement 6 asked for at least one **disabled** high-risk control showing its
guidance before enablement. `settings_page.py` contains exactly one
`disabled=` predicate in the whole file — `st.text_input(label,
value=paths.get(key, ''), disabled=True)` for the read-only derived-path fields
in the Paths form — and that widget is **ordinary**, has no help at all, and is
not high-risk. None of the 26 high-risk controls carries a `disabled=`
predicate.

Producing that evidence would require adding a `disabled=` predicate to a
high-risk control, which is a behaviour change and was deliberately not made.
The evidence above is the strongest that exists without one, and the
authorization-gate test documents the real gate that does apply. **Reviewer
decision needed.**

## Stage B2 — the remaining 72 ordinary controls (family closed)

B2 attached an accurate, label/action-specific canonical key to every remaining
in-scope ordinary control. All 72 are help-capable widgets, so each uses a direct
`help=ui_help.resolve_tooltip("<key>")` call; the narrow caption fallback was not
needed and no filler text was used.

| Metric | After B1 | **After B2** |
|---|---|---|
| Settings controls | 136 | **136** |
| Settings high-risk | 26 | **26** |
| Settings `actionable_control_help` exceptions | 72 | **0** |
| Settings `canonical_text` exceptions | 0 | **0** |
| Settings `privacy` exceptions | 0 | **0** |
| Global exceptions | 204 / 15 / 0 = 219 | **132 / 15 / 0 = 147** |
| High-risk actions (global) | 162 | **162** |
| Ratchet baseline revision | 12 | **13** |
| Canonical keys | 111 | **112** |

### All 72 ordinary mappings, by section

| Section | Controls | Canonical key(s) |
|---|---|---|
| Paths — read-only derived paths | 1 | `control.display_derived_path` (new) |
| HPC — connection test | 1 | `side_effect.test_remote_connection` |
| HPC — remote paths | 1 | `control.enter_path` |
| Software — local / HPC image paths | 2 | `control.enter_path` |
| Analysis — XCP-D pipeline fields | 13 | `control.enter_number` ×8, `control.set_config_option` ×5 |
| Analysis — external tool executables | 5 | `control.enter_path` |
| Analysis — EC methods | 6 | `control.set_config_option` ×5, `control.enter_number` ×1 |
| Analysis — study design | 5 | `control.set_config_option` |
| ROI — edit form | 12 | `control.set_config_option` ×7, `control.enter_number` ×4, `control.enter_path` ×1 |
| ROI — add form | 12 | `control.set_config_option` ×7, `control.enter_number` ×4, `control.enter_path` ×1 |
| ROI — import | 1 | `control.select_input_files` |
| QC Profiles — edit form | 7 | `control.set_config_option` ×4, `control.enter_number` ×3 |
| QC Profiles — add form | 5 | `control.set_config_option` ×2, `control.enter_number` ×3 |
| **Total** | **72** | |

Aggregate by key: `control.set_config_option` **36**, `control.enter_number`
**23**, `control.enter_path` **10**, `control.select_input_files` **1**,
`control.display_derived_path` **1**, `side_effect.test_remote_connection` **1**.

### One new canonical entry

`control.display_derived_path` was added because the Paths form renders a
**disabled, read-only** `st.text_input` for every path derived from the project
root. `control.enter_path` ("Sets the file or directory path this option uses")
would have been wrong: the field cannot be edited and changes only when the
project root changes. The new key says exactly that, and states that nothing is
written and no path is changed.

### B2 did not disturb the high-risk work

All 26 high-risk controls still carry their exact registered key and their
unconditionally visible preceding caption. A static test asserts both, and
another asserts that none of the four generic keys
(`admin.apply_settings`, `admin.save_definition`, `admin.delete_definition`,
`admin.reset_defaults`) reappeared, and that every on-disk key still states "no
backup copy is created" while every in-memory key still states nothing is
written to disk.

## Checks run

```bash
python -m pytest tests/test_b1_settings_help.py -q
python -m pytest tests/e2e/test_b1_settings_help.py -q
python -m pytest tests/test_ui_help_registries.py tests/test_privacy_scan.py \
  tests/test_scan_user_facing_strings.py tests/test_ui_page_inventory.py \
  tests/test_a4_static.py tests/test_b1_ingest_help.py \
  tests/test_b1_connectivity_qc_help.py tests/test_b1_fmri_hpc_help.py \
  tests/test_b1_settings_help.py -q
python script/ui_help_registry.py --check
python script/scan_user_facing_strings.py --gate
python script/generate_ui_page_inventory.py --check
python script/privacy_scan.py --scan-ports --gate --paths <CI source paths>
python script/privacy_scan.py --gate --paths docs/test-results/python-e2e-2026-12-08
```

Static evidence in `tests/test_b1_settings_help.py` (33 tests):

* exactly 26 in-scope high-risk entries in the committed registry;
* every one carries its exact registered canonical `help=` key;
* every high-risk key has an unconditionally visible inline guidance caption,
  and every high-risk control has an immediately preceding caption carrying its
  own key (checked with the registry's own `_preceding_guidance_key`);
* the source carries `page.settings` and no other page-documentation key, and
  imports `ui_help`;
* zero controls in scope keep a literal `help_text`, and the control count is
  still 136;
* no real-range IDs, no absolute user paths, no hardcoded cluster host or tunnel
  port, and zero flagged privacy findings in scope;
* no high-risk control still uses the generic `admin.apply_settings`,
  `admin.save_definition`, `admin.delete_definition` or `admin.reset_defaults`;
* all 11 refined keys exist and are accurate; on-disk keys state the overwrite
  and that no backup is created; in-memory keys state nothing is written to
  disk; every recovery names only a control that really exists;
* the refined `KEY_RULES` do not leak into any other family, and the seed
  page's `➕ Add NIfTI ROI` still resolves to `admin.save_definition`;
* negative tests for missing help, wrong key, guidance hidden inside a
  click-only block, guidance visible before the control, and for the specific
  ways the generic keys would have misdescribed this page;
* **B2: zero Settings exceptions remain, in every family**;
* **B2: all 136 Settings controls carry a real canonical key**;
* **B2: all 72 closed ordinary controls carry their exact expected key**,
  matched by widget + label + key so a line shift cannot re-map one;
* **B2: the new `control.display_derived_path` key states read-only, nothing
  written, and that the project root drives it**;
* **B2: the 26 high-risk controls and their captions are undisturbed, and no
  generic definition/apply/reset key reappeared**;
* **B2: path fields use `control.enter_path` and the derived field uses
  `control.display_derived_path`**.

`tests/test_b1_settings_help.py`, `tests/e2e/test_b1_settings_help.py` and
`docs/developer/settings-help-content-review.md` were added to the
`Source privacy gate` path list and the `A3 static tests` step in
`.github/workflows/playwright.yml`. `script/privacy_scan.py` raises
`MissingScanPath` for a nonexistent explicit path, so a missing entry fails the
gate closed rather than silently scanning nothing.

A1 was regenerated because `settings_page.py` is a recorded input whose `sha256`
changed, and it was regenerated **after** the browser lane so the recorded
`docs/developer/ui-native-route-evidence.json` hash matches freshly produced
evidence.

## Reviewer follow-up corrections

The unused `admin.apply_settings` recovery no longer implies that a backup
exists: it now points to previous values or real exports. `control.select_input_files`
now covers both upload and import forms without implying conversion for YAML or
ROI imports. The intermittent ingest timeout is documented in
`docs/developer/ingest-help-content-review.md` with its one-failure/three-clean-run
history and no unsupported root-cause claim.

## Reviewer checklist

- [x] RA signoff — Clive, 2026-12-09 — APPROVED
- [x] Admin signoff — Clive, 2026-12-09 — APPROVED
- [x] `builder-reviewer` independent technical review — APPROVED
- [x] Each caption is accurate for its exact control
- [x] No required caption is hidden behind a click or authorization gate
- [x] No legacy help/caption conflicts with canonical text
- [x] Counts decrease only; no exception added; ratchet reason recorded
- [x] Zero Settings exceptions in every family (B2)
- [x] No generic mapping left where it would be misleading
- [x] Synthetic examples only; no concrete project config file changed
- [ ] Disabled high-risk control evidence — **not producible**, see blocker above
