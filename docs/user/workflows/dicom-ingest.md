# DICOM Ingest (Longevity + Loneliness)

The DICOM ingest module converts scanner DICOMs to NIfTI with dcm2niix,
proposes BIDS filenames, runs a T1 identity check, and commits reviewed files
to the project's BIDS dataset.

## Login

The whole app requires a login. Accounts live in
`.neuconn/auth/users.yaml` at the project root.

On the login page you must choose a **Project**. The choice is accepted only if
the account is assigned to it; administrators can choose either project. A
project chosen explicitly at login becomes the initial active project.

```bash
python script/neuconn_users.py init --username admin
python script/neuconn_users.py add-user \
  --username ra1 --role ra --projects loneliness

# Let an RA choose between projects on the login page
python script/neuconn_users.py set-projects \
  --username ra1 --projects longevity,loneliness
```

`init` writes a one-time password. Delete the password file after the user has
signed in and changed it.

## Projects

The project selector switches between:

- **Longevity**: `<longevity-project>/bids`
- **Loneliness**: `<loneliness-project>/bids`

RAs only see their assigned project. Admins see both. Application code is shared;
each project's BIDS, DICOM inbox, ingest jobs, uploads, archives, backups, QC, and
derivatives remain under its own registered project root.

## Workflow

1. Open **Data Ingest → Dashboard** and review the current exceptions.
2. Open **Data Ingest → Participants**. Register every new participant with the
   guarded CSV/TSV import before attempting an upload.
3. Open **Data Ingest → Upload DICOM** and choose a registered participant and one
   of the sessions predefined for the active project. Each participant has one
   panel with side-by-side session buttons: 🔳 means no job, 🔄 means processing,
   🟡 means awaiting **Review & Commit**, ✅ means committed in BIDS, ➖ means
   not expected/withdrawn with upload disabled, and ❌ means
   the latest attempt failed. Combined icons such as ✅🟡 indicate committed data
   plus a newer re-upload awaiting review. The highlighted button is the selected
   upload target. Uploads always remain staged until an explicit Review & Commit;
   nothing is committed automatically. There is no **New subject** or **New session**
   action in Upload. Unregistered subjects
   and undefined sessions are rejected by small upload, batch upload, inbox import,
   reassignment, and commit.
4. Choose a source after the target is highlighted:
   - **Small browser upload** for one session ZIP or individual DICOM files
     (500 MB total); drag them to the box below the selector
   - **Large batch uploader** for direct whole-folder drag-and-drop
   - **Shared DICOM inbox** for full folders/sessions already on disk
5. Click **Start ingest**. The worker converts DICOMs to staged NIfTI and runs
   protocol, identity, and within-session image-similarity checks in the background.
   No BIDS files are committed at this stage.
6. Open **Review & Commit** when the job is ready.
7. Inspect the T1 identity panel and the series previews.
8. For each series, choose:
   - **Include**
   - **Exclude (bad)** — not copied to BIDS
   - **Import + flag Fail** — copied and marked in the QC database
9. Click **Commit to BIDS**.

The commit is blocked if any series still needs a decision, if the T1 identity
check fails, or if a target already exists and replacement was not explicitly
enabled. RAs and admins can enable **Allow replacing existing BIDS files**;
the old files are copied to `.neuconn/backups/<timestamp>/` first. Only admins
can override a failed T1 identity or DICOM data check.


## Large batch preflight

Selecting or dragging a folder into the standalone large uploader immediately runs
**metadata-only preflight**. Only relative paths and file sizes are sent; DICOM
pixel data and chunks are not uploaded. The results table shows each subject/
session, file count, size, and eligibility before **Start upload** can be enabled.

Preflight rejects the entire batch when any group is unregistered, uses an
undefined session, has a malformed `sub-*/ses-*` path, or is already uploaded.
Already uploaded means a committed BIDS session exists or an active/pending ingest
job exists (`created`, `queued`, `extracting`, `mapping`, `review_ready`, or
`committed`). Failed and cancelled attempts may be retried. Source DICOM inbox
folders are inputs and are not themselves treated as committed results.

All groups must pass before Upload is enabled. The same registration and duplicate
checks run again during `/api/init`, before any jobs or upload directories are
created, so participant/BIDS changes after preflight cannot bypass validation.

