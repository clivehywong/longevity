# DICOM Ingest Architecture

## Modules

| Module | Responsibility |
|---|---|
| `neuconn_app/utils/projects.py` | project registry, per-project paths, BIDS skeleton |
| `neuconn_app/utils/auth.py` | PBKDF2 users, roles, lockout, audit events |
| `neuconn_app/utils/dicom_ingest.py` | safe ZIP extraction, DICOM grouping, dcm2niix, previews |
| `neuconn_app/utils/bids_mapping.py` | rule-based BIDS mapping, filename builder, sidecar injection |
| `neuconn_app/utils/bids_commit.py` | collision-safe staging, backups, manifests, QC flags |
| `neuconn_app/utils/t1_identity.py` | FLIRT registration, NMI scoring, overlays |
| `neuconn_app/utils/ingest_jobs.py` | job state, worker process, inbox scanning, archive |
| `neuconn_app/utils/subject_swap.py` | previewed, transactional subject swaps between pending jobs |
| `neuconn_app/utils/bids_history.py` | committed BIDS history, including sessions without jobs |
| `neuconn_app/utils/bids_recovery.py` | guarded recovery of BIDS-only sessions into committed ingest jobs |
| `neuconn_app/utils/session_keys.py` | immutable `SessionKey(project_id, subject, session)` and legacy-pair conversion |
| `neuconn_app/utils/session_attempts.py` | guarded attempt loading and plan-key validation for mutation boundaries |
| `neuconn_app/utils/ingest_sessions.py` | read-only canonical subject/session inventory derived from config, BIDS, jobs, sources, and overrides |
| `neuconn_app/utils/metadata_index.py` | disposable per-project SQLite file/DICOM metadata index with incremental scanning and legacy timeline fallback |
| `neuconn_app/utils/ingest_inventory_cache.py` | project-scoped Streamlit inventory cache with explicit rescan and mutation invalidation |
| `neuconn_app/utils/dashboard_cache.py` | cross-session Dashboard snapshot cache keyed by metadata signatures, with no image/DICOM content reads |
| `neuconn_app/utils/session_status.py` | admin-only not-expected/withdrawn overrides with backup, audit, and restore |
| `neuconn_app/utils/protocol_exceptions.py` | RA/admin session-specific accepted missing sequences with direct evidence revalidation, backup, and audit |
| `neuconn_app/utils/review_navigation.py` | BIDS-backed pair queues, pair-scoped attempt selection, exact deep links, and attempt-plan invalidation |
| `neuconn_app/utils/interactive_identity.py` | BET brain extraction and existing-FLIRT interactive T1w overlays |
| `neuconn_app/ingest_worker.py` | background conversion/mapping worker |
| `neuconn_app/pages_ingest/` | Streamlit dashboard, upload, review, jobs |

## Storage

```
<project>/.neuconn/ingest/<job_id>/
├── job.json
├── source/                 # upload.zip or inbox copy
├── dicoms/series-NNN/      # opaque, hash-named DICOMs
├── nifti/series-NNN/       # dcm2niix outputs
├── previews/
├── logs/worker.log
├── private/                # 0700: source-name map, T1 overlays
├── series.json             # mapping proposal
├── t1_identity.json
├── manifest.json
└── commit/stage-*/         # staged BIDS files before atomic move
```

Raw DICOMs are moved to
`<project>/.neuconn/dicom_archive/<subject>/<session>/<job_id>/` only after a
successful commit.

## Canonical session read model

`ingest_sessions.py` is a derived, read-only projection keyed by the immutable
`SessionKey(project_id, subject, session)` defined in `session_keys.py`. Every
`SessionInventoryRecord` carries `project_id` explicitly and exposes `.key`; its
`.pair` property and `session_inventory_by_pair()` preserve the legacy
active-project representation. `session_inventory_by_key()` is the primary keyed
read API. The cache exposes `get_session_inventory_by_key()` with the same
`get_session_inventory_by_pair()` compatibility wrapper, and review queues expose
`review_queue_keys()` / `review_queue_pairs()` equivalently. Upload record lookup
and Review & Commit queue/session state use `SessionKey`; legacy pair state is
normalized at the page boundary.

The inventory never writes `session.json`, BIDS, or job state. Physical BIDS
presence is independent of `job.status`: a committed job without BIDS is an
integrity discrepancy, while BIDS-only historical sessions remain visible
without invented attempts. Every job attempt is preserved in the record;
representative attempts use the same recency/superseding rule as the dashboard.
Inbox, archive, and quarantine are source-availability labels only. In particular,
quarantine never enables queueing or recovery. Records also retain `inbox_files`
for coverage display.

Review deep links use `review_project`, `review_subject`, and `review_session`,
with optional `review_job` for an exact attempt. Job-only links remain supported
as compatibility aliases. Resolution verifies active-project ownership, the
requested subject/session, and exact attempt ownership; the job is checked again
when loaded. Invalid links are cleared without blocking queue navigation. A new
exact-attempt navigation request overrides stale URL state, and changing project,
session, or attempt clears attempt-specific plans.

