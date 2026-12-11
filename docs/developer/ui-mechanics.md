# Streamlit mechanics and Papaya live-controls evidence (Track A, stage A4)

**Streamlit version under test: 1.51.0.**

This document records **empirically verified** behaviour. Committed assertions
are backed by tests; standalone probe observations are labelled explicitly and
are not presented as committed-test guarantees.

| Artifact | Path |
|---|---|
| Mechanics fixture | `tests/e2e/a4_mechanics_fixture.py` |
| Sample matrix (plain data) | `tests/e2e/a4_mechanics_matrix.py` |
| Mechanics tests | `tests/e2e/test_a4_mechanics.py` |
| Papaya spike fixture | `tests/e2e/a4_papaya_fixture.py` |
| Papaya live-controls tests | `tests/e2e/test_a4_papaya_live_controls.py` |
| Pinned Papaya constants | `neuconn_app/utils/papaya_wrapper.py` |
| Native-route evidence | `docs/developer/ui-native-route-evidence.json` |
| A1 inventory | `docs/developer/ui-page-inventory.md` |
| A2 lane/privacy | `docs/developer/ui-e2e-privacy.md` |
| A3 registries | `docs/developer/ui-help-registries.md` |

Headless Chromium at a fixed 1920×1080 viewport is enforced by
`tests/e2e/conftest.py` and mirrored by `tests/ui_inventory/conftest.py`.

## Sample matrix

Deliberately small: **3 page families × 4 control types**, plus one disabled
variant per family. It is a mechanics sample, not a control census.

| Page family | Documentation key |
|---|---|
| `data-ingest` | `page.ingest` |
| `data-qc` | `page.qc` |
| `fmri-preprocessing` | `page.preprocessing` |

| Control type | Canonical help key | Widget label |
|---|---|---|
| `button` | `control.rescan` | Rescan |
| `text_input` | `gating.provide_decision_reason` | Reason (required) |
| `selectbox` | `admin.reset_defaults` | Reset mode |
| `slider` | `gating.auto_exclude_threshold` | Auto-exclude threshold |

Plus, per family, one **disabled** `button` using `control.rescan`.

The `selectbox` options are `("Keep current values", "Reset to defaults")`.
Every canonical key was chosen because its tooltip genuinely describes the
interaction that widget performs; all text comes from
`neuconn_app/utils/ui_help.py`.

## Verified native `help=` behaviour (Streamlit 1.51.0)

### No `stTooltipContent` test id

There is **no** `data-testid="stTooltipContent"` element on 1.51.0. Native
`help=` content renders as an **untagged** element. Tests must locate it by
text, not by test id.

### `aria-describedby` is populated lazily

The hover target carries `aria-describedby` pointing at an element whose text
is the canonical tooltip — but only **after** the tooltip has been rendered:

* before any hover: `aria-describedby` target text is `None`
* after a pointer hover: it resolves to the canonical tooltip text

`test_native_help_is_exposed_via_aria_describedby` asserts **both** halves, so
a change in this lazy behaviour fails rather than passing silently.

### The native tooltip is pointer-hover only

Verified outcome, asserted by
`test_native_help_tooltip_is_hover_only_not_keyboard_focus`:

| Interaction | Visible tooltip elements |
|---|---|
| keyboard `focus()` alone | **0** |
| `Tab` alone | **0** |
| pointer `hover()` | **≥ 1** |

**Keyboard focus does not reveal the native tooltip.** This is recorded as an
assertion, not worked around: if a future Streamlit version changes it, the
test fails and this document must be updated.

### Consequence: inline text is the required explanation

Because the native tooltip is hover-only, the **always-visible inline
consequence and recovery caption is the required explanation**, rendered with
`st.caption`. A disabled control must keep it.

`test_disabled_control_keeps_inline_explanation_visible` asserts:

* at least one `button[disabled]` exists (6 were observed),
* the canonical consequence text for `control.rescan` is present **and
  visible**,
* the native disabled tooltip is not relied upon.

### Documentation links are caption/expander only

Documentation paths live in `ui_help.resolve_documentation(...)` and are
rendered as `st.caption` text inside the family expander. They must never
appear in tooltip Markdown.

`test_documentation_links_are_not_in_tooltips` asserts that every family
documentation string is present on the page, and that **no** canonical tooltip
contains `docs/` or a Markdown link `](`.