## Pair-first review workspace

**Review & Commit** now selects a **Subject / session** first and a conversion
**Attempt** second. Previous/Next moves through subject/session pairs, not merely
through job IDs. Attempt selectors preserve committed+newer-upload pairs, while
older partial or failed duplicates are superseded by committed BIDS. Session-first
deep links use `review_project`, `review_subject`, and `review_session`, with
optional `review_job` to select an exact attempt. Job-only `review_job` links
remain supported as compatibility aliases. The app verifies that the project,
subject/session, and attempt belong together and rechecks ownership when loading
the job. Invalid or superseded links show an explicit error, are cleared, and
leave the session queue usable; they never fall back to a different project or
an unrelated attempt.

Verify Identity evaluates every genuine active post-commit re-upload attempt
independently, not only the newest one. Queue rows and the open-case switcher show
the exact attempt ID plus upload time, source, status, and series count. A saved
protocol-recovery preparation note is shown when available. Review & Commit uses
the same current-attempt set, and **Open Identity Review** carries the exact
subject/session/attempt into the case page. A resolved decision on one attempt
never hides an open case on another; cancelled and pre-commit-superseded attempts
remain excluded. Exact attempt evaluations share one inbox/archive/job-name
evidence context to avoid repeated DICOM reads. Neither an opaque attempt ID nor
an NMI score is a substitute for the study record and image evidence.

The **Committed** queue and its count come from physical BIDS session directories,
not from `job.status`. A historical BIDS session without an ingest job remains
selectable and is shown without a fabricated attempt. Use **Committed BIDS
history** to preview guarded recovery into job metadata. A job marked committed
without a physical BIDS directory is instead an integrity discrepancy under
**All** and on the dashboard. Recovery remains administrator-only. Project-
authorized RAs and admins can uncommit with typed confirmation and the existing
derivative/HPC safeguards.

## Ingest exception dashboard

**Data Ingest → Dashboard** groups every current finding into four sections:

- **Missing sessions** — expected sessions that are absent, available only in the
  inbox, pending, processing, failed, committed, or explicitly not expected.
- **Identity mismatch** — low T1 similarity, PatientID/birth-date disagreement,
  PatientName spelling changes, mixed participant uploads, and duplicate scans.
- **Protocol mismatch** — missing/extra series and sequence-level volume,
  geometry, TR, phase-encoding, and DWI gradient checks. Results are grouped by
  sequence and show expected versus observed values.
- **Data integrity** — conversion failures, unresolved mappings, relevant DICOM
  instance gaps, and failed workers.
Use the scope, severity, and subject/session filters to build an RA worklist.
Older pending or failed duplicate jobs are superseded by a committed session; only
a genuinely newer re-upload (created after the commit) can appear beside committed
data. Identity issues with a current resolved decision are hidden from current
findings but remain available through **Verify Identity → Resolved** for audit.
Each pending item links directly to **Review & Commit** or the job log. **Open
next pending review** opens the safest workspace for the first currently filtered
issue. **Copy session link** opens a popover containing a project-scoped URL;
select and copy it manually. No clipboard permission or imaging-data access is
required. Identity findings also provide **Compare T1w** for session/attempt-aware
visual evidence and **Resolved history** for prior decisions. **Review & resolve
protocol** opens the exact session/attempt with the finding's sequence/code in
focus, expands affected series, and guides Exclude versus Import + flag Fail with
a reason. Save mapping decisions, then **Return to Dashboard** to recheck the
finding. **Open Protocol Rules** provides the reference protocol. Failed jobs
provide **Download log** and, where appropriate, **Remove & upload again** with
the existing backup, typed-confirmation, and derivative/HPC guards. When a
committed sequence was genuinely not acquired, **Accept as not acquired** offers
a separate documented deviation workflow instead of requiring replacement data.
**Recent jobs** is actionable: open Review & Commit, open/download logs, re-ingest,
or cancel an active job by status and role. Missing sessions can open **Upload
DICOM** with the subject/session prefilled. Admins can export the filtered list as
CSV. Project-authorized RAs can see DICOM PatientName
on identity rows and review pages to verify the study record. Birth dates remain
hidden, and names are not written to BIDS sidecars or `participants.tsv`.

