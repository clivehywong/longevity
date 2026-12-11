# Graph / network integration — Stage A + Stage B review packet

**Date:** 2026-12-10
**Stage:** A (pure plotting helper, Graph presentation, network inference
import) and B (canonical network group-matrix run paths, submission, workflow
tracking, HPC scan, Matrix Results tab).
**Scope:** `neuconn_app/utils/matrix_renderer.py`,
`neuconn_app/pages_connectivity/network_connectivity.py`,
`neuconn_app/utils/group_matrix_results.py` (new),
`neuconn_app/pages_connectivity/03_Group_Seed_Connectivity.py`,
`neuconn_app/pages_connectivity_submit/04_submit_group_stats.py`,
`neuconn_app/utils/connectivity_workflow.py`, canonical help / registries, and
focused tests / docs / CI paths.

> RA signoff: **PENDING** — not obtained.
> Admin signoff: **PENDING** — not obtained.
> Stage A `builder-reviewer` technical review: **OBTAINED** — the reviewer
> fixes recorded in "Stage A reviewer fixes" below were requested and applied.
> Stage B `builder-reviewer` independent technical review: **PENDING** — an
> independent validator / reviewer follow-up is required.
>
> No human RA or admin approval has been recorded and none is claimed anywhere
> in this packet or in the code.

## Not done, by instruction

No Antigravity, no nilearn installation, no HPC jobs, no new routes, no
`group_stats_ui.py` changes, no QSIRecon, no model pins, no staging / commit /
reset / clean, and no unrelated edits. `PAPAYA_PINNED_COMMIT`, asset URLs and
local hashes were not touched. T2w overlays were not enabled.

## 1. Pure plotting helper refactor

`plot_correlation_heatmap`, `plot_network_graph` and
`plot_network_and_heatmap_side_by_side` now accept, all with backward-compatible
defaults:

| Parameter | Default | Meaning |
|---|---|---|
| `value_label` | `"r"` | Name used in hover text and the colour bar |
| `diverging` | `True` | Anchor the colour scale at zero |
| `color_range` | `None` | Explicit `(vmin, vmax)`; overrides `auto_scale` |
| `edge_mask` | `None` | Boolean mask restricting graph edge candidates |
| `max_edges` | `None` | Keep only the strongest edges |
| `return_report` | `False` | Return `(figure, report)` |

A new pure helper `select_graph_edges(matrix, threshold, edge_mask, max_edges)`
owns the edge-selection rules and returns `(edges, report)`.

### Contract behaviours

* **Asymmetric rejection.** A non-symmetric matrix raises
  `ValueError("Asymmetric matrix cannot be displayed as an undirected graph…")`
  for graph display. The heatmap still accepts it — only the undirected graph
  reading requires symmetry.
* **Diagonal / self-edge exclusion.** The diagonal is never an edge candidate;
  `report["self_edges_excluded"]` records the count. Emitted edges always satisfy
  `i < j`, so no duplicate direction is produced.
* **NaN masking and reporting.** Non-finite values are masked, never drawn, and
  counted in `report["nan_masked"]` with a `warnings.warn`. The heatmap marks
  them `(not finite)` in hover text.
* **Empty / all-NaN.** An all-NaN matrix yields zero edges and a report, not an
  exception. `_resolve_color_range` falls back to `(-1, 1)` when no finite value
  exists, and widens a constant matrix symmetrically rather than collapsing the
  scale. An empty `(0, 0)` matrix returns no edges.
* **Edge cap.** `max_edges` keeps the strongest `|value|` edges with a
  deterministic tie-break on `(i, j)`, restores canonical `(i, j)` ordering for
  stable drawing, and records `report["omitted_by_cap"]`. The omission is
  disclosed in the figure title (`"… omitted by the edge cap"`).
* **Deterministic layout.** Every layout is seeded (`spring` uses `seed=42`) or
  order-determined, so the same matrix and edge set always produce the same
  figure.
* **No raw-r wording for non-correlation matrices.** `value_label` drives hover
  text and the colour-bar title; a Fisher-z matrix shows `Fisher z = …` and a
  group t-statistic matrix shows `t = …`, never `r = …`.
