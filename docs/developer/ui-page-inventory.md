# Canonical UI page inventory (Track A, stage A1)

**Status:** A1 baseline. Not the A3 exception registry — that is deliberately
not created here.

| Artifact | Path |
|---|---|
| Generator | `script/generate_ui_page_inventory.py` |
| Committed baseline | `docs/developer/ui-page-inventory.json` |
| Focused tests | `tests/test_ui_page_inventory.py` |
| Native-route probe | `tests/ui_inventory/test_a1_native_route_probe.py` (+ `a1_native_probe.py`) |

## Generation

```bash
python script/generate_ui_page_inventory.py           # write baseline
python script/generate_ui_page_inventory.py --check   # verify baseline
```

The baseline is derived by **static AST analysis** of `neuconn_app/app.py`. No
page module is imported or executed, so generation does not depend on auth,
config, BIDS data, HPC or Papaya. There is no wall-clock timestamp in the
payload, so regeneration with unchanged inputs is **byte-identical**.

Reproducibility evidence in the baseline:

* `inputs` — SHA-256 for every file the inventory was derived from (including
  the generator itself).
* `payload_sha256` — SHA-256 over the whole payload except the volatile
  `environment` block.
* `generation.command` / `generation.check_command`.

Native URL slugs use Streamlit's own `page_icon_and_name`, so
`environment.streamlit_version` is part of the reproducibility contract.

## Canonical runtime scope

| Quantity | Count |
|---|---|
| Custom-navigation routes (runtime pages) | **34** |
| Unique source files behind them | **32** |
| `spec_from_file_location` dispatch sites in `app.py` | **21** |
| Declared sidebar options with no `app.py` dispatch | 19 |
| Active native `neuconn_app/pages/` routes | **0** |
| Retired native tombstones (files DELETED) | 8 |
| Reviewed shared renderers | 2 |
| Page modules on disk that `app.py` never dispatches | 19 |

The provisional **765 / 136** scan counts are **not** used; all counts above
are derived and asserted by tests.

Two navigation options legitimately resolve to the same file, which is why 34
routes map to 32 files:

* `custom/data-qc/anatomical/dimension-table` and
  `custom/data-qc/functional/dimension-table` → `pages_general_qc/03_dimension_table.py`
* `custom/data-qc/anatomical/mark-exclude` and
  `custom/data-qc/functional/mark-exclude` → `pages_general_qc/04_exclusion_manager.py`

Route identifiers are `custom/<category>/<level-2>/<level-3>` slugs derived
from the sidebar labels, so they stay stable and collision-free.

### Analysis rules

* Only `st.sidebar.radio|selectbox|multiselect` counts as a navigation
  selector.
* Only `importlib.util.spec_from_file_location` + `module.render()` counts as a
  page dispatch.
* `argparse` (`ArgumentParser` / `add_argument` / `parse_args`) and
  non-Streamlit calls never contribute a route.
* Files under `neuconn_app/utils/` are never treated as pages.
* An unresolvable dispatch site **raises** rather than silently under-reporting,
  which is what makes "exact recall" testable.
* `option_mismatches` must be empty: every explicit branch label must be a
  declared sidebar option.

### Reviewed shared renderers

Identified by reviewing `app.py`'s imports and call sites — `neuconn_app/utils/`
is **not** globbed for renderers:

| Id | Defined in | Role |
|---|---|---|
| `shared:render_pipeline_gate_summary` | `neuconn_app/app.py` | sidebar status component |
| `shared:render_logout_button` | `neuconn_app/utils/auth.py` | sidebar chrome |

Neither is reachable as a route.

### Deep link

`st.query_params` exposes one navigation deep-link key: `ingest_page`.

## Native routes — **retired (zero-native policy)**

**Decision (Track A, native-route-privacy): remove the direct unauthenticated
entry points. The demos are NOT folded into custom navigation now.**

`neuconn_app/pages` no longer exists, so Streamlit v1 auto-discovery has nothing
to discover. All 8 modules were first relocated byte-identically to
`neuconn_app/legacy_pages/`, and were subsequently **DELETED** in the
retired-script cleanup. `neuconn_app/legacy_pages` no longer exists.

They are recorded in the baseline as 8 **tombstones** under
`retired_native_page_modules`: stable `retired-native:<slug>` id, former
`url_path` / `route`, historical `source_path`, `present: false`,
`active: false`, and a reason stating the files were deleted after the privacy
retirement. Tombstone source files are **not** required to exist and are **not**
hashed as inputs.

The files are **not retained for redesign**. Any future use requires a fresh,
config-aware implementation routed through the authenticated app shell.

### Current routing model: MPA v2, single authenticated default page

`neuconn_app/app.py` **does** call `st.navigation`. The entrypoint is now:

```python
if __name__ == "__main__":
    st.navigation(
        [st.Page(main, title="NeuConn", icon="🧠", default=True)],
        position="hidden",
    ).run()
```