PatientName is compared across pending jobs, committed identity history, and
available inbox DICOM headers. Case and punctuation differences are normalized;
other spelling differences produce a warning with the two session names shown
side by side. If either session lacks readable name metadata, the row explicitly
says **Not checked, not a match**. Inbox name lookups are cached using
session-directory signatures, so unchanged DICOMs are not reread.

Click **Rescan all checks** after uploading or committing data. Dashboard snapshots
are cached across browser sessions and reloads. Each render checks BIDS/job metadata
and the SQLite logical index revision; unchanged indexed loads do not traverse the
DICOM inbox/archive or rebuild the same findings. A throttled background process
refreshes external file changes while the current snapshot remains usable, and the
page reports when that refresh is running. Explicit Rescan performs an incremental
scan synchronously and forces a fresh summary. If the index is unavailable, the
legacy metadata-signature fallback remains safe.

Inbox/archive PatientName lookups use the private SQLite DICOM index when each
source is complete and clean, with the existing header/disk-cache reader as
fallback. Committed-session protocol findings are cached by current BIDS file
metadata and the protocol rules; unchanged sessions do not repeatedly load NIfTI
headers. Explicit Rescan recomputes those findings rather than trusting cached
results.
Dashboard metrics, coverage, findings, and CSV exports use the same keyed
inventory snapshot, so their statuses cannot disagree within one scan.
Upload and Review & Commit share the same project inventory cache and provide
**Rescan session status** / **Rescan sessions** controls. Use Rescan after a
background worker changes state or after another user modifies the project.
Protocol checks read NIfTI headers, JSON sidecars, and `.bval`/`.bvec` files;
they do not reread the full DICOM archive. A historical session without enough
metadata is **Not checked**, not assumed to pass. These dashboard findings do not
change the existing commit gates.

### Accepting genuinely missing acquisitions

For a committed session where a required sequence was genuinely not acquired or is
permanently unavailable, an authorized RA or admin can use **Dashboard → Protocol
mismatch → Accept as not acquired**. Enter a documented reason and type `ACCEPT`.
The action re-evaluates the current BIDS session before applying and rejects a
stale preview if the finding has changed.

Acceptance is specific to the project, subject, session, `protocol_series_missing`
code, sequence, and exact expected/observed values. It does not create placeholder
files, modify BIDS/DICOMs, mark the session as withdrawn, or weaken global protocol
rules. The current finding leaves the active worklist, while **Accepted missing
sequences** preserves the reason, actor, role, time, and evidence. Because this is
a session-level statement about acquisition reality, it also covers an identical
pending duplicate merged into that session; it never covers changed evidence or a
different sequence. A changed expected/observed finding reopens automatically;
unrelated sequences and findings are unaffected.

Records are written to `derivatives/qc/protocol_exceptions.tsv` with timestamped
backups and append-only `.neuconn/audit/protocol_exceptions.jsonl` audit events.
No ingest job or DICOM source is required, so this also supports historical
BIDS-only sessions. Missing data that might still be acquired should instead use
the supplemental-upload workflow; do not use acceptance merely to silence an
unknown or unresolved finding.

The same protocol finding reported for both a pending job and committed BIDS is
merged into one row with both sources shown. For committed identity issues,
project-authorized RAs and admins can use **Uncommit**: after a preview and typed
`UNCOMMIT` confirmation, the BIDS session is moved to a timestamped backup and
the original job returns to pending review. Uncommit is blocked when derivatives
or an active HPC workflow reference the session. DICOMs and the participant row
are preserved; QC and identity metadata are backed up as needed, and the audit
record identifies the actor and role.

Identity issues also provide **Remove & upload again** to project-authorized RAs
and admins. For pending jobs this cancels the job without changing BIDS; for
committed sessions it uses the same backup, typed confirmation, and derivative/
HPC checks as uncommit. After confirmation, Upload DICOM opens with the subject/
session prefilled so a replacement can be uploaded. Original DICOMs are
preserved.

Ingest page changes are synchronized with the URL. The browser Back button returns
to the previous NeuConn ingest page rather than leaving the app.