## Papaya: pinned assets and local interception

### Pinned commit (the only authorized production change)

`neuconn_app/utils/papaya_wrapper.py` previously loaded Papaya from the mutable
`@master` ref. It now uses immutable pinned constants:

```
PAPAYA_PINNED_COMMIT    = "c371318f9c1447abfc8a3f1a597b15e0dcd8e71a"
PAPAYA_PINNED_BUILD_NUM = "1455"
PAPAYA_ASSET_BASE = "https://cdn.jsdelivr.net/gh/rii-mango/Papaya@<commit>/release/current/standard"
PAPAYA_JS_URL  = "<base>/papaya.js"
PAPAYA_CSS_URL = "<base>/papaya.css"
```

No `@master` URL remains in rendered HTML. Production behaviour is otherwise
unchanged.

### Locally vendored assets used for interception

| Asset | SHA-256 |
|---|---|
| `tests/e2e/fixtures/papaya.js` | `d675557ad9d9ce47d3d11a60c6e6f12cab2809c7be881d5b0fa1b549bc10b692` |
| `tests/e2e/fixtures/papaya.css` | `71517f2cb9a3f55c2c7220b9b68aec6baf5255f15422b994bff0a569b6c2c704` |

`papaya.js` begins `var PAPAYA_BUILD_NUM="1455"`, matching
`PAPAYA_PINNED_BUILD_NUM`. Both hashes and the build number are asserted by
`test_local_assets_match_the_pinned_build`.

### Request-interception design

A single `page.route("**/*", handler)`:

* the **exact** `PAPAYA_JS_URL` and `PAPAYA_CSS_URL` are fulfilled from the
  local assets (status 200, correct content type);
* `http://127.0.0.1…`, `data:` and `about:` requests continue;
* **every other request is recorded and aborted.**

`test_pinned_urls_are_intercepted_and_nothing_escapes` asserts the fulfilled set
is exactly the two pinned URLs and that the escaped-request record is empty.

### Live-mode scope

Only the identity viewer uses live mode in production
(`neuconn_app/pages_ingest/06_verify_identity.py`, `live_controls=True`).
`tests/test_a4_static.py` asserts that scope statically, and also asserts that
no mutable `@master` Papaya URL survives in production or rendered HTML.

### Asset provenance

`tests/e2e/fixtures/papaya-provenance.json` records the pinned commit, both
URLs, the local SHA-256 hashes and the exact download/verification commands.
Independent verification was performed by the orchestrator: both pinned jsDelivr
assets were downloaded to `/tmp/opencode/papaya-pinned-c371318` and are
byte-identical to the local fixtures (JS 1840415 bytes, CSS 5501 bytes).

## Sentinel criteria and no-reload proof

`test_live_controls_redraw_in_place_without_reload` installs a DOM/JS sentinel
**after** the production viewer initialises. The sentinel holds:

* a **nonce** (`a4-<random>`),
* the **viewer** and **container** object references,
* a **`drawViewer` call counter** (the real method is wrapped),
* the encoded-image loadable count,
* a **frame marker** on the iframe `window`.

Three live controls are then driven: a range input (`background_max`), the
colormap `select`, and the show-overlay checkbox.

The test proves all of the following, using object identity, request logs and
frame-navigation events — **not** sleeps:

| Criterion | Assertion |
|---|---|
| Value changes take effect | `drawCount` increases |
| A redraw occurs | `drawCount` after > before |
| Nonce persists | `after.nonce == before.nonce` |
| Viewer identity persists | `after.sameViewer is True` |
| Container identity persists | `after.sameContainer is True` |
| Iframe does **not** reload | frame marker survives; no new `framenavigated` event |
| Encoded image data not reloaded | loadable-image count unchanged |
| No outer Streamlit rerun | `outer_reruns=` text unchanged |
| No network escape | escaped-request record empty |

`test_overlay_toggle_changes_overlay_visibility` additionally proves the
show-overlay checkbox toggles `screenVolumes[1].hidden` (`True` then `False`).

## Outer-rerun result: nuanced and non-deterministic

**An outer Streamlit rerun is never evidence of no-reload behaviour.**

What is verified:

* clicking "Force outer rerun" increments the outer script counter
  (`outer_reruns` 1 → 2) and sets `forced_reruns=1`. This is a real
  Streamlit rerun.