Consequences, all verified:

* The app runs as **MPA v2** with a single authenticated default page and
  **hidden** navigation. It is **not** an additional native route.
* Per the installed Streamlit 1.51.0 docs, `st.navigation` ignores the `pages/`
  directory across all sessions — so the 8 retired modules stay retired even if
  a `pages/` directory were ever reintroduced.
* Browser **Back** is client-side again (demonstrated by
  `test_browser_back_stays_within_ingest`).
* A full page **reload** still starts a new Streamlit session and still requires
  re-authentication; after signing in again the `ingest_page` deep link is
  honoured. Reload does **not** preserve the session, and this entrypoint shell
  does not claim otherwise.
* `neuconn_app/.streamlit/config.toml` still sets
  `client.showSidebarNavigation = false`.

### Zero-native evidence (current)

Empirical evidence from the rewritten A1 probe (synthetic isolated app with **no**
`pages/` directory, verbatim script-level Streamlit config, dynamically
allocated port, headless Chromium at 1920×1080):

| Observation | Result |
|---|---|
| `/` (custom nav entrypoint) | reachable — positive control |
| all 8 retired slugs | **unreachable**; none rendered its former content |
| unknown slug `/A1NoSuchRouteExists` | **unreachable** — negative control |
| `native_auto_discovery` | `false` |
| evidence `status` | `running` at start, `passed` only on success |
| evidence `streamlit_version` | `1.51.0` |

The negative control matters: it proves the probe can distinguish reachable from
unreachable, so the "unreachable" results are not an artefact of always
rendering something.

Retired (now unreachable) routes: `/General_QC`, `/fMRI`, `/Connectivity`,
`/dMRI`, `/Comparison`, `/matrix_demo`, `/Pipeline_Builder`,
`/Group_Statistics`.

**Caveat (recorded, not resolved in A1):** route reachability is not the same as
the page rendering correctly. Per-route `static_notes` in the baseline record
that `05_matrix_demo.py` and `06_📊_Group_Statistics.py` import `utils.*` and
call `st.set_page_config` from inside `render()`. The probe deliberately uses
synthetic bodies, so it does **not** establish that the real native page bodies
render without error. That is a separate question for a later stage.

## Legacy duplicate `neuconn_app/utils/04_submit_group_stats.py`

**Decision: unreferenced legacy copy. It must remain untouched.** This is an A1
reviewed exclusion recorded in the baseline/docs; the A3 exception registry is
owned separately and is not modified here.

Evidence:

1. **Not a runtime page.** No route in the inventory has a `source_path` under
   `neuconn_app/utils/`; the live page is
   `neuconn_app/pages_connectivity_submit/04_submit_group_stats.py`, dispatched
   from `app.py:495` as `custom/fmri-analysis/group-level/submit-group-statistics`.
2. **No runtime or test reference.** Across `script/`, `neuconn_app/`, `tests/`
   and `.github/` there is no path-qualified reference
   (`utils/04_submit_group_stats` or `utils.04_submit_group_stats`).
3. **The handoff's "reported test reference" is a docstring mention only.**
   `neuconn_app/tests/test_submit_group_stats.py` names the page by bare
   filename in its module docstring but imports only
   `utils.group_stats_design` and `utils.group_stats_validation`; it never
   imports or dynamically loads any `04_submit_group_stats` module. Every other
   bare-filename mention resolves to the live `pages_connectivity_submit` copy
   (`app.py:495`, `tests/test_submit_pages_xcpd.py:31` via `PAGES_DIR`).
   `docs/archive/delivery-notes/UI_GUIDANCE_HANDOFF_2026-12-08.md` also names
   the duplicate, but that is documentation, not a runtime or test reference.
4. **It differs from the live page.** Different SHA-256; 2202 vs 2399 lines. The
   utils copy omits the documented model layer (`"2x2_mixed"` output subdir) and
   lacks the HPC rescan section (`def _scan_hpc_group_stats`) entirely.
5. **It must remain untouched.** It is untracked and not gitignored; A1 does not
   commit, clean, reset, move or delete it.

## Tests

```bash
python -m pytest \
    tests/test_ui_page_inventory.py tests/ui_inventory/ -q
```

`tests/test_ui_page_inventory.py` proves exact custom-navigation recall
(id → source path, no more and no less), deterministic regeneration, absence of
non-existent source paths, absence of duplicate identifiers across all
inventory sections, exclusion of the legacy duplicate, and argparse /
non-Streamlit exclusion.

`tests/ui_inventory/` is an A1-scoped location. Its fixtures compose with the
shared synthetic E2E infrastructure, using dynamic ports and isolated roots;
the probe never contacts the real app. Failure screenshots go only to the
privacy-gated `docs/test-results/python-e2e-2026-12-08/images/` directory and
must be non-empty; screenshot-capture errors fail loudly rather than being
worked around.