Expected sessions are configured per project in `config/projects.yaml` and are
mandatory for new ingest jobs. A project with no `expected_sessions` must be
configured before upload. The session count can differ between projects, and the
Participants page generates its coverage columns from this list.

For a missing follow-up after dropout, an administrator can use **Dashboard →
Missing sessions → Not expected (dropout)**. Select `withdrawn`, `not_expected`,
or `not_applicable` and enter a reason. The preview explains that BIDS and DICOM
files are not changed. Applying the action writes
`derivatives/qc/session_status.tsv`, creates a timestamped backup under the
project backup directory, and appends an audit record to
`.neuconn/audit/session_status.jsonl`. The session disappears from the current
missing-session worklist and its Upload button becomes **➖** and disabled. Small
upload, batch preflight/init, and inbox import also reject the target, so an
override added after the page opened cannot be bypassed. To review affected
participants, open **Participants → Current participant table**. The derived
**Not expected / withdrawn** column lists each affected session, status, and
reason; its filter shows only participants with such sessions. This display does
not add dropout metadata to BIDS `participants.tsv`.

Use **Dashboard → Not expected / withdrawn sessions → Restore expected** if a new
acquisition is genuinely planned. Restoration also creates a backup and audit
record, returns the session to the missing-session worklist, and re-enables
upload. The override does not delete or modify BIDS, DICOM, jobs, identity
history, or derivatives.

The underlying UTF-8 TSV format remains:

```text
participant_id	session_id	status	notes
sub-928	ses-02	not_expected	Synthetic example: no second visit in the study schedule
```

The same section also includes **BIDS sessions without a DICOM source**, which
lists committed sessions whose source DICOMs were not found in the inbox, archive,
or ingest-job sources. This identifies missing source data separately from missing
BIDS sessions.


## Identity review

**Verify Identity** offers **Identity cases** for the guided review queue and
**Interactive series comparison** for two selected BIDS or pending-job series.
Session-first links use `identity_project`, `identity_subject`, and
`identity_session`, with optional `identity_case`. Legacy case-only links remain
supported. The app verifies project/session/case ownership and clears invalid
links without opening an unrelated case. Interactive ingest sources are selected
as **subject/session → attempt → series**. The interactive mode preserves the
separate advanced **Compare Series** page.
It defaults to the same subject, **A = ses-01 T1w** and **B = ses-02 T1w**, using
run-01 when available. Another T1w run is selected if run-01 is absent; non-T1w
series are used only when no T1w image exists. User selections remain sticky.

For a T1w–T1w comparison, run the normal comparison first, then select
**Prepare interactive brain overlay**. Series A remains the grayscale reference;
Series B is brain-extracted with FSL BET and transformed using the existing 6-DOF
FLIRT result. The red Papaya overlay supports interactive slice browsing, opacity,
and intensity-threshold controls. This is visual evidence only: it does not change
the NMI score, identity decision, source NIfTIs, DICOMs, or BIDS files.

## Identity review details

**Data Ingest → Verify Identity** presents one identity question at a time.
Pending jobs appear before committed sessions. Each case guides the RA
through:

1. **Photos and brain match** — existing T1/NMI evidence and overlays. If no score
   exists, use **Compute cross-session T1w similarity** or **Compute within-session
   run similarity** in the case view. These on-demand checks write results and
   overlays without changing BIDS or commit state. Scores are supporting evidence,
   not automatic verdicts. T1 thresholds apply only to
   T1w–T1w; cross-modality and uncalibrated checks never auto-pass or exclude.
2. **Scan clock** — per-series acquisition start/end and gaps. The timeline uses
   `AcquisitionDateTime` first, then Acquisition/Series/Content time, with staged,
   archived, and inbox DICOMs as sources. Scanner-local acquisition time is kept
   separate from upload/commit time. A private per-project SQLite metadata index
   stores these timestamps after background indexing, so unchanged DICOM headers
   are not reread when cases are opened. The caption shows whether SQLite or the
   legacy scan fallback supplied the evidence and reports header-read errors when
   a timeline is partial.
3. **Scanner paperwork** — PatientName and identity differences across sessions.
4. **Reviewer decision** — nothing is preselected. Add a note of at least 10
   characters, then choose:
   - **Keep / confirm same participant** (strong conflicts require an admin or
     an authorized identity reviewer);
   - **Set flagged series aside** (pending jobs only, with specific candidates);
   - **Escalate / ask a senior** (remains unresolved and blocks commit).

