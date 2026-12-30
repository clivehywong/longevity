# UI Registry Authoring Guide

How to add Streamlit routes and side-effect widgets without breaking the A1/A3/A4 gates in `.github/workflows/playwright.yml` (page inventory recall, help registry check, user-facing-string privacy gate, role guards, and ratchet baselines).

## 1. Before writing widgets

- Add routes only through `neuconn_app/app.py` custom sidebar navigation (`st.sidebar.radio`/`st.sidebar.selectbox` + `importlib.util.spec_from_file_location` + `module.render()`), following the `render_data_ingest()` `modules` dict pattern so `script/generate_ui_page_inventory.py` can discover them statically. Files under `neuconn_app/utils/` are not pages.
- Keep `main()` role guards as leading `if not <role>: ... return` in each category branch (`tests/test_app_role_guards.py` parses this AST shape).
- Keep widget calls directly in page `.py` files on `st.<widget>(...)`, `st.sidebar.<widget>(...)`, or direct variables from `st.columns/tabs/container/form/expander`. Never pass a container into a helper function that then creates widgets (causes "unexplained Streamlit widget receiver" refusal during `--write`).
- Shared helper modules should contain **zero** Streamlit widget calls. If a helper really must create widgets, register it in `A3_SHARED_HELPER_SOURCES` in `script/ui_help_registry.py`.

## 2. Every widget needs canonical help in exact AST form

`script/ui_help_registry.py::_attached_canonical_key` recognizes ONLY:

```python
help=ui_help.resolve_tooltip("control.preview")
```

Rules:
- `ui_help` must be the receiver name (`from utils import ui_help`), and the key must be one positional string literal constant (`ast.Constant`), never a variable, f-string, alias, or wrapper.
- Do not pass plain non-canonical `help="some text"`: that creates a `canonical_text` exception (ratchet limit 1). Do not omit `help=`: that creates an `actionable_control_help` exception (ratchet limit 16).
- Every widget must also have a file-unique, deterministic, literal `key=` string. `key=` text also enters `match_text()` (underscores become spaces) and affects risk classification.
- Add canonical entries only as `_entry(key, tooltip, consequence, recovery, documentation)` in `neuconn_app/utils/ui_help.py`:
  - `tooltip`: short plain text, never contains `docs/`, `http`, `](`.
  - `documentation`: must contain `"docs/"` and must point to the user workflow doc (e.g. `docs/user/workflows/<topic>.md`), not the registry doc.
- For high-risk controls, the label must map via `_origin_key`/`KEY_RULES` to exactly the same canonical key passed in `help=`. The literal in `help=` must match `canonical_help_key`.

## 3. Risk classification gotchas (from actual reviews)

- `match_text()` = literal label + literal `key` (underscores become spaces). `secondary_evidence()` also feeds tier-2 classification and includes `help=` tooltip text, resolved label/key, enclosing `st.expander` captions, and reviewed annotations.
- `NON_HIGH_RISK_PATTERNS` (`^show`, `^filter`, `^display`, `^select`, `^type...to confirm`, etc.) excludes display/scope controls when primary text has no risk keyword, but `HIGH_RISK_OVERRIDES` can re-include real job cancellation/destructive scope selectors.
- One label should trigger **at most one** risk family. Never mix words from two families (e.g. `Submit` + `reason`, `Download` + `confirm`, `Clean` + `approve`).
- Use neutral widget `key` strings (`fs_dash_btn`, `fs_up_sel`, `fs_prev_btn`). Never put risk words in `key=` unless the widget really performs that action (`dl` is a download alias!).
- Preview buttons must not look like the real action:
  - Use `"Preview submission plan"` (not `submit`), `"Preview staging removal plan"` (`removal` noun, not `clean`/`cleanup`/`remove`), `"Preview file transfer plan"` (not `download`).
  - `_origin_key` fires on `download`/`upload` in primary text when evidence contains `HPC`/`remote`, even for previews. Keep preview labels and their expander captions free of `HPC`/`remote` when they contain `upload`/`download`.
- `gating.approve_threshold` claims writing to the project configuration with a backup. If your action does not write config (e.g. an append-only ledger), do **not** use plain `"Approve ..."`, which maps there by default; add an anchored key rule in `KEY_RULES` (e.g. `^approve fastsurfer`) and a truthful canonical entry.
- `NON_HIGH_RISK_PATTERNS` `^select\b` and `^type\b.*\bto confirm\b` are reliable for scope selectors and typed-confirmation inputs.
- Non-high-risk buttons still need **truthful** `help=` text even though registries don't enforce key matching on them. Reviewers check this manually.

