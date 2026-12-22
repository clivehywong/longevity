# Task Guide Architecture

One generator, one template, one declarative registry, many standalone guides.

This document owns the **shared** design of every generated task guide. The
ingest-specific history (capture harness, screenshot manifest, static-serving
rationale, launcher page) stays in
[`dicom-ingest-architecture.md`](dicom-ingest-architecture.md); this document owns
what is common to all guides.

## Pieces

| Piece | Path | Role |
|---|---|---|
| Generator | `script/build_ingest_guide_html.py` | deterministic Markdown → XHTML build; hosts the `GuideSpec` registry |
| Template | `neuconn_app/templates/ingest_guide.html.j2` | document shell, inline CSS, one inline navigation/theme script; shared by every guide |
| Registry | `GUIDES` in the generator | the only place a source root, an image root or an output filename may come from |
| Artifacts | `neuconn_app/static/<name>.xml` | generated, tracked, served at `/app/static/<name>.xml` |

There is **no handwritten duplicate guide** for any key. Editing a guide means
editing its Markdown and rebuilding.

## GuideSpec

A guide is fully described by one frozen `GuideSpec`:

| Field | Meaning |
|---|---|
| `key` | registry key and `--guide` value |
| `title`, `lede` | the template's single `<h1>` and its lede paragraph |
| `task_source`, `detail_source` | repo-relative Markdown sources (task-first document + detailed reference) |
| `image_root` | the only directory a screenshot may be read from, after resolution |
| `template` | repo-relative Jinja template |
| `output` | repo-relative static artifact name |
| `task_prefix`, `ref_prefix` | anchor namespaces for the two sources |
| `theme_storage_key` | `localStorage` key for the colour-theme preference |
| `max_bytes` | per-guide size budget (≤ `MAX_DOCUMENT_BYTES`, 5 MiB) |
| `task_index_heading_slug`, `quick_issue_slug` | the two headings the generator must find |

`validate_spec()` runs on every spec **at import time**, so a build can never be
handed an unchecked declaration. It refuses:

- an absolute path or any `..` component;
- a source outside `docs/user/workflows`, an image root outside
  `docs/user/workflows/assets`, a template outside `neuconn_app/templates`;
- an output that is not a `.xml` file **directly inside** `neuconn_app/static/`
  — that directory is served without authentication, so the published set must
  stay closed;
- two identical anchor prefixes (a heading shared by both sources must keep two
  distinct ids);
- a theme storage key that does not match `neuconn.<name>Guide.theme` (it is
  written into an inline script);
- a budget above `MAX_DOCUMENT_BYTES` or a non-positive one;
- an unsafe task-index or quick-issue slug.

## Registered guides

| Key | Sources | Output |
|---|---|---|
| `ingest` (default) | `docs/user/workflows/dicom-ingest-workflows.md`, `docs/user/workflows/dicom-ingest.md` | `neuconn_app/static/ingest_guide.xml` |
| `functional_preprocessing` | `docs/user/workflows/functional-preprocessing-workflows.md`, `docs/user/workflows/functional-preprocessing.md` | `neuconn_app/static/functional_preprocessing_guide.xml` |
| `functional_analysis` | `docs/user/workflows/functional-analysis-workflows.md`, `docs/user/workflows/functional-analysis.md` | `neuconn_app/static/functional_analysis_guide.xml` |

All three guides are published. A build of a guide whose sources are missing
still **fails closed** (`missing task source`) without writing anything, so a
half-written guide can never produce an artifact.

`neuconn_app/static/` is served **without authentication**, so the published set
is an exact allowlist of the registered outputs — never a suffix wildcard. See
`tests/test_ingest_guide_html.py::test_static_directory_publishes_only_the_registered_guides`.

## CLI

```bash
# default guide (ingest)
python script/build_ingest_guide_html.py
python script/build_ingest_guide_html.py --check

# a named guide
python script/build_ingest_guide_html.py --guide functional_analysis
python script/build_ingest_guide_html.py --guide functional_analysis --check
```