An administrator can delegate strong-conflict review without granting full
administrator access:

```bash
python script/neuconn_users.py set-permissions --username <username> --permissions identity_confirm
```

Use `--permissions ""` to clear the account's optional capabilities. The user
must sign out and sign back in after either change. The permission also allows
the stored DICOM identity-key correction in **Review & Commit**; it does not
grant Settings, user management, re-ingest, or other administrator overrides.

Setting a series aside changes only its proposed mapping and refreshes the DICOM
checks. It does not delete DICOMs. The original finding disappears from current
work, but the resolved case remains available as read-only history under
**Resolved**, even after its issue is gone. Historical cases never participate in
commit gating or hide newer findings. **Remove & upload again** cancels the old
attempt: its decision remains in the append-only audit ledger, but the cancelled
attempt no longer reappears in the identity case queue. Committed sessions are
read-only and require a separate administrator backup/quarantine review.

Decisions are hash-chained in `.neuconn/audit/identity_review.jsonl` and bound to
the current mapping actions and check artifacts. If another page or upload changes
the evidence afterward, the case re-opens and commit is blocked again. Candidate
selection uses the target subject's PatientID or stored identity key, never DICOM
count alone. Admin identity overrides use a separate reason field and are written
to the ledger only after a successful commit. Do not enter PatientName, PatientID,
or birth dates in review notes.

**Data Ingest → Compare Series** retains the manual two-series comparator for
advanced, read-only use. Ingest evidence is selected as **subject/session →
attempt → series**, so the visible job ID is only attempt metadata. Its result is
invalidated when either selected file changes, its decision has no default, and
its audit record excludes raw PatientID and birth dates.

Interactive T1w overlays prefer **DeepBet** when `external_tools.deepbet_cli` is
configured; otherwise they use FSL BET `-B` (bias-field/neck cleanup). The binary
mask is registered with nearest-neighbour interpolation and applied after the
intensity-image transform. Automatic T1w display windows use the full-head
positive-voxel 99th percentile for the upper limits and an Otsu gray/white cutoff
within the registered brain mask for the overlay lower limit. Viewer-internal
controls for background range, overlay range, opacity, colormap and show/hide
redraw the existing Papaya viewer in place without a Streamlit rerun or image
reload. The controls sit above the image so they remain accessible when Papaya
resizes itself. The quick-validation viewer uses kiosk mode and hides the
world-space globe toggle, avoiding coordinate-mode shifts that are unrelated to
the identity comparison. Reviewers can still adjust the display manually. The interactive
brain-extracted overlay is available
only for T1w–T1w comparisons; DeepBet and this windowing rule are not applied to
unvalidated modalities such as T2w. Rigid registration is selected with
`ingest.t1_identity.registration_engine`; when set to `elastix`, the configured
`external_tools.elastix_python` runs fixed-seed Elastix with FLIRT as the reported
fallback. With `ingest.t1_identity.downsample_mm: 0.0`, registration and the static
comparison use the full-resolution inputs; a positive value uses FLIRT only for the
optional isotropic-resampling stage. The UI records the engine and resolution actually
used. The existing NMI thresholds were
calibrated with FLIRT and remain supporting evidence rather than an automatic
identity decision. These derivatives are visual-review evidence only; they do not
change the source images or NMI score.


## Within-session image similarity

New ingest jobs compute image evidence immediately after dcm2niix conversion and
before Review & Commit. The worker compares same-modality runs (T1w–T1w,
BOLD–BOLD within a task, and DWI b0–b0) and representative cross-modality pairs
against the first T1w. BOLD uses a mean time-series image and DWI uses mean b0.
Results and overlays appear under **Within-session image similarity** in Review &
Commit. These checks are review evidence only: modality-specific calibration is
still required before any automatic hard-fail threshold can be applied.

The feature is configured under `ingest.within_session_identity` (enabled,
per-pair timeout, downsampling, and maximum pair count). Older jobs without this
artifact are labelled as not computed rather than assumed to pass.

For previously committed BIDS data, use the resumable backfill:

```bash
python script/backfill_image_identity.py --project longevity           # dry run
python script/backfill_image_identity.py --project longevity --apply --max-workers 2
```

The backfill computes within-session metrics and all T1w run combinations for
every pair of committed sessions. Results are written under
`derivatives/qc/identity/<subject>/` and appear in the Identity Review case view.
Existing results are skipped unless `--force` is supplied. The backfill does not
change BIDS files or commit states.


## Expected MRI protocol

**Data Ingest → MRI Protocol** is a read-only reference generated from the active
project's mapping and protocol rules. It lists expected sessions, required
sequences and run counts, scanner SeriesDescription patterns, BIDS outputs,
volume/gradient checks, and automatically excluded series. The table can be
downloaded as CSV. Administrators can also use **Manage exclusion rules** to add
a SeriesDescription regex with backup and audit, then apply it to current pending
jobs. Matching DICOMs are preserved; the series are only excluded from BIDS.

Longevity and Loneliness therefore show different protocols: Longevity includes
five DWI runs, while Loneliness includes task fMRI and no configured DWI sequence.
Update the corresponding `config/ingest_rules_<project>.yaml` when the scanner
protocol changes; the reference page and dashboard checks then stay consistent.


## Participant table and grouping

**Data Ingest → Participants** is the required registration step before upload.
It shows the current table together with DICOM PatientName values from
pending/committed ingest metadata, available inbox DICOM headers, and committed
DICOM archives. The archive fallback fills names missing from older job metadata;
use **Refresh DICOM names** after new commits. The names are for verification only
and are not added to BIDS. A **Group summary** table
reports subject counts and percentages per group, including participants with no
group assigned. Session and **Both sessions**/**All sessions** columns are
generated from the project's configured session list and count committed BIDS
session directories; pending uploads are not included. The current participant
table shows the same per-participant coverage.

### Grid and pasted-table editing

**Edit grid** supports direct demographic-cell editing and new participant rows.
Existing participant IDs are validated as immutable, and deleting an original row
is rejected during preview. Use the migration/reassignment tools for intentional
ID changes. No change is written until the reviewer applies the displayed diff.

**Paste table** accepts a complete table copied from Excel or Google Sheets,
including its header row. Tab, comma, and semicolon delimiters are detected. New
columns with valid ASCII letter/digit/underscore headers are appended in their
pasted order. Existing participants omitted from the paste receive blank values
only in newly introduced columns; omitted columns and participants are not
deleted. Chinese and other Unicode values are preserved.

Both editors use the same validation, field-level change preview, backup, audit,
atomic write, and concurrent-change detection as file imports. Project-authorized
RAs and admins can apply these edits. DICOM PatientName and session coverage remain
read-only.

### CSV/TSV file import

RAs can upload a UTF-8 CSV, TSV, or semicolon-delimited file. Required columns
are `participant_id` and `group`; accepted aliases include `subject`,
`subject_id`, `grouping`, `arm`, and `condition`. Optional columns such as `Age`,
`Gender`, `name_en`, `name_zh`, `preferred_name`, and `notes` are supported.
Additional columns with letters, digits, and underscores in the header are also
accepted. Chinese and other Unicode text is preserved exactly in the uploaded
values. These optional name columns are study-provided metadata; they are not
inferred from DICOM headers.

The import is a guarded merge/update:

- omitted participants remain unchanged;
- blank optional cells preserve existing values;
- every participant must have a nonblank group;
- duplicate IDs, invalid IDs, invalid age/sex values, and duplicate columns are
  errors;
- existing group spelling/casing is reused, while new group labels are warnings;
- every old → new field change is shown before apply;
- apply creates a timestamped backup and an audit record;
- if someone else changes `participants.tsv` after the preview, apply is refused
  and a fresh preview is required.

Example:

```csv
participant_id,group,Age,Gender
001,Control,65,F
002,Walking,64,M
```


## Correcting a mapping

In **Review & Commit**, open the series row. The **BIDS mapping** section shows:

- **Suggested target** — the automatically generated path.
- **Modality folder** — `anat`, `func`, `dwi`, or `fmap`.
- **Target filename** — the BIDS filename without `.nii.gz`.

Change either field, click **Save mapping decisions**, then commit. The filename
must start with `sub-<subject>_ses-<session>_`, for example:

```
sub-101_ses-01_run-01_T1w
sub-101_ses-01_task-rest_bold
sub-101_ses-01_run-04_dwi
sub-101_ses-01_dir-AP_epi
```

To mark a series as bad, choose **Exclude (bad)** or **Import + flag Fail**.
Excluded series are not copied to BIDS. Flagged series are copied and written
to the QC database. Scouts, scanner reports, and scanner-derived DWI scalar maps
(such as FA, ADC, TRACEW, ColFA, and TENSOR) are excluded automatically and are
hidden from the mapping and preview lists by default. Enable **Show excluded /
unsupported series** to inspect them; no mapping decision is required.

For older pending jobs created before those rules were added, run:

```bash
python script/exclude_non_bids_series.py --project longevity          # dry run
python script/exclude_non_bids_series.py --project longevity --apply
```

The cleanup changes only unresolved pending-job mappings. It never overrides an
RA decision or modifies BIDS files.

RAs can correct mappings, enable replacement of matching BIDS targets with a
backup, commit within their assigned projects, and update `participants.tsv`
through the previewed Participants import. They cannot move existing BIDS files
to `bids_excluded` or override a failed T1 identity/DICOM data check; those
actions are administrator-only.


## Recovering historical committed BIDS sessions

**Review & Commit → Committed BIDS history** lists every committed BIDS session,
including historical sessions with no ingest-job metadata. Filter by subject or
session to find entries such as `sub-957` (a synthetic example).

For a BIDS-only entry, an administrator can select **Preview recovery**. The
preview reports the NIfTI series count, DICOM source availability, derivative
references, and active-HPC references. Type `RECOVER` to apply. The participant
must be registered and the session must be configured for the project.

Recovery creates a new committed ingest job with staged NIfTI copies and linked
source DICOMs, plus file-signature checks and an audit record. It does **not**
modify BIDS, inbox folders, or archived DICOMs. If no DICOM source exists,
recovery is still possible but identity verification is limited.

The recovered job can then use the existing **Migrate committed subject ID**
workflow or **Uncommit → reassign/swap → recommit**. Recovery does not bypass
those safeguards: derivative and active-HPC references still block the relevant
migration/uncommit actions until cleared.

## Wrong subject assignment

### Mixed participants in one folder

If a scanner export folder contains scans from two people, the job fails the
DICOM data check and **Series mapping** marks every foreign series with 🧬 and a
red notice. Exclude those series, then commit. Do not reassign the job: only
part of it is wrong.

### Swap two pending jobs before commit

When two uncommitted jobs were assigned to the wrong participants, open one job in
**Review & Commit** and expand **Swap subject with another pending job**. Select
the second `review_ready` job and click **Preview subject swap**. The preview shows
both DICOM PatientName values and their before/after subject/session assignments.
The jobs exchange subjects but retain their original sessions.

After verifying both identities, type `SWAP` and apply. Both jobs must still be
unchanged from the preview. The operation backs up both job records and mappings,
resets both T1 identity checks, refreshes DICOM data checks, and restores both jobs
if either update fails. BIDS files, inbox folders, and source DICOMs are not moved.
An audit record is written under the project's protected audit directory. Committed
sessions cannot use this function; they require the separate uncommit/migration
safeguards.

### Reassign one pending job before commit

Open the job in **Review & Commit**, expand **Reassign this job to a different
subject/session**, enter the correct IDs, confirm, and click **Reassign job**.
The destination participant must already be registered and the destination
session must be configured for the project. No BIDS files have been written yet,
so this only changes the pending job and its target filenames.

### After commit

Committed BIDS data needs a migration because subject IDs appear in directory
names, filenames, `participants.tsv`, QC keys, JSON sidecars, identity records,
and derivatives. RAs and admins can use the same migration flow in the UI with
a dry-run preview, typed `MIGRATE` confirmation, and a backup. The equivalent
CLI dry-run is:

```bash
python script/migrate_subject.py --project loneliness \
  --from-sub sub-012 --to-sub sub-013
```

Review the plan. If there are no conflicting derivative paths:

```bash
python script/migrate_subject.py --project loneliness \
  --from-sub sub-012 --to-sub sub-013 --apply
```

The tool backs up the raw BIDS subject, updates filenames and JSON strings,
`participants.tsv`, QC keys, and the identity registry. It **blocks apply** if
derivative files still reference the old subject ID; move or re-run those
derivatives separately.

### Duplicate uploads

The large batch uploader blocks committed BIDS sessions and active/pending jobs
during preflight. Small-upload replacement still requires the explicit **Allow
replacing existing BIDS files** checkbox and backups. Identical committed targets
are skipped, and older duplicate pending jobs are marked superseded. Raw DICOM
archives may still contain duplicate copies on disk.

## Shared inbox

Drop a session folder or ZIP into:

```
<longevity-project>/dicom/          # longevity
<loneliness-project>/dicom/         # loneliness
```

The web UI scans the inbox and copies the selected item into a private job
directory. The original inbox item is not moved or altered. The web inbox flow
treats one top-level item as one subject/session, so use the **Large batch
upload** link for a folder tree with several `sub-*/ses-*` children.

### Bulk import of an already-staged inbox

When a whole `sub-*/ses-*` tree is already on disk, queue it from the CLI
instead of clicking through the UI:

```bash
# preview only — prints one line per session and why it would be skipped
python script/import_inbox_batch.py --project loneliness