* **Deprecated colormap API removed.** `matplotlib.cm.get_cmap` is replaced by
  `matplotlib.colormaps[...]` in both graph helpers. No `get_cmap` or
  `matplotlib.cm` reference remains.
* **The old substring aggregation helper is not reused.** The new Graph
  presentation calls the page's own atlas-aware `_aggregate_to_networks`;
  `utils.matrix_renderer.aggregate_to_networks` (substring Yeo guess) is not
  imported by the page.

## 2. Network inference import corrected

`network_connectivity.py` imported
`from neuconn_app.utils.seed_catalog import _infer_network` inside a bare
`except Exception` that returned `[None] * len(labels)`. That silently turned an
import failure into the legitimate-looking message "Atlas … has no network
labels — cannot aggregate", hiding a broken dependency.

It now imports `from utils.seed_catalog import _infer_network` with **no
exception handler at all**. `_infer_network` still returns `None` per label for
atlases whose labels genuinely carry no network, and the page reports that state
explicitly — that is the existing fallback semantics, and it is preserved.

Both run modes are tested: `utils.seed_catalog` (app mode, `neuconn_app` on
`sys.path`) and `neuconn_app.utils.seed_catalog` (repo-root mode).

## 3. Optional Graph presentation in the subject Network Viewer

A new `🕸️ Graph presentation` expander renders the already-loaded matrix and
labels. It uses the page's current atlas-aware aggregation for the network
level, and `st.plotly_chart` only — no iframe and no external request.

Four new controls, each with its own canonical key that does not collide with the
existing `Atlas` / `Measure` / `Top edges` keys:

| Control | Widget key | Canonical key |
|---|---|---|
| `Graph level` | `net_graph_level_{PAGE_KEY}_{pipeline}` | `control.select_graph_presentation` |
| `Graph edge threshold` | `net_graph_thr_{PAGE_KEY}_{pipeline}` | `control.set_graph_edge_threshold` |
| `Graph edge cap` | `net_graph_cap_{PAGE_KEY}_{pipeline}` | `control.set_graph_edge_cap` |
| `Graph layout` | `net_graph_layout_{PAGE_KEY}_{pipeline}` | `control.select_graph_layout` |

A caption under the figure discloses drawn / above-threshold / omitted-by-cap /
non-finite-masked / self-edges-excluded counts.

Existing selectors, heatmaps and top-edge behaviour are unchanged, and the
existing widget keys are asserted stable by a test.


## Stage A reviewer fixes

### 1. Measure-aware colour range for the graph

`_graph_color_range(mat, measure)` now supplies an explicit `color_range` to
`plot_network_graph`, matching the heatmap semantics:

| Measure kind | Range |
|---|---|
| Signed correlation (`pearson`, `spearman`, `partial_correlation`) | `(-abs_max, +abs_max)` |
| Unsigned / non-correlation (`plv`, `wpli`, `coherence`, `aec`, `mutual_information`) | `(0, abs_max)` |

`abs_max` is the 99th percentile of the finite absolute values, exactly as the
heatmap uses. This matters because the previous default was a fixed `(-1, 1)`
scale: a Fisher-z or group t-statistic matrix whose values exceed 1 would have
had every value above 1 clamped to the same colour. A data-derived range keeps
them distinct.

A degenerate range — no finite value, or a non-positive maximum — falls back to a
safe positive `1.0` rather than producing an invalid colour scale.

### 2. Threshold slider maximum is data-derived

The `Graph edge threshold` slider's `max_value` now comes from the same range
(`max_value=float(thr_max)`) instead of a fixed `1.0`. Its **default (0.3), min
(0.0), step (0.05) and state key (`net_graph_thr_{PAGE_KEY}_{pipeline}`) are
unchanged**. `thr_max` is floored at the preserved default
(`max(abs_max, 0.3)`) so the control stays valid when the observed range is
narrower than 0.3.

The plotted matrix is now resolved from the selected level **before** the
remaining controls render, because the range depends on it. Column layout and
visual order are unchanged.

### 3. Asymmetric `edge_mask` is rejected

`select_graph_edges` now rejects an asymmetric `edge_mask` in addition to an
asymmetric matrix:

> `edge_mask must be symmetric: an asymmetric mask would select only one
> direction of an undirected edge, so the graph would silently depend on which
> half of the pair happened to be visited first.`