Identity cases carry `SessionKey` metadata without changing their legacy
project/job/code `case_id`. `identity_project`, `identity_subject`, and
`identity_session` links accept optional exact `identity_case`; legacy case-only
links remain valid. Selection validates project/session/case ownership and never
falls back to an unrelated case. Ledger-only resolved cases are marked
`historical`, remain visible under Resolved, and are excluded from current-finding
filters and the unresolved-case gate. Their status is not recomputed; in
`required_identity_cases()`, stale-ledger blockers for vanished cases are
limited to `set_aside` decisions whose evidence changed after the original issue
cleared, so vanished `escalate` or `confirmed_same` entries do not create
invisible permanent commit blockers.

`session_attempts.py` verifies project, subject, session, exact attempt ID, and
optional status before mutation. `commit_job(..., session_key=...)` checks the key
before staging and again under the session lock. Uncommit and recovery plans carry
`session_key` forward and revalidate the plan and current job before files move.
The parameter is optional for backward compatibility; existing unkeyed callers
retain their previous behavior. Compare Series and interactive identity sources
select subject/session first and an exact attempt second.

`apply_uncommit()` resolves the acting account from the users file on every call
(`auth.current_account`): a missing, deleted, disabled, malformed or role-invalid
account is refused, and a non-admin account must still be assigned to the
project. There is no unauthenticated fallback and no role fallback — the audit
role comes from the current account, and a caller-supplied `is_admin`/`role` that
disagrees with it is rejected instead of trusted. The function takes no authority
override: the users file is always read through this module's `auth_settings`.
Denials and safety refusals write nothing. A separate `uncommit_intent` record is
written before the first domain mutation and aborts the action when it cannot be
written; the final `action='uncommit'` record is written inside the same
transaction, so a failed success record rolls the mutation back (BIDS, manifest,
job record, identity history/registry and QC status) instead of leaving an
unaudited action. Rollback is best effort, not crash-atomic: a rollback failure
is reported through `uncommit_rollback_failed` with the original error preserved
as the exception cause, and the final `action='uncommit'` record keeps its
existing shape.

`auth.require_login()` re-resolves the cached session username on every full
bootstrap, replaces `auth_user` without extending `auth_expires_at`, and drops a
session whose account is missing, disabled, malformed or role-invalid. A dropped
session is audited as `session_denied` with a reason before the session state is
cleared; the audit write is best effort and never keeps a stale session alive.

Identity Review augments the deduplicated Dashboard summary with exact
`identity_only` evaluations for every active post-commit attempt. Single-job
calls in Review & Commit (`build_identity_cases(..., job_id=...)`) also scope
`build_ingest_summary()` to the target subject with `identity_only=True`,
avoiding full-project scans and keeping the `Checking identity review status…`
check fast. The evaluations
reuse a shared PatientName context and skip BIDS protocol/coverage work. Case IDs
remain project/job/code based, so a newer resolved attempt cannot hide an older
open re-upload. Pre-commit-superseded and cancelled attempts remain excluded, and
`record_case_decision` still reloads the exact attempt/evidence before writing.
Only `review_ready` attempts may commit, and a newer active sibling must be
reviewed or explicitly cancelled before an older attempt is committed. Stored-key,
DICOM-key/history mismatches, mixed identities, and unavailable T1 checks are
strong conflicts requiring an administrator decision **or** a valid, enabled
`ra`/`analyst` account explicitly granted the `identity_confirm` capability; the
role alone is insufficient, and the grant is re-checked against the current
account record before the decision or registry write. In Review & Commit,
updating a subject's stored identity key rewrites `t1_identity.json` (which is
part of `_job_evidence_sha()`) and clears the stored-key mismatch code and
cached summaries, so the RA flow updates the stored key before deciding open
cases in Verify Identity. `identity_duplicate_session` (`DEFAULT_DUPLICATE_THRESHOLD = 1.98`)
is preserved in the worker instead of being masked by
`identity_stored_key_mismatch`. Accounts passing `can_confirm_identity(account)`
(administrators and valid, enabled `ra`/`analyst` accounts explicitly granted
`identity_confirm`, freshly re-resolved on every click and in backend
`save_identity_registry(..., require_identity_confirm=True)` /
`commit_job(..., can_override_identity=..., verify_account=True)`) may update
the stored identity key (when the key-update panel is shown for `warn`/`fail`
stored-key mismatch; `_render_identity()` only renders the key-update expander
for `status in ("warn", "fail")`, so when T1 is `unavailable` the key-update
panel is not shown for anyone and authorized identity reviewers use the
commit-area T1-unavailable override instead) and may commit with an explicit
confirmation checkbox and non-PHI override reason (audited in
`commit_overrides.jsonl`, `manifest.json`, and `auth.jsonl`) for
`identity_duplicate_session`, `identity_t1_low` / `identity_t1_unavailable`,
and failing DICOM `data_checks`. Duplicate-session and low-NMI failures remain
`"fail"` in `t1_identity.json` (never silently turned into `"pass"`). Plain
RAs and analysts without `identity_confirm`, disabled accounts, and
stale-session demotions remain strictly blocked on both UI and backend.
Committing despite unresolved identity cases (`assert_identity_gate` override)
remains strictly administrator-only.
Reassignment/swap marks T1
identity unavailable and recomputes cross-session references with an audit event.

