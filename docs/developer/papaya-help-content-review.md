# Papaya help rollout — content review packet

**Date:** 2026-12-09
**Scope:** `neuconn_app/utils/papaya_wrapper.py` only, plus canonical help /
registries / focused tests / docs / CI paths. No Antigravity, QSIRecon, T2w
overlay enablement, T1w/DeepBet changes, other families, staging, commit, reset
or clean operations.

> RA signoff: **APPROVED** — Clive, 2026-12-09.
> Admin signoff: **APPROVED** — Clive, 2026-12-09.
> `builder-reviewer` independent technical review: **APPROVED** — no remaining findings.
>
> RA and admin approvals were supplied by Clive in the project conversation on
> 2026-12-09 and are recorded here with the independent technical review.

## Baseline and final counts

| Metric | Baseline | Final |
|---|---|---|
| In-scope controls | 4 | **4** |
| In-scope high-risk | 0 | **0** |
| In-scope `actionable_control_help` exceptions | 4 | **0** |
| In-scope `canonical_text` / `privacy` exceptions | 0 / 0 | **0 / 0** |
| Global exceptions | 22 / 1 / 0 = 23 | **18 / 1 / 0 = 19** |
| High-risk actions (global) | 162 | **162** |
| Ratchet baseline revision | 15 | **16** |
| Canonical keys | 118 | **122** |

Every family decreased or stayed flat; nothing increased. The regeneration used
an explicit `--reviewer builder-reviewer` and a specific `--ratchet-reason`.

## The four mappings

Four specific canonical keys were added. A single generic display-option key
would have been filler: the four controls affect different things.

| Control | Widget | State key (unchanged) | Canonical key |
|---|---|---|---|
| `Threshold Min` | slider | `{prefix}_ov_min_sl` | `control.set_overlay_threshold_min` |
| `Threshold Max` | slider | `{prefix}_ov_max_sl` | `control.set_overlay_threshold_max` |
| `Opacity` | slider | `{prefix}_ov_alpha_sl` | `control.set_overlay_opacity` |
| `Colormap` | selectbox | `{prefix}_cmap_sel` | `control.set_background_colormap` |

| Key | tooltip | consequence |
|---|---|---|
| `control.set_overlay_threshold_min` | "Sets the lower display threshold of the stat-map overlay." | "The overlay is redrawn hiding values **below** this threshold; nothing is written to disk and no analysis is run." |
| `control.set_overlay_threshold_max` | "Sets the upper display threshold of the stat-map overlay." | "The overlay is redrawn hiding values **above** this threshold; nothing is written to disk and no analysis is run." |
| `control.set_overlay_opacity` | "Sets how strongly the stat-map overlay is blended over the background." | "The overlay is redrawn at the chosen opacity; nothing is written to disk and no analysis is run." |
| `control.set_background_colormap` | "Chooses the colour map used for the background image." | "The background image is redrawn with the chosen colour map; nothing is written to disk and no analysis is run." |

All four share the recovery "Re-enter the previous value to restore it." (or
"Choose the previous value…"), carry a `docs/` caption, and contain no Markdown
links, URLs or doc paths in the tooltip.

Ranges, step values, `format="%.2f"`, session-state keys, callbacks and
rendering order are byte-identical.

## Viewer documentation

A collapsed `st.expander("About this helper")` was added at the top of
`render_papaya_viewer_streamlit`, before the two-column layout, containing:

1. "The threshold, opacity and colormap widgets below are **Streamlit
   controls**: they belong to the app, and their values are held in Streamlit
   session state."
2. "When live controls are enabled, the threshold and opacity sliders are drawn
   **inside the viewer iframe** instead. Those iframe-local values are **not
   held in Streamlit session state** and are **not guaranteed to persist across
   a Streamlit rerun**."
3. "An **outer Streamlit rerun is never evidence of no-reload behaviour** inside
   the iframe; only an observation made inside the iframe itself can show that."

The reviewer-requested `page.shared_helper` link to the developer registry
document was removed from this user-facing expander; the plain-language viewer
guidance remains.