### 4. Non-local request listener in the browser test

The production-browser test now attaches a `page.on("request", …)` listener
that records **any** URL outside `http://127.0.0.1`, `http://localhost`,
`data:`, `blob:` and `about:`, and asserts the list is empty. The previous
iframe-count assertion alone would not have caught an external script,
stylesheet, font or image fetch.

### Focused tests added

Asymmetric-mask rejection (through both `select_graph_edges` and
`plot_network_graph`), symmetric-mask acceptance, values above 1 not collapsing
into one colour, unsigned zero-based range, signed symmetric range, degenerate
safe fallback, data-derived slider maximum, and preservation of the slider's
default / min / step / state key.


## Stage A note: stored threshold clamped to the current range

The graph threshold slider's stored session-state value is now clamped into the
current measure range **before** the widget is created:

```python
thr_key = f"net_graph_thr_{PAGE_KEY}_{pipeline}"
stored = st.session_state.get(thr_key, 0.3)
...
clamped = min(max(stored_value, 0.0), float(thr_max))
if clamped != stored_value:
    st.session_state[thr_key] = clamped
```

Without this, switching from a wide measure range to a narrower one left an
out-of-range value in session state, which Streamlit rejects when the slider is
created. The **default of 0.3 is preserved** when nothing is stored (and when
the stored value is non-numeric or non-finite), and the key, min, step and
default behaviour are unchanged.

Focused tests: `test_stored_threshold_is_clamped_before_the_slider_is_created`,
`test_clamp_preserves_the_default_when_nothing_is_stored`,
`test_clamp_shrinks_a_wide_stored_value_into_a_narrow_range`,
`test_new_widget_keys_are_all_wired_to_a_widget`.

## Final Stage A results (actual)

| Check | Result |
|---|---|
| `tests/test_graph_integration.py` | **52 passed** |
| Pre-existing `neuconn_app/tests/test_matrix_renderer.py` | **22 passed, unmodified** |
| Full static suite | **480 passed** |
| **Exact active Python E2E lane** | **119 collected = 117 passed + 2 skipped, 0 failed**, exit `0`, 9m31s |
| A1 inventory | `OK: canonical payload up to date` |
| Registry | `REGISTRY CHECK OK` |
| String gate | `GATE OK: 0 finding(s), 0 exact privacy exception(s)` |
| Source privacy gate (exact workflow list) | `scanned 90 file(s); 0 finding(s)` |
| Artifact privacy gate | `scanned 74 file(s); 0 finding(s)` |
| Nonexistent explicit scan path | exits `2`, `SCAN FAILED (fail-closed)` |

The 2 skips are the two established quarantine skips
(`test_ingest_e2e.py::test_ingest_e2e` and
`test_ingest_e2e.py::test_verify_identity_interactive_brain_overlay`).

### Counts (unchanged)

| Metric | Value |
|---|---|
| Global exceptions | **16 actionable / 1 canonical / 0 privacy = 17** |
| High-risk actions (global) | **162** |
| Ratchet revision | **17** (unchanged by Stage A) |

**Lane caveat, recorded rather than glossed over.** The 119-item lane above was
started before the threshold clamp was applied, and
`tests/e2e/test_graph_integration.py` passed at 26% — i.e. against the
pre-clamp source. The clamp itself is covered by the four focused static tests
above, not by that lane run. No further lane was run, per instruction.

## Evidence

### Static — `tests/test_graph_integration.py` (48 tests, all passing)

Asymmetric rejection (graph rejects, heatmap accepts), non-square rejection,
diagonal/self-edge exclusion, NaN masking and counting, all-NaN and empty
handling, no-edges-above-threshold warning, edge-cap strongest-first selection,
deterministic tie-break, cap-omission disclosure on the figure, negative cap
rejection, deterministic layout for all three layouts, `value_label` replacing
raw-r wording for Fisher z and t, `diverging` zero-anchor, explicit
`color_range` and its validation, all-NaN colour-range fallback, constant-matrix
widening, `edge_mask` restriction and shape validation, backward-compatible call
signatures, default `value_label == "r"`, no deprecated `get_cmap`, corrected
`utils.seed_catalog` import, no exception handler in `_infer_network_labels`,
both run modes, existing widget-key stability, new keys not colliding, each
graph control carrying its own canonical key, the page using its own aggregation
rather than the substring helper, and `plotly_chart`-only rendering.