Identity overrides are finalized only after BIDS, QC, identity history, and a
unique `commit_id` manifest exist. Override events carry that manifest path and
`commit_id`; rollback restores BIDS/QC/identity/manifest snapshots, and events from
a failed commit cannot resolve a case. Idempotent retries preserve prior targets,
QC flags, override IDs, commit ID, and timestamp. Empty plans never rewrite
identity state.

Decision and override notes are checked against all series/reference PatientNames,
actual PatientIDs, alphanumeric IDs, and separated date formats before any mapping
or BIDS write. Set-aside requires non-empty SeriesInstanceUIDs and exact candidate
entry matches. Ledger appends are hash-chained and private (`0600`, audit directory
`0700`). Torn final writes are quarantined before append, and issue codes are
recorded for resolved history. The chain is tamper-evident, not tamper-proof against
a user who can rewrite and re-chain the file.

`script/backfill_identity_history.py` uses only included series, selects the latest
committed attempt per session, backs up history before apply, and refuses divergent
committed identities before any write. Current-case evidence may include excluded
series for reviewer understanding; committed/archive reference names exclude them.
Manual mapping saves recompute DICOM checks and cross-session identity comparisons.
Identity evidence fingerprints exclude the target session's own history record and
other top-level history bookkeeping, because those are updated by the reviewed
commit itself. Changes to any other reference session still change the fingerprint
and re-arm review, preventing a committed correction from silently weakening stale
evidence protection.

Dashboard calls `build_ingest_summary(project, inventory=snapshot)` with the same
cached records used for metrics. `_coverage_from_inventory()` projects those
records into the legacy coverage rows; `_coverage(project, jobs)` remains only as
a compatibility wrapper. `list_session_inventory(project, jobs=jobs)` can reuse a
pre-read job list. Every coverage row and issue carries `project_id`, and the
Dashboard CSV export includes it. The supplied snapshot is never rebuilt during
summary construction, so coverage cannot change until the next snapshot revision.

Dashboard, Upload, and Review & Commit consume this inventory for session counts,
stage icons, and pair queues. `ingest_inventory_cache.py` shares one cache per
project; pages rebuild it only on first use or explicit **Rescan**, and successful
UI mutations invalidate it. `dashboard_cache.py` shares Dashboard snapshots across
browser sessions using `st.cache_data`. Every Dashboard render checks direct
BIDS/identity/job-metadata signatures plus a logical SQLite index revision. Large
inbox/archive/source trees are traversed only during background indexing or when
the index is unavailable as a legacy fallback. Unchanged indexed renders therefore
reuse the inventory, findings, inbox count, and recent-job rows together.

A throttled detached worker refreshes the index without blocking the UI. Explicit
Rescan performs the incremental scan synchronously, bypasses protocol-cache reads,
and uses a project-specific cache token rather than clearing other projects. The
builder checks the signature again after construction and retries once if a write
raced the scan; continuing changes are labelled with a reload/Rescan warning.
If a synchronous Rescan cannot acquire the refresh lock, the current snapshot
remains usable with a retry notice. A corrupt or unsupported disposable database
is deleted with its WAL/SHM files and rebuilt from authoritative sources rather
than forcing permanent legacy fallback.
Background worker changes are also detected through direct job metadata.
Conversion, commit, uncommit, recovery, worker, and identity-ledger APIs remain
separate mutation boundaries. New upload entry points call
`validate_upload_target`, which rechecks registration, configured sessions, and
not-expected overrides immediately before creating a job. Override parsing is
shared and fail-closed so a corrupt status table cannot reopen withdrawn targets.

`protocol_exceptions.py` is a separate authoritative QC record for accepted missing
acquisitions, not a session-expectation override. Dashboard acceptance is limited
to committed `protocol_series_missing` findings. The writer re-evaluates the exact
BIDS sequence/count under current rules before writing; summary construction then
suppresses only exact project/subject/session/code/sequence/expected/observed
matches. Acceptance describes the session's acquisition reality, so the same exact
finding on a merged pending duplicate is intentionally covered as well. Changed
evidence remains active, unrelated findings are untouched, and accepted history
stays visible. Writes use UTF-8 TSV, backup, and append-only audit;
they never modify imaging data, participants, jobs, or global rules.

## Safety invariants

- Every write under BIDS goes through `ensure_within(bids_dir, ...)`.
- Existing targets are never overwritten unless the reviewer explicitly opts in;
  replaced files are copied to `.neuconn/backups/<timestamp>/`.
- `participants.tsv`, `qc_status.json`, and job JSONs are written with
  temp-file + `os.replace`.
- A per-subject/session `fcntl` lock serializes commits.
- A per-project init lock serializes uploader duplicate checks and job creation;
  partial initialization cancels new attempts. Finish records each started group
  immediately and skips live or completed attempts, so retries and mid-finish
  failures cannot spawn duplicate workers.
- Job status changes and orphan refreshes use the per-job lock; failed inbox
  staging cancels the new attempt while preserving the original inbox data.