What is **not** deterministic on 1.51.0 — whether the
`st.components.v1.html` iframe is rebuilt, and therefore whether iframe-local
control values and the injected sentinel survive:

* **Standalone observation (not a committed assertion):** an ad-hoc probe
  observed a rebuild — the injected frame marker was gone and the control value
  reset to its production default (`9.99925` after having been set to
  `2.4998125`). This is recorded as an observation only; no test asserts it.
* **Committed test:** `test_outer_rerun_is_not_evidence_of_no_reload` observes
  the sentinel **surviving 20 seconds of polling** when the component HTML is
  unchanged. It asserts only the outer-counter increment and that iframe-local
  state is never guaranteed to persist.

Because the behaviour depends on whether the component HTML changed, asserting
either outcome would be asserting something false. The test is therefore
`test_outer_rerun_is_not_evidence_of_no_reload`, which asserts only the true
invariant:

* the outer rerun counter increments, and
* iframe-local state is never guaranteed to persist, so it can never serve as
  no-reload evidence.

The observed sentinel outcome is recorded, not asserted. The no-reload proof
comes **exclusively** from
`test_live_controls_redraw_in_place_without_reload`.

## Native-route evidence (zero-native policy)

`docs/developer/ui-native-route-evidence.json` is written by the real probe in
`tests/ui_inventory/test_a1_native_route_probe.py` and records:

* `policy`: `zero_native`; `native_auto_discovery`: `false`
* `streamlit_version`: `1.51.0`
* `retired_slugs`: the 8 retired slugs, each asserted **unreachable**
* `main_route_reachable`: `true` (positive control)
* negative control `/A1NoSuchRouteExists`: unreachable
* `status`: `running` at start, `passed` only on success
* `screenshots` / `errors`

The probe composes with the shared lane: it uses the pytest-playwright
`browser` fixture via `tests/ui_inventory/conftest.py` and
`BrowserSession.from_browser`. It does **not** use fixed ports and does not open
a second `sync_playwright()` context.

`tests/e2e/test_retired_native_routes.py` additionally proves, against the
**real** app on an isolated synthetic project, that **all 8** retired slugs never
render their former content — both signed-out and signed-in — that an
unauthenticated visitor sees only the login/fallback, and that the authenticated
custom app still renders. The retired module files have been **DELETED**; the
module asserts both `neuconn_app/pages` and `neuconn_app/legacy_pages` are
absent.

The A1 baseline records this artifact under `native_route_evidence` and includes
it in `inputs`. Baseline generation **validates** a prior real artifact; it
never claims to have run the probe itself.

## Current lane counts

The active synthetic lane is **92 tests**: **90 passed + 2 skipped** (the two
named quarantine skips), 0 failures.

| Module | Tests |
|---|---|
| `tests/e2e/test_conftest_safety.py` | 28 |
| `tests/e2e/test_ingest_e2e.py` | 33 (2 quarantined) |
| `tests/e2e/test_papaya_browser.py` | 13 |
| `tests/e2e/test_a4_mechanics.py` | 7 |
| `tests/e2e/test_a4_papaya_live_controls.py` | 5 |
| `tests/ui_inventory/test_a1_native_route_probe.py` | 6 |
| **Total** | **92** |

Focused non-browser suite: **173 passed**.

## Commands

```bash
# A4 browser spikes
python -m pytest tests/e2e/test_a4_mechanics.py -q
python -m pytest tests/e2e/test_a4_papaya_live_controls.py -q

# Full active lane (exact CI command)
python -m pytest tests/e2e tests/ui_inventory \
  --ignore=tests/e2e/test_submit_flow.py \
  --ignore=tests/e2e/test_group_stats.py \
  --ignore=tests/e2e/test_motor_seed_voxel_report.py \
  --ignore=tests/e2e/test_multimodal_report.py \
  -q

# Focused non-browser checks
python -m pytest tests/test_ui_page_inventory.py \
  tests/test_ui_help_registries.py \
  tests/test_privacy_scan.py \
  tests/test_scan_user_facing_strings.py \
  tests/e2e/test_conftest_safety.py -q
```

## Scope

A4 changed **no production page content** and performed **no rollout**. The
only production edit is the pinned Papaya asset URLs. QSIRecon and Track B are
untouched.