### Production browser — `tests/e2e/test_graph_integration.py` (2 tests, passing)

Real app, isolated synthetic project, synthetic relmat TSV and XCP-D discovery
tree only. No real data and no HPC.

| Test | Evidence |
|---|---|
| `test_graph_presentation_renders_with_canonical_help` | the synthetic relmat really loaded (atlas caption present); the `Graph presentation` expander opens; all four new controls render; each control's own tooltip icon is hovered and the **exact canonical tooltip text** is asserted present; a plotly figure exists, **no iframe** was introduced, and **no non-local request of any kind was made** |
| `test_existing_selectors_and_top_edges_are_unchanged` | `Atlas`, `Measure` and `Top edges` still render; the top-edges table still shows `parcel_i`; the `Network aggregation` expander still exists; no non-local request was made |

## Registry state

Regenerated with an explicit `--reviewer builder-reviewer` and a specific
`--ratchet-reason` for the four new controls. Counts are reported in the final
closeout message; the four new controls are covered by attached canonical keys,
so no exception was added.

## Reviewer checklist

- [ ] RA signoff — PENDING
- [ ] Admin signoff — PENDING
- [ ] `builder-reviewer` independent technical review — PENDING
- [x] Asymmetric matrices rejected for graph display
- [x] Diagonal / self-edges excluded and counted
- [x] NaN masked and reported; empty and all-NaN defined
- [x] Edge cap by strongest |value| with deterministic tie-break and disclosure
- [x] No raw-r wording for Fisher-z or group t-statistic matrices
- [x] `matplotlib.cm.get_cmap` replaced by `matplotlib.colormaps`
- [x] Old substring aggregation helper not reused
- [x] Network inference import corrected; import failure no longer swallowed
- [x] Graph presentation uses `st.plotly_chart` only
- [x] New control keys do not collide with existing keys
- [x] Measure-aware colour range; values above 1 do not collapse
- [x] Threshold slider maximum is data-derived; default/min/step/key preserved
- [x] Asymmetric `edge_mask` rejected
- [x] Browser test fails on any non-local request
- [x] Backward-compatible defaults; existing renderer tests still pass


---

# Stage B — canonical network group-matrix runs and Matrix Results

**Date:** 2026-12-10
**Stage:** B of the graph/network integration contract.

## Not done, by instruction

No Antigravity, no nilearn installation or upgrade, no real subject data, no
HPC jobs, no new routes, no `group_stats_ui.py` changes, no QSIRecon, no model
pins, no staging / commit / reset / clean, and no unrelated edits. The Stage A
test file `tests/test_graph_integration.py` and the pre-existing
`neuconn_app/tests/test_matrix_renderer.py` are **unmodified** (`git diff`
empty for both).

## 1. New pure shared utility — `neuconn_app/utils/group_matrix_results.py`

Canonical default run path:

```
derivatives/connectivity/<pipeline>/group/network/atlas-<atlas>/
    measure-<measure>/<contrast>/<method>/
        tstat.tsv               parcel x parcel t-statistic matrix
        pcorr.tsv               corrected p-value matrix (same shape)
        significant_edges.tsv   ALL tested edges: parcel_i, parcel_j, t, p_corr, sig
        components.tsv          [NBS only] component_id, size, p, member_edges
        report.json             method params, N, runtime, RNG seed
        report.html             summary + embedded -log10(p) heatmap
```

* `canonical_run_relpath` / `resolve_run_dir` include **all five** of pipeline,
  atlas, measure, contrast and method, so different combinations are distinct
  and identical parameters intentionally identify the same run.
