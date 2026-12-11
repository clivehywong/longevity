# Guarded nilearn visualisation fallback

**Date:** 2026-12-11
**Scope:** `neuconn_app/pages_connectivity/03_Group_Seed_Connectivity.py`,
`neuconn_app/utils/seed_viz.py`, plus focused static and production-browser
regression tests.

> No human RA or admin signoff has been obtained and none is claimed here.
> An independent validator / reviewer follow-up is still required.

## 1. The defect (reproduced before fixing)

`_render_stat_map_png` and `_render_interactive_viewer_html` imported their
optional visualisation dependencies **before** their rendering `try` blocks, and
`utils/seed_viz.py::make_seed_preview_png` imported its optional dependencies
with no guard at all. A missing dependency therefore escaped as an
`ImportError` instead of returning the existing `None` fallback, which aborted
`_render_viewer` before the page could reach its cluster controls — for both
the Seed FC and the ALFF/ReHo paths.

Reproduced against `HEAD` with a synthetic meta-path import hook
(`tmp/nilearn-visualization-fallback-2026-12-10/repro.py`):

```
imported page OK; _HAS_CLUSTER_UTILS = True
_render_stat_map_png            -> RAISED ImportError No module named 'nilearn' (blocked)
_render_interactive_viewer_html -> RAISED ImportError No module named 'nilearn' (blocked)
make_seed_preview_png           -> RAISED ImportError No module named 'nilearn' (blocked)
cli_token_to_seed_dir_name      -> sphere--46_16_32_r6
```

The new regression suite was also run against the pre-fix sources and restored
byte-for-byte afterwards: **10 failed, 7 passed**. The 7 that passed pre-fix are
exactly the ones that must pass in both states (available-dependency rendering,
cluster-backend availability, the import hook's own sanity check, and the
dependency-free token conversion).

## 2. The fix

* `03_Group_Seed_Connectivity.py::_render_stat_map_png` — the
  `matplotlib` / `matplotlib.pyplot` / `nilearn` imports moved into an explicit
  `try / except ImportError: return None` placed **before** the rendering
  `try`. The rendering `try` and its `plt.close("all")` cleanup are unchanged, and
  because `plt` can only be referenced after the guarded import succeeds, a
  missing pyplot can never raise `UnboundLocalError`.
* `03_Group_Seed_Connectivity.py::_render_interactive_viewer_html` — the
  `nilearn` import moved into the same explicit guard.
* `utils/seed_viz.py::make_seed_preview_png` — the optional imports
  (`nibabel`, `numpy`, `matplotlib`, `matplotlib.pyplot`, `nilearn`,
  `nilearn.datasets`) moved into the same explicit guard returning `None`.
  `cli_token_to_seed_dir_name` is untouched and remains dependency-free.

Deliberately **not** done:

* no blanket `try` around `_render_viewer`;
* no catching of cluster-backend errors;
* `group_cluster_analysis` import failures are still reported by the page's own
  `_HAS_CLUSTER_UTILS` warning and are never presented as a nilearn absence;
* no new user-facing string, control or route — the page keeps its existing
  warnings (`Could not render interactive t-stat map.` /
  `Could not render … map.`);
* `nilearn>=0.13.0` in `neuconn_app/requirements.txt` is unchanged; nothing was
  installed or upgraded.

`04_Group_Results_Summary.py` was **not** modified: its seed-ROI path calls
`make_seed_preview_png` and both of its call sites already handle `None`
(`st.caption("Could not render seed ROI.")` and an omitted `<img>`), so it
degrades through the shared fix.

## 3. Tests

### `tests/test_nilearn_visualization_fallback.py` — 18 static tests

Synthetic, offline, `tmp_path`-only.

| State | Coverage |
|---|---|
| blocked | `_render_stat_map_png` returns `None` when `nilearn` cannot be imported; returns `None` when only `matplotlib.pyplot` is unavailable (proves no `UnboundLocalError`); `_render_interactive_viewer_html` returns `None` for a blocked `nilearn` and for a blocked `nilearn.plotting`; `make_seed_preview_png` returns `None`; token conversion still works with `nilearn`/`nibabel`/`matplotlib`/`pyplot` all blocked |
| blocked, full page (AppTest) | Seed FC and ALFF **and** ReHo all reach and expose `🔍 Run Cluster Analysis`, emit the existing warning, render no image and no iframe, raise no exception, and never invoke the cluster backend |
| available | static helper returns real PNG bytes; interactive helper returns HTML; `make_seed_preview_png` returns PNG bytes for a sphere token **with a socket guard proving no network connection is attempted**; the full Seed FC page renders an image and an iframe with no `Could not render …` warning |
| backend availability | `_HAS_CLUSTER_UTILS is True` and the page's `run_tfce_cluster` / `run_grf_cluster` / `ClusterResult` are the real backend objects **while nilearn is blocked** |
| explicit click | clicking `🔍 Run Cluster Analysis` with a targeted fake calls the fake exactly once with the real keyword arguments — no real analysis runs |
| hook regression | `test_blocked_imports_defeat_a_warm_cached_submodule_attribute` warms the cache itself, then proves `from nilearn import plotting` raises `ImportError`, that the cached parent attribute is **absent**, and that after the context the parent attribute is restored to the **original** module object |

