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
filters and the unresolved-case gate. Their status is not recomputed, but evidence
drift after a recorded decision still re-arms the stale-evidence gate.

`session_attempts.py` verifies project, subject, session, exact attempt ID, and
optional status before mutation. `commit_job(..., session_key=...)` checks the key
before staging and again under the session lock. Uncommit and recovery plans carry
`session_key` forward and revalidate the plan and current job before files move.
The parameter is optional for backward compatibility; existing unkeyed callers
retain their previous behavior. Compare Series and interactive identity sources
select subject/session first and an exact attempt second.

Identity Review augments the deduplicated Dashboard summary with exact
`identity_only` evaluations for every active post-commit attempt. The evaluations
reuse a shared PatientName context and skip BIDS protocol/coverage work. Case IDs
remain project/job/code based, so a newer resolved attempt cannot hide an older
open re-upload. Pre-commit-superseded and cancelled attempts remain excluded, and
`record_case_decision` still reloads the exact attempt/evidence before writing.
Only `review_ready` attempts may commit, and a newer active sibling must be
reviewed or explicitly cancelled before an older attempt is committed. Stored-key,
DICOM-key/history mismatches, mixed identities, and unavailable T1 checks are
strong conflicts requiring an administrator decision. Reassignment/swap marks T1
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
- The T1 identity failure and "unavailable" states block non-admin commits.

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

## Tests

```bash
pytest tests/ingest -q
pytest tests/e2e/test_ingest_e2e.py -q
```

The golden test is opt-in and uses the real sample subject and session configured through the test environment. It converts that sample into a temporary BIDS directory and compares DWI `.bval` files, BOLD `TaskName`, and fmap `IntendedFor` against the configured existing dataset.