- ZIP extraction rejects absolute paths, `..`, symlinks, and oversized
  archives.
- The commit stages all files first, then moves them; on failure it removes
  newly moved files, restores backups, and restores participants/QC files.
- The T1 identity failure, duplicate-session, "unavailable", and failing DICOM
  `data_checks` states block commits unless an administrator or enabled
  `identity_confirm` account provides an explicit audited override; committing
  despite unresolved identity cases remains administrator-only.

## Disposable SQLite metadata index

`metadata_index.py` maintains `<project>/.neuconn/metadata_index.sqlite` as a
private, disposable read model. BIDS, DICOMs, `job.json`, and identity ledgers
remain authoritative. The schema stores file inventories and parsed DICOM
instance metadata used by Identity Review timelines; no image pixels are stored.
SQLite WAL mode permits UI reads during writes, per-source locks prevent duplicate
scanner writers, and the database/WAL/SHM files are restricted to the owner.

Scans are incremental: unchanged size/mtime files are skipped, changed files are
reparsed, deleted files are removed from timeline records, and failed header reads
remain retryable. Read-only queries never initialize or write the schema. Source
scans use bounded lock waits and commit in batches, while read-only queries use a
short timeout and legacy fallback rather than blocking the UI. Schema versions are
validated on both read and write connections. Staged/archive `series-*` and
first-level inbox layouts preserve legacy grouping semantics. Once a job is
review-ready, a detached metadata-index worker updates its DICOM metadata without
delaying conversion completion. Indexed timeline rows use the same record
converter as the legacy scanner, and any index failure falls back to the existing
DICOM read path.

Each completed source scan stores a logical signature over path/size/mtime/status/
error rows. A changed signature advances `index_revision`; no-op scans and derived
protocol-cache writes do not. Source signatures exclude write timestamps, preventing
endless Dashboard invalidation. `source_scanning` is published before batched DICOM
reads and cleared only at completion, so timeline and PatientName readers use legacy
fallback rather than consuming a partially refreshed source. A crashed scan may
leave that guard set safely until the next incremental retry.

Dashboard PatientName lookups use the same per-source DICOM records, selecting
the first indexed path per series to match the legacy readers. Incomplete sources
or sources with header errors use legacy fallback independently. Committed BIDS
protocol findings are cached in `bids_protocol_cache` under a checker version,
ruleset-content hash, and current NIfTI/JSON/BVAL/BVEC path/size/mtime signature.
The signature is computed from authoritative files on every lookup, so a stale
index cannot hide a BIDS change. Cache errors or writer contention fall back to
direct protocol evaluation; cached findings never change commit gates. Explicit
Dashboard Rescan bypasses valid protocol entries and recomputes them from current
files before replacing the cache.

Backfill or rebuild without changing imaging data:

```bash
python script/build_metadata_index.py --project all
```

Use `--project <id>` for one project or `--dicom-only` for DICOM sources only.
Deleting the SQLite file is safe; the next backfill rebuilds it from source data.
A corrupt or unavailable index must never block legacy Identity Review fallback.

## Mapping rules

Longevity rules are in `neuconn_app/config/ingest_rules_longevity.yaml`.
Loneliness rules are in `ingest_rules_loneliness.yaml`. DWI run labels are
derived from the `(\d)sh` token, never from acquisition order. The existing
`run-b0PA` label is preserved for compatibility.

## Illustrated user guide and capture harness

`docs/user/workflows/dicom-ingest.md` is the canonical illustrated guide: a
numbered normal ingest path, one procedure per user-actionable problem, and the
technical reference. `docs/user/workflows/dicom-ingest-workflows.md` is the
task-based entry point that assembles those procedures into twelve complete
user tasks; it links back into the detailed guide rather than duplicating it.
Both are backed by two artefacts:

| Artefact | Purpose |
|---|---|
| `docs/user/workflows/assets/dicom-ingest/*.png` | tightly cropped screenshots of isolated synthetic UI states |
| `docs/user/workflows/assets/dicom-ingest/capture-manifest.json` | machine-readable capture metadata and the issue/capture coverage inventory |

### Capture harness

`tests/e2e/ingest_doc_capture.py` is **opt-in and never collected by the normal
lane** (its filename does not match `test_*.py`, and every test also skips
unless `NEUCONN_INGEST_DOC_CAPTURE=1`).

```bash
NEUCONN_INGEST_DOC_CAPTURE=1 python -m pytest tests/e2e/ingest_doc_capture.py -q

# optional: another staging root outside the user home
NEUCONN_INGEST_DOC_CAPTURE=1 \
NEUCONN_INGEST_DOC_CAPTURE_OUT=<staging dir outside the user home> \
python -m pytest tests/e2e/ingest_doc_capture.py -q
```

`NEUCONN_PROJECTS_CONFIG` does **not** have to be exported by the operator. The
staging fixture builds the synthetic project under the staging root, writes
`<staging>/projects.yaml` and exports `NEUCONN_PROJECTS_CONFIG` to that path
before any server is launched; the capture guard then requires the value it
reads from `os.environ` to resolve inside the staging root. Any pre-existing
value in the shell is replaced by the fixture, so an operator export cannot
point the harness at a real project.