* `validate_path_component` rejects empty / whitespace-only values, `.` and
  `..` traversal, `/` and `\` separators on every platform, NUL bytes and
  leading/trailing whitespace. It is applied to every component before any
  path is built.
* `discover_runs` walks exactly the canonical depth and records every directory
  holding at least one backend marker file. A missing base directory yields an
  empty list, never an exception, so the page can render an explicit empty
  state.
* `load_run` validates that `tstat.tsv` is square, that its row and column
  labels agree, that `pcorr.tsv` (when present) has the same labels, that
  `significant_edges.tsv` carries `parcel_i, parcel_j, t, p_corr`, and that no
  edge references a parcel absent from the t-statistic matrix. A non-square
  (seed / 1xN) matrix is rejected with an explicit message — **no seed-matrix
  layout is invented**.
* `filter_significant_edges` uses the backend `sig` column with robust boolean
  parsing (real booleans, `0`/`1`, `true`/`false`, `yes`/`no`, `t`/`f`). Only
  when `sig` is **absent** does it fall back to `p_corr <= alpha`. A malformed
  `sig` value raises rather than silently degrading to the alpha comparison.
  **No p-value, FDR, NBS or any correction is recomputed anywhere.**
* `masked_tstat_matrix` masks every non-significant edge to NaN (the diagonal
  is not an edge and is preserved); `tstat_color_range` returns a signed,
  symmetric, zero-anchored range with a safe `(-1, 1)` fallback.

## 2. Submission — `pages_connectivity_submit/04_submit_group_stats.py`

* Network matrix submissions now pass the **canonical run directory** through
  `group_opts['out']`.
* **Custom output roots are honoured and documented, never silently ignored.**
  The minimal interpretation recorded in code and tests is:
  * the legacy default `derivatives/connectivity/group` resolves to the
    canonical `derivatives/connectivity/<pipeline>/group/...`;
  * any other root is treated as a **connectivity base** and resolves to
    `<custom>/<pipeline>/group/...`.
* The resolved directory is shown to the user with an `st.caption`, followed by
  the existing canonical `control.display_derived_path` documentation caption.
  **No new control was added for this.**
* Only the **matrix** contrast choices are restricted to the backend-supported
  `ses-02_minus_ses-01`. Voxel and mixed-design contrast behaviour is unchanged,
  and the voxel `out` semantics remain byte-for-byte equivalent
  (`--out derivatives/connectivity/group/`).
* Seed matrix kind keeps the existing output root: no seed-matrix layout is
  invented.
* No job is submitted by any test — only the "Build command preview" button is
  driven (through `streamlit.testing.v1.AppTest`).

## 3. Workflow tracking — `utils/connectivity_workflow.py`

`ConnectivityWorkflowManager._output_dir` for `group_stats` now honours
`options['out']` (after an explicit `output_dir`) instead of the unrelated
configured `group_level_dir`. With no `out` it still falls back to
`group_level_dir`, and every other analysis type is unchanged.

## 4. HPC scan — `_scan_hpc_group_stats`

* `find` now also matches `tstat.tsv`, `significant_edges.tsv` and
  `report.json` in addition to every pre-existing marker.
* For those matrix TSV/report markers the scan records the **exact run
  directory** (the marker's parent), not the broad `group/network` directory,
  and uses a **unique relative run key**, so several atlas / measure / contrast
  / method runs cannot collapse into one entry. Several markers inside one run
  still deduplicate to exactly one entry.
* Legacy voxel / mixed-design / HDF5 behaviour (`tstat*.nii.gz`,
  `zthresh*.nii.gz`, `randomise_tstat*.nii.gz`, `*connectivity_matrix.h5`,
  `matrix_stats.csv`) is preserved unchanged.
* Parsing was extracted into the pure `_parse_hpc_group_stats_find`, and
  `_scan_hpc_group_stats` accepts an injected `connection`. Tests therefore use
  a fake connection only — **no SSH, no HPC**.
* Because the scan now returns the exact run directory, the existing
  `_download_group_scan_result` retrieves exactly that directory.

## 5. Matrix Results tab — `pages_connectivity/03_Group_Seed_Connectivity.py`

A **third tab** (`🔢 Matrix Results`) was added to the existing authenticated
Group Results Viewer. No `app.py` route change and no `set_page_config`.

* Discovers canonical runs for the selected pipeline and renders an explicit,
  helpful empty state before any output exists.
* One selector (`Matrix run`, canonical key `control.select_analysis_item`)
  chooses among discovered runs. No other control was added.
* Shows `report.json` metadata, the t-statistic matrix with **non-significant
  edges masked**, the significant edge table, and **NBS components only when
  `components.tsv` is present**.
* Filtered-edge CSV export via `st.download_button`, carrying the canonical
  `side_effect.download_to_local` key plus an always-visible
  `inline_guidance` caption (the established convention for browser downloads).
* Plotting uses the existing pure `matrix_renderer.plot_correlation_heatmap`
  with `value_label="t-statistic"` and a signed symmetric colour range, rendered
  with `st.plotly_chart` only — **no iframe and no external request**.
* Incomplete and malformed runs are reported, never raised into the page.
* Nothing is fed into the voxelwise viewers or `group_stats_ui.py`, and no
  p-value / FDR / NBS / correction is recomputed.
* Seed / 1xN matrices are not part of this viewer.

## Stage B results (actual)

| Check | Result |
|---|---|
| `tests/test_group_matrix_results.py` (new) | **63 passed** |
| `tests/test_group_matrix_submission.py` (new) | **19 passed** |
| `tests/test_graph_integration.py` (Stage A, unmodified) | **52 passed** |
| Pre-existing `neuconn_app/tests/test_matrix_renderer.py` (unmodified) | **22 passed** |
| Full static suite (A3 lane + the two new files) | **566 passed, 0 failed** |
| Pre-Stage-B static baseline (same lane, without the new files) | **484 passed, 0 failed** |
| **Exact active Python E2E lane** | **121 collected = 119 passed + 2 skipped, 0 failed**, exit `0`, 10m23s |
| Pre-Stage-B active E2E lane | 119 collected = 117 passed + 2 skipped |
| A1 inventory | `OK: canonical payload up to date` |
| Registry | `REGISTRY CHECK OK` |
| String gate | `GATE OK: 0 finding(s), 0 exact privacy exception(s)` |
| Source privacy gate (exact workflow list) | `scanned 101 file(s); 0 finding(s)` |
| Artifact privacy gate | `scanned 75 file(s); 0 finding(s)` |
| Staged files | **0** |
| `group_stats_ui.py` diff | **none** |

### Counts

| Metric | Before Stage B | After Stage B |
|---|---|---|
| Global exceptions | 16 actionable / 1 canonical / 0 privacy = **17** | **17** (unchanged) |
| High-risk actions (global) | **162** | **163** (+1: the Matrix Results CSV download) |
| Ratchet revision | **17** | **17** (unchanged — no exception was added) |

The one new high-risk control is covered by an attached canonical key
(`side_effect.download_to_local`) and an always-visible inline-guidance caption,
so **no exception and no ratchet change** was required. The new run selector
reuses the existing canonical `control.select_analysis_item` key.

### New controls and their canonical help

| Control | Widget key | Canonical key |
|---|---|---|
| `Matrix run` | `group_seed_matrix_run_{pipeline}` | `control.select_analysis_item` |
| `⬇️ Download significant edges (CSV)` | `group_seed_matrix_csv_{pipeline}` | `side_effect.download_to_local` |

## Evidence

### Static — `tests/test_group_matrix_results.py` (63 tests)

Path uniqueness for every parameter, identical parameters identifying the same
run, legacy-default and custom output-root resolution, traversal / separator /
NUL / whitespace rejection, empty discovery, complete and incomplete run
discovery, distinct runs staying distinct, label mismatch between rows and
columns, `pcorr` label mismatch, non-square rejection, missing `tstat.tsv` and
`significant_edges.tsv`, malformed `report.json`, unknown parcel references,
malformed `sig`, backend-`sig` filtering, alpha fallback only when `sig` is
absent, backend p-values left untouched, robust `sig` parsing, zero significant
edges, optional NBS components, masked t-statistic values, signed symmetric
colour range and safe degenerate fallback, the `t-statistic` label never
claiming a raw correlation, CSV export round-trip, `render()`, the third tab,
no `set_page_config`, `plotly_chart`-only rendering with no iframe, no
statistics recomputation, canonical help on both new controls, and no
`group_stats_ui` involvement.

### Static — `tests/test_group_matrix_submission.py` (19 tests)

Matrix contrast restricted to `ses-02_minus_ses-01` while voxel contrast
options are unchanged; the canonical `--out` path for the default root and for
a custom root; the seed matrix kind keeping its existing root; voxel `out`
semantics unchanged; no job submitted; `options['out']` honoured by
`_output_dir` for `group_stats`, explicit `output_dir` still winning, fallback
to `group_level_dir`, other analysis types unchanged, and a dry-run submission
recording the `out` directory; the scan command including the three new markers
alongside every legacy marker; the exact run directory and unique relative run
key; marker deduplication inside one run; four distinct runs staying distinct;
local mapping of a present run directory; legacy voxel / HDF5 behaviour
preserved; a failed `find` raising; and no connection being opened when one is
injected.

### Production browser — `tests/e2e/test_graph_matrix_results.py` (2 tests)

Real app, isolated synthetic project, two synthetic canonical runs only
(one with `components.tsv`, one without). No real data and no HPC.

| Test | Evidence |
|---|---|
| `test_matrix_results_tab_renders_a_synthetic_canonical_run` | the `Matrix run` selector renders; opening it reveals the second, distinct run; the exact canonical `control.select_analysis_item` tooltip is asserted on hover; `report.json` metadata renders; `Significant edges` and `NBS components` render; a plotly figure exists, **no iframe** was introduced, and **no non-local request of any kind was made** |
| `test_matrix_results_offers_the_filtered_edge_csv_export` | the CSV download button renders with the exact canonical `side_effect.download_to_local` tooltip; switching to the second discovered run keeps a plotly figure and no iframe; no non-local request was made |

## Reviewer checklist (Stage B)

- [ ] RA signoff — PENDING
- [ ] Admin signoff — PENDING
- [ ] `builder-reviewer` independent technical review — PENDING
- [x] Canonical run path includes pipeline / atlas / measure / contrast / method
- [x] Path components validated against traversal and separators
- [x] Custom output roots honoured and tested, never silently ignored
- [x] Only matrix contrast choices restricted; voxel / mixed unchanged
- [x] Workflow tracking honours `options['out']`
- [x] HPC scan records the exact run directory with a unique relative key
- [x] Legacy voxel / mixed / HDF5 scan behaviour preserved
- [x] Non-significant edges masked; backend significance never recomputed
- [x] NBS components shown only when present
- [x] `st.plotly_chart` only; no iframe; no external request
- [x] No new route, no `set_page_config`, no `group_stats_ui.py` change
- [x] Stage A tests and old renderer tests unmodified


---

# Stage B — independent validator findings and resolution

**Date:** 2026-12-10
**Scope:** five reviewer corrections applied after the independent validator
finished. Human RA / admin signoff remain **PENDING**.

> RA signoff: **PENDING** — not obtained.
> Admin signoff: **PENDING** — not obtained.
> Stage B independent validator: **COMPLETED** — the five findings below were
> raised and are resolved.
> Stage B `builder-reviewer` final signoff: **PENDING**.

## 1. MAJOR — custom-root discoverability

**Finding.** The first Stage B implementation resolved a custom generic
"Output root" to `<custom>/<pipeline>/group/network/...` for network matrix
runs. The viewer and the HPC scan only ever look at the canonical location, so
a custom root would have produced an undiscoverable run.

**Resolution (reviewer's minimal canonical option).** For **network** matrix
kind, submission now **always** uses

```
derivatives/connectivity/<pipeline>/group/network/atlas-<atlas>/
measure-<measure>/<contrast>/<method>/
```

beneath the project, regardless of the generic Output root value. The
custom-root resolution API (`resolve_run_dir_for_out_root`,
`connectivity_base_for_out_root`, `is_legacy_default_out_root`,
`normalize_out_root`, `LEGACY_DEFAULT_OUT_ROOT`) was **removed** from
`utils/group_matrix_results.py`, so nothing can bless a custom network root
again. Path-builder validation and uniqueness are unchanged.

The field is **not** silently ignored: the caption now states explicitly that
network matrix outputs always use the canonical location and that the generic
Output root applies to **voxel and seed matrix outputs only**. Voxel and
seed-matrix output semantics are preserved exactly (tests assert the voxel
`--out` and the seed-matrix `--out` are unchanged).

Tests that previously blessed custom network roots were **removed and
replaced** by tests proving canonical submission despite a custom generic root
(both absolute and relative), that the submitted `--out` is exactly what
`discover_runs()` finds, and that discovery is **not** broadened to arbitrary
custom roots.

## 2. Remote scan classification

**Finding.** The three new markers were classified as matrix runs by filename
alone, so a `report.json` under a legacy seed or voxel path could create a
duplicate matrix result.

**Resolution.** `_is_canonical_matrix_run_path` now requires the exact
canonical structure
`.../group/network/atlas-<atlas>/measure-<measure>/<contrast>/<method>/<marker>`
(including non-empty `atlas-` / `measure-` values and the exact depth). A
matrix marker found anywhere else is **skipped entirely** — it creates neither
a duplicate matrix result nor a new legacy entry. Legacy voxel / mixed-design /
HDF5 handling is untouched.

## 3. Alpha fallback

**Finding.** The fallback used `p_corr <= alpha`, while the backend decides
with `p_corr < alpha`; and the caption described the fallback as a "backend
alpha".

**Resolution.** `filter_significant_edges` now uses strict `p_corr < alpha`.
`resolve_report_alpha()` returns `(alpha, source)` where `source` is
`"report_json"` or `"default"`, and the caption reports the **actual numeric
alpha** together with its origin — `"recorded in report.json"` or
`"explicit 0.05 fallback; report.json records no alpha"`. The phrase
"backend alpha" no longer appears anywhere in the page. Boundary tests prove
`p_corr == alpha` is **not** significant.

## 4. Duplicate labels

**Finding.** Duplicate labels were not rejected, so label-to-index mapping
could silently depend on visit order.

**Resolution.** `_read_matrix` rejects duplicate **row** labels and duplicate
**column** labels before any label-to-index mapping is built, naming the
offending labels. Column duplicates are detected from the **raw header**,
because `pandas.read_csv` silently mangles duplicates (`B` becomes `B.1`).
Tests cover both directions, the naming of the offending label, and that the
masked matrix stays symmetric.

## 5. Runtime metadata privacy

**Finding.** The tab dumped the whole `report.json` via `st.json`.

**Resolution.** `public_report_metadata()` applies an explicit **whitelist**
(`REPORT_METADATA_WHITELIST`) of non-path statistical / run parameters. Keys
outside it — including `bids_root`, `group_csv`, `out`, the subject identifier
list, and any key a future backend version starts writing — are dropped. A
whitelisted key is still dropped when its value is not a plain scalar or looks
path-like (leading `/`, `\`, `~`, embedded separator, or a Windows drive
letter). The page renders only this filtered mapping and states that in a
caption. `report.json` itself is never modified on disk.

## Results after the corrections (actual)

| Check | Result |
|---|---|
| `tests/test_group_matrix_results.py` | **85 passed** |
| `tests/test_group_matrix_submission.py` | **25 passed** |
| Focused new static tests (both files) | **110 passed, 0 failed** |
| `tests/test_graph_integration.py` (Stage A, unmodified) | **52 passed** |
| Pre-existing `neuconn_app/tests/test_matrix_renderer.py` (unmodified) | **22 passed** |
| Full A3 static lane (incl. the two new files) | **594 passed, 0 failed** |
| `tests/e2e/test_graph_matrix_results.py` | **2 passed, 0 failed** |
| A1 inventory | `OK: canonical payload up to date` |
| Registry | `REGISTRY CHECK OK` |
| String gate | `GATE OK: 0 finding(s), 0 exact privacy exception(s)` |
| Source privacy gate (exact workflow list) | `scanned 101 file(s); 0 finding(s)` |
| Artifact privacy gate | `scanned 75 file(s); 0 finding(s)` |
| Staged files | **0** |
| `group_stats_ui.py` diff | **none** |

### Counts (unchanged by the corrections)

| Metric | Value |
|---|---|
| Global exceptions | **17** (16 actionable / 1 canonical / 0 privacy) |
| High-risk actions (global) | **163** |
| Actionable controls | **676** |
| Ratchet revision | **17** (unchanged — no exception was added) |

No control was added or removed by the corrections, so the registry, the
exception registry and the ratchet baseline are byte-identical to the
pre-correction Stage B state (only `high_risk_actions.json` differs from HEAD,
because of the earlier Stage B line-anchor changes).

### Not run, by instruction

The **full active Python E2E lane was not rerun** after these corrections; the
validator will run one final full lane. The last full lane (pre-correction)
recorded **121 collected = 119 passed + 2 skipped, 0 failed**, exit `0`, 10m23s.