# queue the eligible sessions, two conversions at a time
python script/import_inbox_batch.py --project loneliness --apply --max-workers 2
```

The importer skips unregistered participants, undefined sessions, sessions that
are already in BIDS, and sessions that already have a job, so re-running it is
safe. It refuses a session whose DICOM `PatientID` disagrees
with the folder subject. Add `--include-identity-mismatch` to queue such a
session anyway: the job still fails the DICOM check, so commit stays blocked
until an administrator override with a written reason.

Imported jobs land in **Review & Commit** as pending, exactly like web-uploaded
jobs. Nothing is written to BIDS by the importer.

## T1 identity check

For longitudinal subjects, each new T1w is rigidly registered to the existing
T1w reference with FSL FLIRT. The check reports:

- **Pass** — NMI ≥ 1.12
- **Warn** — NMI 1.08–1.12; inspect the overlay
- **Fail** — NMI < 1.08; admin override required
- **Not applicable** — first session or no existing T1w reference

The thresholds were calibrated on the existing two-session subjects using 2 mm
resampling. The manifest records the score, thresholds, and FSL result.

A score at the scale ceiling (NMI ≈ 2.0) means the new T1w is pixel-identical to
a reference from a **different** session. Longitudinal rescans are never
identical, so this is reported as a failure: the upload is a duplicate of the
session already in BIDS and must not be committed as a new session.

### Stored identity key

The identity registry stores one key per subject, built from `PatientID` plus
birth date. Older subjects were registered with a name-inclusive key, so a
legitimate spelling change (for example `LIANG CHUN WA` vs `KIANG CHUN WAI`)
shows up as `DICOM identity hash differs from the stored key` even when the T1
overlay matches. Administrators can resolve this once per subject with
**🔑 Administrator: update the stored identity key** in the T1 panel: it requires
a written reason, rewrites the registry, and records the change in the job
directory as `identity_key_update.json`.

For existing jobs, a read-only-BIDS backfill can reconstruct hashed per-session
identity history from one staged DICOM header per series:

```bash
python script/backfill_identity_history.py --project loneliness          # dry run
python script/backfill_identity_history.py --project loneliness --apply
```

The backfill writes protected `.neuconn/identity/*_sessions.json`, job series
metadata, and pending-job identity-comparison files. PatientName is retained for
authorized RA verification but is never printed by the script. Raw PatientID and
birth dates are not saved. Legacy identity hashes are version-labelled and are
not compared as if they used the current PatientID+birth-date algorithm.

## Privacy

- DICOM source names are replaced with content hashes.
- The original-name map is admin-only under the job's `private/` directory.
- RA-visible pages, manifests, and logs show series descriptions, not source
  filenames.
- DICOM PatientName is visible only on authenticated, project-authorized ingest
  pages for identity verification. It is stored in protected job/identity
  metadata, not in BIDS sidecars or `participants.tsv`.
- Raw DICOMs are archived under `.neuconn/dicom_archive/` and are not served
  through the UI.