The suite currently holds 46 capture tests and 5 negative tests (51 tests):
three abort-without-write tests, one staging-safety refusal test and one
scanner-only unit check.

Properties:

* it reuses the existing safe lane by import (`_make_project`,
  `_start_isolated_app`, `_start_isolated_uploader` from
  `tests/e2e/test_ingest_e2e.py`) and the headless 1920x1080 fixtures from
  `tests/e2e/conftest.py`; no helper is refactored;
* it stages only. PNGs are written under `<staging>/captures/`, and nothing is
  ever written into `docs/`. The staging root is cleaned only when it carries
  the harness ownership marker; a non-empty operator directory is refused and
  left untouched. Promoting a staged capture into the documentation folder is a
  manual step;
* it fails closed before writing unless every guard input resolves inside the
  staging root:
  * `NEUCONN_PROJECTS_CONFIG` as read by the **harness process itself**
    (`os.environ`), which the staging fixture creates and exports as
    `<staging>/projects.yaml`;
  * the `HOME` and `XDG_*` values of the environment handed to the **launched
    servers** (`tests/e2e/conftest.py::isolated_env`);
  * every path declared by the projects registry;
  * the output directory.
  It also refuses to write unless the visible text, control values and
  identifying attributes inside the crop pass the identifier scan
  (subject/session allowlist, synthetic DICOM names, and rejection of e-mail
  addresses, user-home paths, tokens, birth dates and hospital-style
  identifiers);
* it crops element regions and rejects a crop that would cut visible text, a
  region that does not fit the viewport, and a region that moved between
  measurement and screenshot;
* screenshot errors propagate; nothing is swallowed;
* three negative tests prove that an uncontrolled environment, an unexpected
  identifier and a crop that would cut visible text each abort **without
  writing**;
* a fourth test proves that a non-empty operator directory without the ownership
  marker is refused and left untouched;
* a fifth test is a scanner-only unit check: it asserts that the identifier rule
  rejects a real-range subject id and does not exercise the capture path.

### Task-guide captures

Captures `30`–`34` back the task guide. They run **after** every other capture
and deliberately mutate the staged project:

| Capture | Staged mutation | Undone in `finally` |
|---|---|---|
| `30-workflow-reassign-pending` | none — fills the reassignment fields and ticks the confirmation, never applies | n/a |
| `31-workflow-swap-preview` | stages a temporary single-identity partner (`sub-902 / ses-02`, `review_ready`) and previews the swap against it; the swap is never applied | partner job directory removed |
| `32-workflow-ses02-missing` | moves the pending `sub-901 / ses-02` job aside so the session is genuinely missing | job restored from the snapshot |
| `33-workflow-ses02-upload-target` | same hidden job; selects `ses-02` as the upload target | job restored from the snapshot |
| `34-workflow-both-sessions-final` | restores the job, marks it committed and writes a synthetic BIDS directory | synthetic BIDS session removed and the job returned to its original status and `created_at` |

Because the mutations happen last **and** every one of them is undone in a
`finally` block, no capture — earlier, later, or in a `-k` subset run — ever
observes a mutated project. The helpers are idempotent, so a single capture can
also be selected on its own against a freshly staged project. `34` stages a
committed state directly — exactly as `_stage_project` stages the committed
`ses-01` session — and does not run a real commit.

Captures `29` and `31` are cropped with `pad_left=LEFT_PADDING` (16px) so their
leading text is not flush against the image border. Padding extends the box to
the left only: the right edge is unchanged, so the text-cut guard behaves
exactly as it does without padding, and no other capture is affected.

### Manifest schema

`capture-manifest.json` declares both documents in `documents`, and each row
either belongs to the primary guide (no `documents` key, `guide_anchor` set) or
declares every document and anchor that uses it (`documents` list,
`guide_anchor: null`). `harness_note` records that captures `01`–`28` were
produced by an earlier revision of the harness and were not regenerated; capture
`29` and the task-guide captures `30`–`34` were promoted from later revisions. A
fresh full run reproduces every scenario but not every byte, because attempt IDs
and timestamps are generated per run. `harness_sha256` always matches the current
harness file, so any harness edit forces a manifest update.

Known limitation: the identifier scan reads DOM text, control values and
identifying attributes. Streamlit dataframes are drawn on a canvas and
contribute none of those, so identifiers inside a dataframe are covered by the
manual pixel review recorded in the manifest.

### Static documentation tests

`tests/test_ingest_docs.py` validates both documents, the assets and the
manifest statically (links, anchors, alt text, captions, hashes, budgets, PNG
metadata, coverage rules, task index and workflow structure, gitignore state).
It contains no pixel, golden-image or browser test, so it runs in the ordinary
unit lane and in the CI static step.

## Standalone ingest guide (Data Ingest → Ingest Guide)

> **Shared design lives elsewhere.** The generator, the template and the
> declarative `GuideSpec` registry are shared by every generated task guide.
> Read [`task-guide-architecture.md`](task-guide-architecture.md) for the
> registry, the per-guide roots and output names, the CLI (`--guide`,
> `--output` containment), and the gates that are common to all guides. This
> section keeps only what is ingest-specific: the sources, the screenshots, the
> static-serving rationale and the launcher page.