## 4. Files you must update when adding routes

1. `neuconn_app/app.py` dispatch (new selectbox gets literal `help=ui_help.resolve_tooltip("control.navigate_to_page")` so no new exception is added).
2. `neuconn_app/utils/ui_help.py` for any new canonical keys (`page.<topic>`, action keys) with truthful consequence/recovery/documentation text.
3. `script/ui_help_registry.py`:
   - `KEY_RULES` additions only when a new canonical key must be mapped from a label (place anchored rules before generic fallbacks).
   - `PAGE_METADATA` entry per new route id with distinct page-specific `purpose`, `inputs`, `outputs`, `side_effects` (never `"none; read-only"` unless the page is in the reviewed read-only set — see `tests/test_ui_help_registries.py::test_no_page_outside_the_reviewed_set_claims_read_only`).
   - `PAGE_METADATA.side_effects` must be complete and truthful (local ledger writes, state writes, remote uploads/submissions/downloads/cleanup, audit logs).
4. **Pinned tests (never skip these)**: update exact pinned expectations in `tests/test_ui_page_inventory.py` (route ids and placeholder ids), `tests/test_ui_help_registries.py` (counts and schema-specific expectations such as `family` enum additions), and `tests/test_scan_user_facing_strings.py` (source counts). Only add exact entries; never weaken or remove existing assertions.
5. Schema family (`neuconn_app/config/ui_help/schemas/page_registry.schema.json`) only if a new `family` value is required; adding an enum member must not weaken schema validation, and schema tests must still pass.

## 5. Regenerate and verify (in this order)

From repo root with project Python:

```bash
python script/generate_ui_page_inventory.py
python script/ui_help_registry.py --write --reviewer builder-reviewer
python script/ui_help_registry.py --check
python script/scan_user_facing_strings.py --gate
python script/generate_ui_page_inventory.py --check
```

- `--write` refuses unexplained widget receivers and boilerplate ratchet reasons; if exception counts increase, a specific `--ratchet-reason` is required (aim for **zero increases**: `actionable_control_help` 16, `canonical_text` 1, `privacy` 0). `ratchet_baseline.json` and `exception_registry.json` must remain unchanged from the base branch.
- Reviewer attribution `builder-reviewer` is an auditable assertion verified by a real `builder-reviewer` review of the page diff and regenerated registries before commit; it is not a cosmetic label.
- Regenerate and reconcile native-route evidence after browser tests: run `pytest tests/e2e tests/ui_inventory ...` and then `python script/generate_ui_page_inventory.py --check` (the CI post-browser step).
- Run privacy gates on new pages/doc paths (`privacy_scan.py --scan-ports --gate` where CI lists them; new paths can be added to the CI list if they are clean: no `/home/<user>/`, no real-study subject labels in the 33–82 range (use synthetic IDs such as `sub-901+`), no emails, no `8500`/`8501`).
- Run A3 static suites (`tests/test_ui_help_registries.py`, `tests/test_ui_page_inventory.py`, `tests/test_scan_user_facing_strings.py`, `tests/test_app_role_guards.py`, plus full CI A3 list), then full unit suites and headless Chromium 1920×1080 E2E via `tests/e2e/conftest.py` (never change viewport or work around screenshot errors).

## 6. Checklist before requesting commit

- Every new widget has literal `help=ui_help.resolve_tooltip("<existing-or-new-key>")` and a literal file-unique neutral `key=`.
- `len(risk_families) <= 1` on every new control; high-risk controls have `canonical_help_key == attached_canonical_key`.
- New route metadata complete and truthful; side_effects match actual code.
- `--check` passes for help registries, inventory, and user-facing strings; ratchet baseline unchanged; no new exceptions; `family` schema valid.
- Hermetic tests: no `git show <sha>`/git-history dependence (CI shallow checkout); verify touched tests in a `.git`-free export before push.
- Exact test commands and counts recorded; headless Chromium 1920×1080 E2E green with no screenshot errors and `docs/test-results/python-e2e-2026-12-08` privacy scan returns 0 findings.