The fake cluster backend is a targeted `monkeypatch` of the two entry-point
functions on the real `utils.group_cluster_analysis` module, installed only to
prevent execution. The module itself is never replaced and the real
`ClusterResult` dataclass is used.

### `tests/e2e/test_nilearn_visualization_fallback.py` — 2 browser tests

Real `neuconn_app/app.py`, isolated synthetic project, tiny synthetic randomise
group results, headless Chromium at 1920×1080, no real data, no HPC, no real
analysis click, and a request listener asserting **no non-local request**.

| Test | Evidence |
|---|---|
| `test_group_results_still_offers_cluster_analysis_with_nilearn_blocked` | `Could not render interactive t-stat map.` is visible **and** `🔍 Run Cluster Analysis` is visible; no `img`, no `iframe`; no non-local request |
| `test_group_results_renders_maps_when_nilearn_is_available` | an `img` and an `iframe` render, the fallback warning is absent, `🔍 Run Cluster Analysis` is present; no non-local request |

**Launch-time blocking, no production test hook.** The blocked server gets an
isolated `nilearn` stub package (whose `__init__.py` raises `ImportError`) first
on `PYTHONPATH`.

**Recorded environment finding.** The shared lane's `isolated_env()` redirects
`HOME`, so *user* site-packages is not on the synthetic server's `sys.path` —
and on this machine `nilearn` is installed there. Without correction, every
synthetic server would have had nilearn unavailable and the "blocked" result
would have been an artefact of the isolated environment rather than of the stub.
Both servers therefore receive the directory that really provides `nilearn` on
`PYTHONPATH` (derived at runtime via `nilearn.__file__`, never hardcoded); the
blocked server additionally receives the stub directory **first**. The stub is
consequently the only difference between the two servers, and the pair of tests
is a controlled comparison.

## 4. Generated files

Regenerated because source anchors required it, and nothing else:

* `neuconn_app/config/ui_help/high_risk_actions.json` — the three high-risk
  controls in `03_Group_Seed_Connectivity.py` moved to new line anchors, so
  their `control_id`s changed. Counts are unchanged.
* `docs/developer/ui-page-inventory.json` — the recorded `sha256` of
  `03_Group_Seed_Connectivity.py` and the payload hash.
  `docs/developer/ui-page-inventory.md` was **not** regenerated (no route or
  count change).

`page_registry.json`, `exception_registry.json` and `ratchet_baseline.json` are
byte-identical to `HEAD`.

## 5. Results

| Check | Result |
|---|---|
| New static suite, against **pre-fix** sources | **10 failed, 8 passed** (working tree restored byte-for-byte) |
| `tests/test_nilearn_visualization_fallback.py` | **18 passed** |
| `tests/e2e/test_nilearn_visualization_fallback.py` | **2 passed** |
| **Expanded** A3 static lane (CI file list, + this file) | **612 passed, 0 failed** (594 baseline + 18) |
| Exact active Python E2E lane (four established ignores) | **123 collected = 121 passed + 2 skipped, 0 failed**, exit `0`, 11m04s (baseline 121 = 119 + 2) |
| A1 inventory | `OK: canonical payload up to date` |
| Registry | `REGISTRY CHECK OK` |
| String gate | `GATE OK: 0 finding(s), 0 exact privacy exception(s)` |
| Source privacy gate (exact workflow list, + this file) | `scanned 102 file(s); 0 finding(s)` |
| Artifact privacy gate | `scanned 78 file(s); 0 finding(s)` (baseline 75; +3 sanitized server logs) |
| New files, scanned explicitly | `scanned 3 file(s); 0 finding(s)` |
| Staged files | **0** |
| `requirements.txt` / `group_cluster_analysis.py` / `app.py` / `group_stats_ui.py` | **unchanged** |

The two E2E skips are the two established named quarantine skips
(`test_ingest_e2e.py::test_ingest_e2e` and
`test_ingest_e2e.py::test_verify_identity_interactive_brain_overlay`).