The app publishes one self-contained guide document as a **static file** and
gives the RA an authenticated launcher that opens it in a separate browser tab.
The guide is read as a full-height standalone document; it is **not** rendered
inside an iframe.

| Piece | Path | Role |
|---|---|---|
| Markdown sources | `docs/user/workflows/dicom-ingest-workflows.md`, `docs/user/workflows/dicom-ingest.md` | the **only** content source |
| Screenshots | `docs/user/workflows/assets/dicom-ingest/*.png` | embedded as `data:` URIs |
| Generator | `script/build_ingest_guide_html.py` | deterministic Markdown → XHTML build |
| Template | `neuconn_app/templates/ingest_guide.html.j2` | document shell, inline CSS, one inline navigation/theme script |
| Artifact | `neuconn_app/static/ingest_guide.xml` | generated, tracked, served at `/app/static/ingest_guide.xml` |
| Launcher | `neuconn_app/pages_ingest/08_ingest_guide.py` | authenticated page with an `st.link_button` that opens the guide in a new tab |
| Static config | `neuconn_app/.streamlit/config.toml`, `.streamlit/config.toml` | `server.enableStaticServing = true` |

There is **no handwritten duplicate guide**. Editing the guide means editing
the Markdown and rebuilding. There is exactly **one** generated artifact; the
retired in-iframe `neuconn_app/docs/ingest_guide.html` is deleted, and
`tests/test_ingest_guide_html.py::test_there_is_exactly_one_generated_artifact`
fails if it ever comes back.

### Why the artifact is `.xml` and not `.html`

Streamlit's static handler (`AppStaticFileHandler`) forces
`Content-Type: text/plain` plus `X-Content-Type-Options: nosniff` for every
extension outside its safe list, and `.html` is **not** in that list. This was
verified against the installed Streamlit 1.51.0 / Tornado 6.5.1:

```
$ curl -D - http://127.0.0.1:PORT/app/static/probe.html
HTTP/1.1 200 OK
Content-Type: text/plain
X-Content-Type-Options: nosniff
```

A browser therefore shows an `.html` artifact as source instead of rendering
it. `.xml` **is** in the safe list, so the artifact is emitted as
`ingest_guide.xml` and served as `application/xml`, which browsers render as
XHTML. Consequences:

* the document must be **well-formed XML**; `validate_well_formed()` parses the
  finished document and aborts the build otherwise;
* every void element is self-closed (`<img …/>`, `<hr/>`, `<meta …/>`);
* the inline CSS and script contain no bare `<` and no `&`, so they need no
  CDATA section and the file also parses as HTML5 if it is ever opened locally;
* the XHTML namespace declaration is an identifier, never a fetched resource.

If a future Streamlit adds `.html` to the safe list, only `DEFAULT_OUTPUT` and
the namespace/doctype decisions in the template need revisiting.

### Static serving and the authentication boundary

`server.enableStaticServing = true` is the **only** static-serving setting that
is enabled. Streamlit serves `neuconn_app/static/` at `/app/static/`, and the
only file published there is `ingest_guide.xml`
(`test_static_directory_publishes_only_the_guide` asserts exactly that).

**The static route is not an authenticated Streamlit page.** Anyone who can
reach the server can fetch `/app/static/ingest_guide.xml` without signing in.
That is acceptable because of what the artifact is and is not:

* it is built offline from two Markdown documents and a set of PNG screenshots;
* it contains **only** synthetic documentation: no real subject id, no upload
  token, no project path, no BIDS content, no job state;
* it performs no request at runtime. Its single script only handles in-page
  anchors and the local colour-theme preference; it never calls `fetch`,
  `XMLHttpRequest`, `WebSocket` or `document.cookie`, and it never reads
  `sessionStorage`;
* `tests/e2e/test_ingest_guide.py::test_static_guide_is_readable_without_authentication`
  fetches the route in a fresh, unauthenticated browser context and asserts the
  document renders, carries no real data and shows no app chrome.

The launcher page (`08_ingest_guide.py`) stays fully authenticated: it is the
only way an RA reaches the guide from inside the app, and it states plainly
that the guide is published as a static file.

The launcher link is built from `st.context.url`, which is the URL the browser
is using with the query string and fragment removed. Appending
`/app/static/ingest_guide.xml` therefore keeps any configured `baseUrlPath`
prefix intact. The E2E lane runs at the root path; the prefixed form is the
designed behaviour and is covered by
`test_launcher_builds_a_base_url_path_safe_link`.

### Generation

```bash
# rebuild the artifact
python script/build_ingest_guide_html.py

# fail when the committed artifact is stale (this is what CI runs)
python script/build_ingest_guide_html.py --check

# a different registered guide (see task-guide-architecture.md)
python script/build_ingest_guide_html.py --guide functional_analysis --check
```