The existing live-controls caption ("Use the controls inside the viewer; they
redraw without reloading.") is preserved unchanged.

## Explicitly not changed

Image loading, windowing, caching, overlay logic, live-control JavaScript,
`PAPAYA_PINNED_COMMIT` (`c371318f9c1447abfc8a3f1a597b15e0dcd8e71a`), asset URLs
and local hashes were **not** modified. T2w overlays were **not** enabled. No
pre-existing wrapper or identity hunk was removed.

## Actual browser evidence

`tests/e2e/test_b1_papaya_help.py` — **2 tests, both passing**, running the
**real** `render_papaya_viewer_streamlit` through
`tests/e2e/a4_papaya_controls_fixture.py` on an isolated synthetic server
(dynamic port, controlled HOME/XDG, headless Chromium at 1920x1080). Tiny
synthetic NIfTI volumes only; every non-local request is intercepted so nothing
reaches the Papaya CDN.

A separate fixture page was created deliberately: the existing
`a4_papaya_fixture.py` uses `live_controls=True`, which does **not** draw the
four Streamlit controls, and adding a second viewer to it would have disturbed
its no-reload sentinel, local-interception and no-escaped-request assertions.

| Area | Test | Evidence |
|---|---|---|
| Canonical viewer documentation | `test_canonical_viewer_documentation_is_rendered` | the `About this helper` expander is opened; the developer registry text is absent; the Streamlit-controls sentence, the "not guaranteed to persist across a Streamlit rerun" sentence and the "outer Streamlit rerun is never evidence of no-reload" sentence are each asserted visible |
| Four control tooltips | `test_four_controls_render_their_canonical_help` | all four controls render; each widget's own `stTooltipHoverTarget` icon is hovered in turn and the **exact canonical tooltip text** is asserted present in the page body |

Streamlit 1.51 does **not** put widget `help=` text in the static DOM — it is
delivered only after hovering the widget's tooltip icon. The test therefore
hovers each control's own icon rather than asserting on `page.content()`.

## Static evidence

`tests/test_b1_papaya_help.py` (17 tests):

* exactly four actionable controls, none high-risk, with the expected labels;
* each carries its exact canonical key;
* all four keys exist, are non-empty, carry a `docs/` caption, have no Markdown
  links / URLs / doc paths in the tooltip, and state that nothing is written to
  disk and no analysis is run;
* the min and max keys describe the correct direction and are distinct;
* zero in-scope exceptions remain;
* the wrapper does not expose the developer registry document, and imports
  `ui_help`;
* the documentation distinguishes Streamlit widgets from iframe-local controls
  and states both rerun limitations;
* the documentation lives in an `st.expander`;
* `PAPAYA_PINNED_COMMIT` is unchanged, the live-controls caption is preserved,
  and the four state keys, ranges, step and format are preserved;
* no real-range IDs, no absolute user paths and zero flagged privacy findings;
* negative tests for missing help, wrong key and a noncanonical help string.

## Checks run

```bash
python -m pytest tests/test_b1_papaya_help.py -q
python -m pytest tests/e2e/test_b1_papaya_help.py -q
python -m pytest tests/test_ui_help_registries.py tests/test_privacy_scan.py \
  tests/test_scan_user_facing_strings.py tests/test_ui_page_inventory.py \
  tests/test_a4_static.py tests/test_b1_ingest_help.py \
  tests/test_b1_connectivity_qc_help.py tests/test_b1_fmri_hpc_help.py \
  tests/test_b1_settings_help.py \
  tests/test_b1_connectivity_visualization_help.py \
  tests/test_b1_papaya_help.py -q
python script/ui_help_registry.py --check
python script/scan_user_facing_strings.py --gate
python script/generate_ui_page_inventory.py --check
python script/privacy_scan.py --scan-ports --gate --paths <CI source paths>
python script/privacy_scan.py --gate --paths docs/test-results/python-e2e-2026-12-08
```

`tests/test_b1_papaya_help.py`, `tests/e2e/test_b1_papaya_help.py`,
`tests/e2e/a4_papaya_controls_fixture.py` and this document were added to the
`Source privacy gate` path list and the `A3 static tests` step in
`.github/workflows/playwright.yml`.

## Reviewer checklist

- [x] RA signoff — Clive, 2026-12-09 — APPROVED
- [x] Admin signoff — Clive, 2026-12-09 — APPROVED
- [x] `builder-reviewer` independent technical review — APPROVED
- [x] Each caption is accurate for its exact control
- [x] No filler text; four specific keys rather than one generic key
- [x] State keys, ranges, callbacks and rendering order unchanged
- [x] Pinned commit, asset URLs, local hashes, live-control JS untouched
- [x] T2w overlays not enabled
- [x] Counts decrease only; ratchet reason recorded