- `--guide` selects a **registered** key. An unknown key is refused with a
  `GuideError` listing the known guides; the CLI never accepts a path.
- `--output` overrides the artifact path but must resolve **inside the
  repository root** and use the `.xml` extension. Anything else is refused.
- `--check` rebuilds in memory and compares bytes; it never writes. It runs the
  same gates as a plain build, so a stale, invalid, malformed or over-budget
  artifact all fail.

The default ingest build is **byte-identical** to the committed
`neuconn_app/static/ingest_guide.xml`; the refactor changed no rendered byte.

## Shared rendering contract

Every guide gets the same document shape, so a reader who has learned one guide
can read the next:

- well-formed **XHTML** with the `.xml` extension, because Streamlit's static
  handler refuses to serve `.html` as HTML (see the ingest architecture doc);
- one `<h1>` owned by the template; every source heading demoted by
  `CONTENT_LEVEL_OFFSET = 2`, so no level is skipped;
- the task index first, then the task workflows, then the detailed reference;
- a sticky `Tasks` navigation column derived from the same parsed index table,
  responsive below `60rem`, never an overlay;
- a `Light / Dark / System` control persisted under the guide's own
  `theme_storage_key`; screenshots are never inverted;
- anchors namespaced per source document (`task-` / `ref-`), the shared
  `task-index` id deliberately unprefixed, and a `Back to task index` link on
  every source heading.

## Fail-closed build gates

These are enforced by the generator itself, not only by tests, and they are
identical for every guide:

| Gate | Rule |
|---|---|
| Internal anchors | a fragment must match `[\w-]+`; accepted values are written with `html.escape(..., quote=True)` |
| Image sources | relative only, and the **resolved** path must stay inside the guide's `image_root`; traversal, absolute paths and escaping symlinks are refused before the file is read |
| Screenshots | the resolved file must exist and carry a PNG signature |
| Post-build document | every `href` must be a `#fragment` resolving to an `id` in the same document, every `id` must be unique, every `src` must be an embedded `data:image/png;base64,` URI |
| Well-formed XML | the finished document is parsed; an unescaped `&` or an unclosed void element aborts the build |
| Task index rows | the sticky navigation is derived from the parsed index table, so a row linking to an unknown anchor aborts the build |
| Size | `enforce_size_budget(document, spec)` refuses a document larger than the guide's `max_bytes` |
| Output containment | `--output` must resolve inside the repository root and use `.xml` |

## Security posture of the published artifacts

`neuconn_app/static/` is served **without authentication**. That is only
acceptable because the artifacts are:

- built offline from Markdown and PNG screenshots;
- synthetic documentation only — no real subject id, token, project path, BIDS
  content or job state;
- inert at runtime: the single inline script handles in-page anchors and the
  local theme preference, and never calls `fetch`, `XMLHttpRequest`,
  `WebSocket` or `document.cookie`.

A new guide inherits this posture automatically, because the gates above are the
same for every spec. Adding a guide does **not** change any UI registry, launcher
page or app route; a launcher is a separate, later decision.

## Authenticated launchers

The functional guides have one launcher each, using the existing fMRI Analysis
role guard without changing its defaults or QC gates:

- `pages_fmri/preprocessing/08_preprocessing_guide.py` — **Preprocessing →
  📖 Preprocessing Guide**;
- `pages_connectivity/00_Functional_Analysis_Guide.py` — **Subject-Level →
  📖 Functional Analysis Guide**, covering subject-level and group-level work.

Both call `utils/guide_launcher.py`, whose exact registry maps a fixed guide id
to its artifact and static route. Callers cannot supply a path through a query
parameter or session state. The launcher requires normal app authentication,
checks that the generated artifact exists, and never generates, writes or reads
project data. Its only actionable control is a read-only new-tab link with the
canonical `control.open_guide_in_new_tab` help. The shared helper is registered
in the A3 page registry with both importing pages.