`--check` rebuilds in memory and compares bytes; it never writes. The generator
adds no timestamp and no random value, so a rebuild from unchanged sources is
byte-identical. Both commands run the **same** gates (anchor allowlist, image
root, post-build document validation, XML well-formedness and the 5 MiB size
budget); `--check` only adds the on-disk byte comparison. Any `GuideError` is
reported on stderr and exits non-zero without writing an artifact. `--output` may
override the artifact path but must resolve inside the repository root and use
the `.xml` extension; the ingest guide's default output is
`neuconn_app/static/ingest_guide.xml`.

### Layout, sticky task index and theme

* the document uses the available width: a `max-width: 84rem` column with a
  `17.5rem` (280 px) sticky navigation column beside a flexible content column
  (`min-width: 0`, so nothing overflows);
* the **floating task index** is `position: sticky; top: 1rem` with
  `max-height: calc(100vh - 2rem); overflow-y: auto`, so the twelve tasks and
  the `Detailed reference` link stay reachable at any scroll position and the
  column scrolls on its own when it is taller than the viewport. It is a layout
  column, never an overlay, so it cannot cover the content;
* below `60rem` the index becomes a normal wrapped block
  (`position: static`, no height cap, `flex-wrap: wrap`), so a narrow or mobile
  viewport never gets horizontal overflow;
* **dark mode** follows `prefers-color-scheme` and is overridable with an
  accessible `Light / Dark / System` control (`role="group"`,
  `aria-label="Colour theme"`, `aria-pressed` on each button). The preference
  is stored in `localStorage` under `neuconn.ingestGuide.theme` and re-applied
  before the body renders. Screenshots are **not** inverted: they keep their
  original light pixels and are placed on a `--shot-surface: #ffffff` plate in
  dark mode;
* every interactive element has a visible `:focus-visible` outline, and the
  floating index links are ordinary keyboard-focusable anchors.

### Anchor namespaces

Both Markdown documents are merged into one page, so a bare GitHub heading slug
is **not** a safe identifier: the same heading text in both documents would
produce one id twice, and a same-document Markdown link could silently resolve
to the other document's section.

| Source document | Prefix | Example heading | Generated id |
|---|---|---|---|
| `docs/user/workflows/dicom-ingest-workflows.md` | `task-` | `## 1. Register a new participant and upload ses-01` | `task-1-register-a-new-participant-and-upload-ses-01` |
| `docs/user/workflows/dicom-ingest.md` | `ref-` | `## Quick issue index` | `ref-quick-issue-index` |
| shared, explicit | *(none)* | `What do you need to do?` section | `task-index` |

Link rewriting follows the document the link **lives in**, not the document it
points at:

| Markdown link | Rendered href |
|---|---|
| `[x](#slug)` inside `dicom-ingest-workflows.md` | `#task-slug` |
| `[x](#slug)` inside `dicom-ingest.md` | `#ref-slug` |
| `[x](dicom-ingest.md#slug)` | `#ref-slug` |
| `[x](dicom-ingest-workflows.md#slug)` | `#task-slug` |
| `[x](dicom-ingest.md)` / `[x](dicom-ingest-workflows.md)` | the namespaced document-title id |
| every `Back to task index` link | `#task-index` (never prefixed) |

Repeated headings inside one document still get the GitHub `-2`, `-3` … suffix,
scoped to that document. The two synthetic section headings use
`task-workflows-heading` and `detailed-reference-heading`, so they never collide
with the section ids `task-workflows` / `detailed-reference` or with a source
heading. A fragment that no heading provides is **not** silently dropped: it is
prefixed and handed to the post-build gate, which fails the build with the id it
would have needed.

### Heading structure

* the template owns the single `<h1>` (`DICOM ingest guide`); no source-document
  title competes with it;
* each `<section>` carries its own visible `<h2>` — `What do you need to do?`,
  `Task workflows`, `Detailed reference` — and an `aria-labelledby` pointing at
  that heading, so the `Detailed reference` navigation target has a heading of
  its own rather than only the demoted source document title;
* source headings inside the two content sections are demoted by
  `CONTENT_LEVEL_OFFSET = 2` and clamped at `<h6>`: a source `#` title becomes
  `<h3>`, `##` becomes `<h4>`, `###` becomes `<h5>`, `####` becomes `<h6>`. The
  task-index heading keeps its source level (`<h2>`) because it *is* the section
  heading;
* no level is skipped anywhere in the document.

### What the generator guarantees

* the page opens with the `What do you need to do?` task index; the twelve
  workflows follow, and the ~2000-line detailed reference comes last;
* every index row links to its workflow anchor, and every anchored heading
  carries a `Back to task index` link, so the index is always one click away;
* heading ids are namespaced per source document (see above), so a heading that
  exists in both documents keeps two distinct ids and every internal link
  resolves to the right one;
* cross-document Markdown links become in-page anchors; links to repository
  files (the capture harness, the capture manifest) become inert `<code>` path
  labels, so the artifact contains no unresolvable local link;
* every screenshot is embedded as a `data:image/png;base64,` URI; the artifact
  references no external stylesheet, script, font, image or CDN;
* code spans and fenced blocks are HTML-escaped, never re-formatted.

### Fail-closed build gates

The generator aborts with `GuideError` — it never emits a degraded guide — when
any of the following holds. Each gate is enforced by the generator itself, not
only by a test.