Counts that must not move and did not: **163** high-risk actions, **17**
exceptions (16 actionable / 1 canonical / 0 privacy), ratchet revision **17**,
676 actionable controls.

### One unrelated lane flake, recorded rather than hidden

A first full lane run reported **1 failed, 120 passed, 2 skipped**: the failure
was `tests/e2e/test_ingest_e2e.py::test_ra_accepts_missing_sequence_for_historical_bids`,
an ingest-dashboard filter-timing assertion that has nothing to do with this
lane and that **passed in isolation**. It also ran *before* this lane's new
module. The lane was re-run in full and came back green
(**121 passed + 2 skipped, 0 failed**). No ingest source was touched here.

## 6. CI packaging — gap closed

`tests/test_nilearn_visualization_fallback.py` is now wired into CI in
`.github/workflows/playwright.yml`, in two places and nowhere else:

* appended to the **"A3 static tests (schemas, coverage, ratchets)"** step, after
  `tests/test_group_matrix_submission.py`;
* appended to the **"Source privacy gate"** `--paths` list, in the same position.

Two lines were added. No other CI behaviour changed: the browser file was **not**
quarantined, the four `--ignore` flags are untouched, and no step, order or
pin was altered.

### Blocker fidelity fix required by that packaging

Wiring the file into the combined lane exposed a real weakness in this suite's
own import hook, not in production code: removing a submodule from `sys.modules`
is not enough to block `from package import submodule`, because the parent
package keeps a cached attribute for it and the import resolves through that
attribute without consulting `sys.meta_path`. An earlier file in the same
session had imported `nilearn.plotting`, so
`test_interactive_helper_returns_none_when_nilearn_submodule_fails` passed in
isolation but returned real HTML in the combined lane (**610 passed, 1 failed**).

`blocked_imports()` now also detaches the cached attribute from the parent
package for the duration and re-attaches it on exit, so the blocker cannot be
defeated by warm state. The suite is strictly stronger afterwards: the pre-fix
reproduction still reports **10 failed, 8 passed**, and the expanded lane is
**612 passed**.

### Dedicated cached-submodule regression test (direct evidence)

`test_blocked_imports_defeat_a_warm_cached_submodule_attribute` pins that
behaviour directly instead of relying on a neighbouring test to warm the cache:

1. it snapshots the exact prior `nilearn*` state, then **warms the cache itself**
   with a real `from nilearn import plotting` and keeps the resulting module
   object as the original identity;
2. inside `blocked_imports("nilearn")` it asserts `importlib.import_module("nilearn")`
   raises `ImportError`, that `from nilearn import plotting` raises `ImportError`
   **despite the warm cache**, that `hasattr(parent, "plotting")` is `False`, and
   that `"nilearn.plotting" not in sys.modules`;
3. after the context it asserts the parent attribute and the `sys.modules` entry
   are restored to the **original module object** (`is`, not merely equal).

Order-independence is verified: the test passes alone, and passes when run ahead
of an available-dependency test.

**A defect this test exposed — in the test's own cleanup, not in
`blocked_imports` or in production code.** The first version of its `finally`
restored prior state by purging every `nilearn*` entry from `sys.modules`. That
broke four later available-path tests with
`ValueError: A colormap named "cold_hot" is already registered`, because
`nilearn.plotting.cm` registers matplotlib colormaps at import time and a purge
followed by a re-import double-registers them. The cleanup now restores
additively — it re-adds anything the blocker removed but never removes modules
the warming import added — while still returning the parent attribute to its
exact prior presence and value. **No assertion was weakened.** The failure path
was verified separately by forcing an assertion error inside the blocked window:
the state afterwards still re-imports cleanly and preserves module identity.

Neither `blocked_imports` nor any production file was changed for this test.

## 7. Limitations, stated rather than glossed over

* `tests/e2e/test_nilearn_visualization_fallback.py` **is** collected by the
  active E2E lane (it is not one of the four quarantined modules), so the lane
  count grows by two. It was deliberately **not** added to quarantine.
* The blocked browser test asserts that the page degrades and stays usable; it
  does not assert *which* internal import failed, which is covered by the
  static tests instead.
* A nilearn installation located in user site-packages makes the "available"
  browser state depend on `PYTHONPATH` injection. If nilearn were installed in
  the interpreter's own site-packages this would be unnecessary, but the
  injection is harmless there.
* The static suite's blocker models "module not importable" by detaching
  `sys.modules` entries and parent attributes. It does not model a partially
  initialised package, which no production path here depends on.