Access is the existing fMRI Analysis category guard: analysts and administrators
reach both launchers, an RA sees Data Ingest and Data QC only. Neither launcher
adds a deep-link query parameter, so the app's browser-Back behaviour is exactly
what it was before: the fMRI sidebar carries no URL state, and a launcher pushes
no history entry of its own. Reading a guide never approves or bypasses a gate —
both launchers stay readable while the QC gate is unapproved, and the gate-locked
pages stay locked.

The standalone documents remain unauthenticated static content, so the exact
published-file allowlist and synthetic-only build/privacy checks remain the
controlling safeguards.

## Tests

- `tests/test_ingest_guide_html.py` — the ingest artifact end to end (structure,
  anchors, images, self-containment, size, fail-closed behaviour) **and** the
  registry: known keys, spec containment, distinct outputs and theme keys,
  fail-closed builds for guides without sources, unknown-guide refusal, output
  containment, unsafe-spec rejection and per-guide budgets. It also pins the
  published static directory to the exact registered output set.
- `tests/test_functional_guide_docs.py` — both functional guides end to end:
  task index and workflow structure, issue-procedure structure, every link and
  anchor, every image and its caption, the capture manifests (hashes, sizes,
  dimensions, provenance, review attestations, no orphans, no duplicate bytes),
  privacy, and the two artifacts (deterministic, not stale, one `<h1>`, unique
  ids, XHTML namespace, no external resource, exact embedded PNG set).
- `tests/test_functional_guide_launcher.py` — exact launcher registry, unknown /
  path-like id refusal, base-URL preservation, missing-artifact failure, the two
  page contracts and read-only behavior.
- `tests/e2e/test_functional_guides.py` — the real app on an isolated synthetic
  project: analyst **and** administrator launcher access for both guides, RA
  exclusion, the new-tab full-height documents, anonymous synthetic-only static
  access with no app chrome, images loaded with no horizontal overflow, the
  floating index after a deep scroll, theme persistence across a reload, an
  external-network request guard, unchanged gate behaviour (readable while the
  QC gate is unapproved, gate-locked pages still locked, no second Group-Level
  route) and unchanged navigation/history semantics.
- `tests/test_privacy_scan.py::test_active_e2e_lane_is_clean` — the privacy gate
  over the generator, the template, the artifacts, the guide documents and the
  promoted assets.

## Captures

The functional guides are illustrated by
`tests/e2e/functional_doc_capture.py`, an **opt-in** harness
(`NEUCONN_FUNCTIONAL_DOC_CAPTURE=1`) that is not collected by the normal lane.
It reuses the pure capture-safety helpers of `tests/e2e/ingest_doc_capture.py`
(identifier scan, controlled-environment guard, region measurement, text-cut
guard, screenshot writer) so a second harness cannot drift into a weaker
posture. It never clicks Submit, Run, Approve, Cancel, Delete, Cleanup, Upload,
Download or the FD approval control; states that would need one of those are
staged on disk and recorded as `staged` provenance in the manifest. It stages
into `/tmp/opencode/functional-doc-capture` and never writes into `docs/`;
promotion is a separate manual step.

## Maintenance rules

* change the Markdown, never the generated artifact;
* add a guide by adding a `GuideSpec` to `GUIDES` — never by adding a path flag;
* after changing a screenshot, re-run the generator and commit the artifact;
* keep every artifact inside its budget; shrink references or optimise PNGs
  before raising `MAX_DOCUMENT_BYTES`;
* keep `neuconn_app/static/` limited to generated guides: everything under it is
  published without authentication, and the published set is an exact allowlist;
* after changing a capture, re-promote it, rebuild the artifact and re-run
  `tests/test_functional_guide_docs.py`;
* keep the inline CSS and script free of a bare `<` and `&`, and keep every void
  element self-closed, or the XML well-formedness gate will fail.