| Gate | Rule |
|---|---|
| Internal anchors | A fragment must match `[\w-]+`. Anything else (a quote, an angle bracket, an ampersand, whitespace, a path separator, a scheme) is refused, so a hostile anchor in the Markdown cannot break out of an `href`/`id` attribute. Accepted anchors are additionally written with `html.escape(..., quote=True)`. |
| Image sources | The source must be relative, and its **resolved** path must stay inside `docs/user/workflows/assets/dicom-ingest`. Traversal such as `assets/../../outside.png`, an absolute path, and a symlink that resolves outside the root are all refused **before** the file is read or embedded. |
| Screenshots | The resolved file must exist and carry a PNG signature. |
| Post-build document | After rendering, `validate_document()` re-reads the finished document: every `href` must be a `#fragment` that resolves to an `id` in the same document, every `id` must be unique, and every `src` must be an embedded `data:image/png;base64,` URI. An unresolved anchor, a duplicate id or a non-embedded resource aborts the build with a message naming the offending value. |
| Well-formed XML | `validate_well_formed()` parses the finished document with an XML parser. The artifact is served as `application/xml`, so an unescaped `&` or an unclosed void element would replace the whole guide with a browser XML error page. |
| Task index rows | The sticky navigation column is derived from the same parsed task-index table, so a row that links to an unknown anchor aborts the build with `unknown task anchor`. |
| Generated size | `enforce_size_budget()` refuses a finished document larger than `MAX_DOCUMENT_BYTES = 5 MiB` (5 242 880 bytes). The error names the actual size, the limit and the remedies: remove redundant image references from the two Markdown sources, optimise or crop the PNGs under `docs/user/workflows/assets/dicom-ingest/`, or raise `MAX_DOCUMENT_BYTES` after review. There is no runtime image de-duplication and no external hosting, so the budget is the only control. |

Because the post-build gate inspects the finished document, it also covers
anchors and links produced by the template (top navigation, section ids,
back-links), not only the ones the Markdown produced. `--check` runs the same
gates, so a stale, an invalid, a malformed **or** an over-budget artifact all
fail CI.

### Runtime behaviour

`08_ingest_guide.py` is an authenticated **launcher**. It never regenerates,
writes or uploads anything, and it no longer embeds the guide in a
`components.html` iframe. It renders one `st.link_button` whose URL is derived
from `st.context.url` plus `/app/static/ingest_guide.xml`, so the guide opens
as a full-height standalone document in a separate browser tab with no outer
Streamlit scrolling constraint. Navigation inside the guide uses one minimal
inline script (`scrollIntoView`) so anchors work without a page reload; every
anchor also has a real `href` for no-script contexts.

The launcher's link control is covered by a reviewed canonical help key,
`control.open_guide_in_new_tab`, whose consequence text states that the current
page stays open and that no project data is read or changed. No registry
exception was added.

### Maintenance rules

* change the Markdown, never the generated artifact;
* after changing a screenshot, re-run the generator and commit the artifact;
* keep the artifact under the 5 MiB budget; when it grows, remove redundant
  image references or optimise/crop the PNGs rather than raising the limit
  without review;
* keep `neuconn_app/static/` limited to the guide: everything under it is
  published without authentication;
* keep the inline CSS and script free of a bare `<` and `&`, and keep every void
  element self-closed, or the XML well-formedness gate will fail;
* `tests/test_ingest_guide_html.py` fails when the artifact is stale, when the
  retired `neuconn_app/docs/ingest_guide.html` reappears, when an index link or
  back-link does not resolve, when a heading id is not namespaced by its source
  document, when the document does not have exactly one `<h1>` or a visible
  `<h2>` per section, when the document is not well-formed XML, when the sticky
  index or theme control is missing or inaccessible, when an embedded image does
  not decode to the referenced PNG, when an external resource, a network call or
  an upload token appears, when the privacy scanner reports anything, when the
  artifact exceeds the size budget, and when any of the fail-closed build gates
  above is bypassed;
* `tests/e2e/test_ingest_guide.py` drives the real app in headless Chromium at
  1920×1080: direct `?ingest_page=Ingest%20Guide` launcher deep link after
  sign-in, opening the guide in a new tab, no iframe and full natural height,
  the twelve-task floating index still visible and keyboard reachable after a
  deep scroll, namespaced task and detailed-reference links, back to index,
  Light / Dark / System with the preference surviving a reload, the static
  route readable without authentication and free of real data, Dashboard →
  Ingest Guide → Dashboard with browser Back returning to the launcher, images
  loaded, no horizontal overflow, Dashboard default and invalid-page fallback
  preserved;
* changing the launcher page regenerates the A1 inventory and the A3 registries:
  `python script/generate_ui_page_inventory.py` and
  `python script/ui_help_registry.py --write --reviewer builder-reviewer`.

## Tests

```bash
pytest tests/ingest -q
pytest tests/e2e/test_ingest_e2e.py -q
```

The golden test is opt-in and uses the real sample subject and session configured through the test environment. It converts that sample into a temporary BIDS directory and compares DWI `.bval` files, BOLD `TaskName`, and fmap `IntendedFor` against the configured existing dataset.
