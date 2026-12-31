# DICOM Ingest (Longevity + Loneliness)

The DICOM ingest module converts scanner DICOMs to NIfTI with dcm2niix,
proposes BIDS filenames, runs a T1 identity check, and commits reviewed files
to the project's BIDS dataset.

This page is the canonical, illustrated guide for the whole ingest module: the
numbered normal ingest path first, then one procedure for every user-actionable
problem the module can raise, then the technical reference.

## How to use this guide

If you are looking for "how do I do X", start with the task-based entry point
[`dicom-ingest-workflows.md`](dicom-ingest-workflows.md): it assembles the
procedures below into complete tasks, with starting state, decision branches and
expected final state. Come back here for the detail.

1. Follow [Normal ingest path](#normal-ingest-path) for a routine session.
2. When the app shows a message, a dashboard finding or a blocked control, find
   it in the [Quick issue index](#quick-issue-index) and follow that procedure.
3. Use the [Reference](#reference) sections for background, rules and CLI tools.

Every issue procedure uses the same five headings — **When you see this**,
**What it means**, **Steps**, **Expected result**, **If still blocked** — and
states the **role** that may act, the **commit gate** involved, and the
**data, backup and audit** consequences.

Machine-readable coverage of every user-facing message, its disposition and its
screenshot evidence is recorded in
[`assets/dicom-ingest/capture-manifest.json`](assets/dicom-ingest/capture-manifest.json).
The inventory is auditable and deliberately makes no claim of mathematical
completeness: it is a reviewed list of the messages this module raises today.

## About the screenshots

All screenshots on this page are **staged, synthetic demonstrations**.

* They were produced by the opt-in harness
  [`tests/e2e/ingest_doc_capture.py`](../../../tests/e2e/ingest_doc_capture.py),
  which reuses the isolated synthetic E2E lane: a from-scratch project, dynamic
  ports, controlled `HOME`/`XDG_*` roots, headless Chromium at 1920×1080.
* Every subject is synthetic (`sub-901`, `sub-902`, `sub-957`), every DICOM
  patient name is `SYNTHETIC^PATIENT^A` or `SYNTHETIC^PATIENT^B`, and no birth
  date exists anywhere in the staged data.
* Absolute paths visible inside a few screenshots belong to the harness staging
  root, not to a real project.
* The harness **stages only**. It never writes into `docs/`; promoting a staged
  capture into this folder is a separate manual step, and every promoted file is
  hash-recorded in the manifest.
* The captures show driven UI states on synthetic fixtures. They do **not**
  show a real dcm2niix conversion, a real FSL/Elastix registration or a real
  quarantine review: those paths stay quarantined in the E2E lane and are
  documented in prose instead.

## Quick issue index

| Code or symptom | Procedure |
|---|---|
| Sign-in refused, project not accepted | [Sign-in and project access](#sign-in-and-project-access) |
| "No user accounts are configured yet" / "No projects are configured" | [No accounts or projects configured](#no-accounts-or-projects-configured) |
| Import preview lists errors; "Resolve these errors before applying" | [Participant import and edit errors](#participant-import-and-edit-errors) |
| "participants.tsv changed after the preview" | [Participant table changed after the preview](#participant-table-changed-after-the-preview) |
| "… is not registered in …" / "… is not configured for project …" | [Unregistered subject or undefined session](#unregistered-subject-or-undefined-session) |
| "… is marked not_expected; upload is disabled" | [Session marked not expected](#session-marked-not-expected) |
| Upload refuses files, unsafe names, ZIP plus loose files, empty inbox | [Upload source problems](#upload-source-problems) |
| Preflight row "❌ Blocked" / "Resolve all preflight errors" | [Batch preflight blocked](#batch-preflight-blocked) |
| "Already uploaded: committed BIDS session exists" / "… ingest job … is …" | [Duplicate or already-uploaded session](#duplicate-or-already-uploaded-session) |
| `session_missing` — "Expected session has not been uploaded or committed" | [Missing session and dropout](#missing-session-and-dropout) |
| `identity_mixed_patients` — "more than one DICOM patient identity" | [Mixed participants in one upload](#mixed-participants-in-one-upload) |
| `identity_patient_id_mismatch`, `identity_name_mismatch`, `identity_name_not_checked`, `identity_birth_date_mismatch`, `identity_history_mismatch`, `identity_stored_key_mismatch`, `identity_dicom_key_mismatch` | [Identity metadata mismatch](#identity-metadata-mismatch) |
| `identity_t1_low`, `identity_t1_warn`, `identity_t1_unavailable`, `identity_duplicate_session` | [T1 identity score](#t1-identity-score) |
| "Interactive viewer unavailable", overlay/registration errors, "Within-session similarity has not been computed" | [Overlay, registration and similarity evidence](#overlay-registration-and-similarity-evidence) |
| "N identity case(s) still require a decision", "Evidence changed since this case was opened" | [Identity case still open at commit](#identity-case-still-open-at-commit) |
| `protocol_series_missing`, `protocol_series_extra` | [Protocol series count](#protocol-series-count) |
| `sequence_volume_mismatch`, `sequence_geometry_mismatch`, `sequence_voxel_size_mismatch`, `sequence_tr_mismatch`, `sequence_phase_encoding_mismatch` | [Protocol sequence parameters](#protocol-sequence-parameters) |
| `dwi_gradient_missing`, `dwi_gradient_count_mismatch` | [Protocol DWI gradients](#protocol-dwi-gradients) |
| "Accept as not acquired" / "Only a protocol_series_missing finding can be accepted" | [Accept a genuinely missing acquisition](#accept-a-genuinely-missing-acquisition) |
| "N series still need a decision", "enter a target filename", "must start with `sub-…_ses-…_`", "must not contain path separators" | [Mapping and target errors](#mapping-and-target-errors) |
| `integrity_conversion_failed`, `integrity_instance_gap`, `integrity_multiple_studies`, `integrity_mapping_unresolved`, `integrity_worker_failed` | [Conversion and data integrity](#conversion-and-data-integrity) |
| Job log, cancel, re-ingest, "No log yet" | [Jobs, logs and cancellation](#jobs-logs-and-cancellation) |
| "Attempt … is not available", "The selected attempt changed", "The invalid link was cleared" | [Review navigation and attempts](#review-navigation-and-attempts) |
| `committed_without_bids`, "BIDS sessions without a DICOM source" | [Committed without BIDS, or BIDS without a source](#committed-without-bids-or-bids-without-a-source) |
| Reassign, swap, migrate errors | [Reassign, swap and migrate](#reassign-swap-and-migrate) |
| **🔁 Run T1 identity check** / "No included T1w series is available for the check." | [Reassign, swap and migrate](#reassign-swap-and-migrate) |
| "Uncommit is blocked because derivatives reference this session", "… by an active HPC workflow" | [Uncommit and replacement guards](#uncommit-and-replacement-guards) |
| "Remove & upload again" | [Remove and upload again](#remove-and-upload-again) |
| "Preview recovery", "The BIDS session changed after the preview" | [Recover a historical committed session](#recover-a-historical-committed-session) |
| "The same file is selected twice", "A and B are from the same subject and session" | [Compare-series warnings](#compare-series-warnings) |
| "Manage exclusion rules", "Show excluded / unsupported series" | [Exclusion rules and unsupported series](#exclusion-rules-and-unsupported-series) |
| `import_inbox_batch.py` skips, "refuses a session whose DICOM PatientID disagrees" | [Bulk inbox import](#bulk-inbox-import) |
| `st.exception` traceback or an unexpected error banner | [Unexpected errors and tracebacks](#unexpected-errors-and-tracebacks) |

## Login

The whole app requires a login. Accounts live in
`.neuconn/auth/users.yaml` at the project root.

On the login page you must choose a **Project**. The choice is accepted only if
the account is assigned to it; administrators can choose either project. A
project chosen explicitly at login becomes the initial active project.

![Sign-in form with the Project selector set to the Longevity project, a username entered, an empty password field and the Sign in button](assets/dicom-ingest/01-login-project.png)

*Sign-in form: the project must be chosen explicitly before signing in. Synthetic demo data.*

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

## Longevity and Loneliness differences

The application code, the workflow and every procedure on this page are shared.
The two projects differ only in their registered configuration:

| | Longevity | Loneliness |
|---|---|---|
| Expected sessions | `ses-01`, `ses-02` | `ses-01`, `ses-02` |
| Resting-state BOLD | 1 run, 480 volumes | 1 run, 750 volumes |
| Task fMRI | not configured | 1 run, 750 volumes |
| DWI | 5 runs, gradients required | no DWI sequence configured |
| Field maps | `dir-AP_epi` and `dir-PA_epi` | `dir-PA_epi` only |
| T1w / T2w | 2 T1w runs, 1 T2w | 2 T1w runs, 1 T2w |

Screenshots on this page use the **Longevity** protocol as the visual example.
When you work in Loneliness, expect different sequence labels, different volume
counts and no DWI rows in the protocol reference and on the dashboard. Update
`config/ingest_rules_<project>.yaml` when a scanner protocol changes so the
reference page and the dashboard checks stay consistent.


## Normal ingest path

These twelve steps take one session from scanner export to committed BIDS.
Nothing is written to BIDS until step 11.

### 1. Sign in and choose the project

Open the app, choose **Project → Longevity**, enter your username and password,
and click **Sign in**. See [Login](#login) and [Projects](#projects) for account
setup. If sign-in is refused, use
[Sign-in and project access](#sign-in-and-project-access).

### 2. Check the dashboard

Open **Data Ingest → Dashboard**. The header shows the active project and the
**Rescan all checks** control; the tiles below count subjects with BIDS, BIDS
sessions, inbox items and active sessions.

![Dashboard header for the Longevity project with the page caption and the Rescan all checks button](assets/dicom-ingest/02-dashboard-header.png)

*Dashboard header and Rescan control. Synthetic demo data.*

![First two dashboard summary tiles, Subjects with BIDS and BIDS sessions](assets/dicom-ingest/03-dashboard-metrics.png)

*The first two of four summary tiles; Inbox items and Active sessions continue to the right. Synthetic demo data.*

Use the scope, severity and subject/session filters under **Checks requiring
attention** to build your worklist, and the **Dashboard section** radio to move
between *Missing sessions*, *Identity mismatch*, *Protocol mismatch*, *Data
integrity* and *Recent jobs*. Click **Rescan all checks** after uploading or
committing data.

### 3. Register participants (preview, then apply)

Open **Data Ingest → Participants**. New participants must exist here before any
upload can start. Use **CSV / TSV import** (or **Edit grid** / **Paste table**),
review the diff, tick the confirmation and apply.

![Import preview heading and the left half of the diff table showing participant_id, Action and Field](assets/dicom-ingest/08a-participants-import-diff-left.png)

*Import preview, left half of the diff table. Synthetic demo data.*

![Right half of the same diff table showing the Old and New columns](assets/dicom-ingest/08b-participants-import-diff-right.png)

*Import preview, right half of the same table with the old and new values. Synthetic demo data.*

![Confirmation checkbox that must be ticked before the participant update can be applied to participants.tsv](assets/dicom-ingest/08c-participants-import-confirm.png)

*Confirmation required before apply. Synthetic demo data.*

### 4. Choose the subject and session

Open **Data Ingest → Upload DICOM**. Each participant has one panel with
side-by-side session buttons; the highlighted button is the upload target.

![Upload page with two participant panels, each showing its two session buttons with status icons](assets/dicom-ingest/09-upload-session-buttons.png)

*Subject/session buttons: ✅ committed, 🟡 awaiting review, 🔳 not uploaded. Synthetic demo data.*

The legend above the panels explains every icon, including the combined states:

![First legend column: Not uploaded and Processing](assets/dicom-ingest/10a-upload-status-legend-not-uploaded.png)

*Session status legend, first column. Synthetic demo data.*

![Second legend column: Awaiting Review & Commit and Committed in BIDS](assets/dicom-ingest/10b-upload-status-legend-review.png)

*Session status legend, second column. Synthetic demo data.*

![Third legend column: Latest attempt failed, Not expected / withdrawn and BIDS session missing](assets/dicom-ingest/10c-upload-status-legend-blocked.png)

*Session status legend, third column. Synthetic demo data.*

### 5. Choose an upload source

Pick one of the three sources:

- **Browser upload (ZIP or DICOM files)** for one session ZIP or individual
  DICOM files (500 MB total);
- **Large batch upload** — the standalone uploader for whole-folder drag and
  drop, which runs a metadata-only preflight first;
- **Shared DICOM inbox** for folders already on disk under the project's
  `dicom/` directory.

![Data source radio with Browser upload selected, the browser drop zone, the guidance caption and the disabled Start ingest button](assets/dicom-ingest/11-upload-data-source.png)

*Data source selection and the Start ingest control. Synthetic demo data.*

### 6. Start ingest and wait for processing

Click **Start ingest**. The worker converts DICOMs to staged NIfTI and runs
protocol, identity and within-session image-similarity checks in the background.
No BIDS files are committed at this stage. The upload panel refreshes itself; use
**Rescan session status** if another user changed the project.

### 7. Open pair-first review and pick the attempt

Open **Data Ingest → Review & Commit**. Choose the **Subject / session** pair
first and the conversion **Attempt** second; **◀ Previous** / **Next ▶** move
through pairs, not through job IDs.

![Review and Commit queue filter, subject/session selector, previous/next navigation and the attempt selector with the attempt context label](assets/dicom-ingest/13-review-pair-attempt.png)

*Pair-first review: the attempt selector carries status, upload time, source and attempt ID. Synthetic demo data.*

### 8. Check identity, within-session evidence and previews

Read the **DICOM data checks** and **T1 identity check** panels, then the
**Within-session image similarity** block and the series **Preview**.

![DICOM data checks panel with a passing status and the T1 identity check panel showing a warning-band score with thresholds](assets/dicom-ingest/14-review-identity-evidence.png)

*DICOM data checks and the T1 identity warning band. Synthetic demo data.*

### 9. Decide each series: Include, Exclude or Flag

Open each series row and choose **Include**, **Exclude (bad)** or
**Import + flag Fail**, and add a reason.

![Series mapping section with a collapsed included series and an expanded series that still needs a decision, showing the review action, reason field and BIDS mapping controls](assets/dicom-ingest/15-review-series-mapping.png)

*Series mapping: the unresolved series (❓) blocks commit until it is decided. Synthetic demo data.*

### 10. Save mapping decisions

Click **💾 Save mapping decisions**. Saving writes the decisions to the job,
refreshes the DICOM data checks and recomputes the identity comparison.

### 11. Pass the commit gates

Review & Commit scopes single-job identity checks to the selected subject so
the check stays fast, and shows a brief `Checking identity review status…`
spinner before rendering **Commit to BIDS**. Every gate must be clear before
**Commit to BIDS** becomes available.

- If T1 status is `warn`, decide the open `identity_t1_warn` case in
  **Verify Identity** and tick **I inspected the registered T1 overlay**.
- **Allow replacing existing BIDS files (backed up first)** is shown on all
  uncommitted sessions (including brand-new sessions). Leave it **unchecked**
  for new sessions, and only tick it when intentionally overwriting existing
  BIDS files; replaced files are copied to `.neuconn/backups/<timestamp>/`
  first.
- Administrators **and** valid, enabled RA/analyst accounts explicitly granted
  `identity_confirm` can update the stored identity key (when the key-update
  panel is shown for `warn`/`fail` stored-key mismatch; when T1 is
  missing/unavailable, the key-update panel is not shown for anyone — use the
  commit-area T1-unavailable override instead) and override a duplicate session
  (`identity_duplicate_session`, NMI ≥ 1.98 matching another session), a failed
  or unavailable T1 check (`identity_t1_low` / `identity_t1_unavailable`), or
  failing DICOM `data_checks` using an explicit confirmation checkbox and
  non-PHI reason (audited in `commit_overrides.jsonl`, `manifest.json`, and
  `auth.jsonl`). Detection is never weakened: duplicate-session and low-NMI
  results remain `"fail"`. Plain RAs and analysts **without**
  `identity_confirm`, disabled accounts, and stale-session demotions remain
  strictly blocked on both UI and backend. Only administrators can use
  **Administrator override: commit despite unresolved identity cases**.

![Commit area showing the unresolved-series warning, the T1 warning-band confirmation, the replacement checkbox, the open identity case error and the disabled Commit to BIDS button](assets/dicom-ingest/16-review-commit-gates.png)

*Commit gates: commit stays disabled until every gate is cleared. Synthetic demo data.*

### 12. Confirm the committed state

After a successful commit the session moves to the **Committed** queue, and the
dashboard coverage shows it as committed in BIDS.

![Review and Commit queue filtered to Committed, showing the committed subject/session pair and its committed attempt](assets/dicom-ingest/17-committed-queue.png)

*Committed queue: physical BIDS presence, not job status, defines this queue. Synthetic demo data.*

## Issue procedures

Each procedure below is self-contained. Roles are stated per procedure: **RA**
means a project-authorized research assistant, **admin** means an administrator.
An **analyst** account has the same ingest and QC permissions as an RA, plus
the analysis categories the project exposes; it never gains an
administrator-only action. **Identity reviewer** means an administrator, or a
valid, enabled RA/analyst account explicitly granted the `identity_confirm`
capability; the role alone is never enough, and the grant is re-checked against
the current account when the change is applied.

### Sign-in and project access

**When you see this:** "Choose a project before signing in.", "Your account does
not have access to that project.", "Invalid username or password.", "This account
is disabled.", "Too many failed attempts. Try again later." or
"Enter both username and password."

**What it means:** sign-in needs an explicit project, an existing account and an
account that is assigned to that project. Repeated failures lock the account
temporarily.

**Steps:**

1. Choose **Project** first; the login form rejects a submission without one.
2. Check that the account is assigned to the project you chose. RAs see only
   their assigned project; admins can choose either.
3. Re-enter the credentials. If the account was created with `init`, use the
   one-time password file and change it after the first sign-in.
4. If the account is locked, wait for the configured lockout window
   (`auth.lockout_minutes` in `projects.yaml`) and try again.

**Expected result:** the app opens with the chosen project active and the
sidebar shows **Signed in as …**.

**If still blocked:** an administrator must create or re-assign the account
(`python script/neuconn_users.py add-user …` / `set-projects …`).

- **Role:** any user; account changes are administrator-only.
- **Commit gate:** none — sign-in happens before any ingest state exists.
- **Data, backup and audit:** no ingest data is touched; sign-in events are
  written to the audit log.

![Sign-in form with the project chosen and a username entered](assets/dicom-ingest/01-login-project.png)

*Sign-in form. Synthetic demo data.*

### No accounts or projects configured

**When you see this:** "No user accounts are configured yet." or "No projects
are configured. Ask an administrator to check projects.yaml."

**What it means:** the project has no `.neuconn/auth/users.yaml` with accounts,
or the registry lists no projects, so the app cannot authenticate anyone.

**Steps:**

1. Run `python script/neuconn_users.py init --username admin` in the project
   root to create the first account.
2. Confirm `projects.yaml` (or `NEUCONN_PROJECTS_CONFIG`) defines at least one
   project with a label, root, config, `bids_dir`, `dicom_dir` and
   `expected_sessions`.
3. Restart the app and sign in.

**Expected result:** the login form appears with a project selector.

**If still blocked:** check the path printed under the message; the users file
must be readable by the app process.

- **Role:** administrator.
- **Commit gate:** none.
- **Data, backup and audit:** no ingest data is changed. No screenshot is
  provided: this state requires an account-less project, which the capture
  harness cannot stage without removing the accounts every other capture needs.

### Participant import and edit errors

**When you see this:** "Resolve these errors before applying:" followed by a
list, for example "Missing required participant_id column", "Missing required
group column", "Row N: duplicate participant …", "Row N: group is required for
…", "Row N: invalid Age …", "Row N: Gender/Sex must be M, F, or Other", "Invalid
column name …", "Duplicate column after normalization: …", "Column N has an
empty header.", "Row deletion is not allowed.", "Existing participant ID … is
locked." or "New columns must be added through Paste table, not the grid".

**What it means:** the proposed participant table is invalid, so nothing is
written. Registration is a precondition for upload.

**Steps:**

1. Fix the source file or grid cell and preview again. Required columns are
   `participant_id` and `group`; aliases `subject`, `subject_id`, `grouping`,
   `arm` and `condition` are accepted.
2. Keep every participant's group non-blank, and keep participant IDs unique.
3. Do not delete original rows in the grid; use the migration tools for
   intentional ID changes.
4. Apply only after the diff shows exactly the changes you intend.

**Expected result:** the preview shows no errors, **Apply participant update**
becomes available after the confirmation checkbox, and the table is rewritten
with a timestamped backup.

**If still blocked:** the error list is authoritative; an administrator cannot
bypass it. Re-export the source table and preview again.

- **Role:** project-authorized RA or admin.
- **Commit gate:** none directly, but an unregistered participant blocks every
  upload, batch preflight, inbox import, reassignment and commit.
- **Data, backup and audit:** apply creates a timestamped backup and an audit
  record; a preview writes nothing.

![Import preview diff table, left half](assets/dicom-ingest/08a-participants-import-diff-left.png)

*Import preview, left half of the diff table. Synthetic demo data.*

![Right half of the same diff table showing the Old and New columns](assets/dicom-ingest/08b-participants-import-diff-right.png)

*Import preview, right half of the same table. Synthetic demo data.*

![Confirmation checkbox that must be ticked before the participant update can be applied to participants.tsv](assets/dicom-ingest/08c-participants-import-confirm.png)

*Confirmation gate. Synthetic demo data.*

### Participant table changed after the preview

**When you see this:** "participants.tsv changed after the preview. Upload and
preview again." or "The pasted content changed. Preview it again."

**What it means:** someone else changed the participant table (or the pasted
content) after your preview, so the displayed diff no longer describes what
would be written.

**Steps:**

1. Re-upload or re-paste the same content and preview again.
2. Review the new diff; another user's change is included in it.
3. Apply only if the new diff is still correct.

**Expected result:** the apply control becomes available again.

**If still blocked:** if the table keeps changing, coordinate with the other
user before applying; concurrent edits are never merged silently.

- **Role:** project-authorized RA or admin.
- **Commit gate:** none.
- **Data, backup and audit:** the refusal writes nothing; a successful apply
  creates a backup and an audit record.

![Import preview diff table that has to be regenerated after a concurrent change](assets/dicom-ingest/08a-participants-import-diff-left.png)

*The preview that must be regenerated. Synthetic demo data.*

![Confirmation checkbox that must be ticked before the participant update can be applied to participants.tsv](assets/dicom-ingest/08c-participants-import-confirm.png)

*The confirmation that follows a fresh preview. Synthetic demo data.*

### Unregistered subject or undefined session

**When you see this:** "… is not registered in …/participants.tsv. Open
Participants and add the participant before uploading.", "… is not configured
for project … Expected sessions: …" or "Project … has no expected_sessions
configured."

**What it means:** ingest targets must already exist. New subjects and new
sessions are never created from Upload DICOM.

**Steps:**

1. Add the participant on **Data Ingest → Participants** and apply the preview.
2. Use only a session from the project's configured session list.
3. If the project has no session list, an administrator must configure
   `expected_sessions` in `projects.yaml` before any upload.

**Expected result:** the subject/session button appears on **Upload DICOM** and
preflight reports the group as eligible.

**If still blocked:** an administrator checks `projects.yaml` and the
participant table; the same checks run again during `/api/init`, so a change
made after preflight cannot bypass them.

- **Role:** RA or admin; project configuration is administrator-only.
- **Commit gate:** blocks job creation, so nothing can reach commit.
- **Data, backup and audit:** no job, upload directory or BIDS file is created.

![Batch preflight table with blocked groups and their reasons](assets/dicom-ingest/12-batch-preflight.png)

*The same validation is shown per group in the batch preflight. Synthetic demo data.*

### Session marked not expected

**When you see this:** "… is marked not_expected; upload is disabled until an
administrator restores the session." or the ➖ session button.

**What it means:** an administrator recorded that this session is withdrawn, not
expected or not applicable, so it is excluded from the expected-session list.

**Steps:**

1. Confirm with the study record whether a new acquisition is really planned.
2. If it is, an administrator uses **Dashboard → Not expected / withdrawn
   sessions → Restore expected**.
3. Re-open **Upload DICOM** and confirm the session button is enabled again.

**Expected result:** the session returns to the missing-session worklist and
upload is possible again.

**If still blocked:** only an administrator can restore an override.

- **Role:** administrator for the override; RA or admin to upload afterwards.
- **Commit gate:** blocks job creation for that subject/session.
- **Data, backup and audit:** restoration creates a backup and an audit record
  and does not delete or modify BIDS, DICOMs, jobs, identity history or
  derivatives.

![Third legend column showing that the Not expected / withdrawn icon means upload disabled](assets/dicom-ingest/10c-upload-status-legend-blocked.png)

*The ➖ icon means upload is disabled. Synthetic demo data.*

### Upload source problems

**When you see this:** "Browser uploads are limited to 500 MB total. Use the
shared DICOM inbox for full sessions.", "Large browser upload detected…", "No
files were selected.", "Upload either one ZIP or individual DICOM files, not
both.", "Unsafe uploaded filename: …", "No usable DICOM files were received.",
"No items found in `<dicom_dir>`." or "Inbox upload target already exists: …".

**What it means:** the chosen source cannot produce a usable job directory.

**Steps:**

1. For a whole session folder, use **Large batch upload** or the shared inbox
   instead of the browser box.
2. Send either one ZIP or individual DICOM files — never both.
3. Rename files that contain path separators or unsafe characters; source names
   are replaced by content hashes, so the original name is not needed.
4. For the shared inbox, place the session folder directly under the project's
   `dicom/` directory and rescan.

**Expected result:** **Start ingest** becomes available and a new staged job is
created.

**If still blocked:** inspect **Jobs & History** for the failed attempt; use
**Remove & upload again** if the job directory is unusable.

- **Role:** RA or admin.
- **Commit gate:** blocks job creation.
- **Data, backup and audit:** the original inbox item is never moved or altered;
  raw DICOMs are archived under `.neuconn/dicom_archive/` and are not served
  through the UI.

![Data source radio, browser drop zone and the disabled Start ingest button](assets/dicom-ingest/11-upload-data-source.png)

*Upload source selection. Synthetic demo data.*

### Batch preflight blocked

**When you see this:** a preflight row marked "❌ Blocked", "Resolve all preflight
errors", "Batch uploads require a sub-*/ses-* path.", "Already uploaded: …",
"… is not registered in …", "… is not configured for project …" or "Missing or
invalid upload link. Generate a new link from the NeuConn app."

**What it means:** preflight validates path metadata only — relative paths and
file sizes. No DICOM pixel data and no chunks are uploaded. Any blocked group
blocks the whole batch.

**Steps:**

1. Read the reason on the blocked row: unregistered subject, undefined session,
   malformed `sub-*/ses-*` path, or already uploaded.
2. Fix the folder layout (`sub-<ID>/ses-<session>/…`) or register the
   participant, then re-select the folder.
3. If the link is missing or expired, use **Refresh batch upload link** on
   **Upload DICOM** and open the new link.
4. Start the upload only when every group shows "✅ Eligible".

**Expected result:** **Start upload** becomes enabled and the batch is queued.

**If still blocked:** the same registration and duplicate checks run again
during `/api/init`, so a change made after preflight cannot bypass them; fix the
underlying data instead.

- **Role:** RA or admin.
- **Commit gate:** blocks job creation for the whole batch.
- **Data, backup and audit:** preflight uploads nothing; a blocked batch creates
  no job and no upload directory.

![Batch preflight table with two blocked groups and their reasons](assets/dicom-ingest/12-batch-preflight.png)

*Preflight reasons are shown per group. Synthetic demo data.*

### Duplicate or already-uploaded session

**When you see this:** "Already uploaded: committed BIDS session exists at …",
"Already uploaded: ingest job … is review_ready. Open Jobs & History or Review &
Commit instead of creating a duplicate.", "Newer attempt … is active for this
session." or "Identical committed targets are skipped".

**What it means:** a committed BIDS session or an active/pending ingest job
already exists for that subject/session. Failed and cancelled attempts may be
retried; `created`, `queued`, `extracting`, `mapping`, `review_ready` and
`committed` may not.

**Steps:**

1. Open **Review & Commit** for the existing attempt instead of uploading again.
2. If the new data really supersedes the old upload, discard the active attempt
   first. A project-authorized RA or admin can use **Remove & upload again** on
   a **pending** attempt, which cancels that job without changing BIDS. The
   **Cancel job** control on **Jobs & History** and in **Recent jobs** is
   administrator-only.
3. For a genuine re-upload after a commit, use the small upload with **Allow
   replacing existing BIDS files**, or **Remove & upload again**.

**Expected result:** exactly one current attempt per subject/session.

**If still blocked:** raw DICOM archives may still contain duplicate copies on
disk; that is expected and is not a duplicate BIDS session.

- **Role:** RA or admin for **Remove & upload again** on a pending attempt;
  **Cancel job**, **Re-ingest** and **Retry conversion worker** are
  administrator-only.
- **Commit gate:** an older attempt cannot be committed while a newer active
  attempt exists.
- **Data, backup and audit:** replacement copies the old files to
  `.neuconn/backups/<timestamp>/` first.

![Batch preflight rows blocked as already uploaded](assets/dicom-ingest/12-batch-preflight.png)

*Duplicate targets are blocked during preflight. Synthetic demo data.*

### Missing session and dropout

**When you see this:** a dashboard row with `session_missing` and "Expected
session has not been uploaded or committed." or a 🔳 session button.

**What it means:** the session is expected for the project but has no DICOM inbox
item, no active job and no committed BIDS directory.

**Steps:**

1. Check whether the data exists: **Upload DICOM**, the shared inbox, or
   **Jobs & History**.
2. If the data exists, use **Prepare upload** on the row to open Upload DICOM
   with the subject/session prefilled.
3. If the session will genuinely not be acquired, an administrator uses
   **Not expected (dropout)** and records a reason.

**Expected result:** the session leaves the missing-session worklist, either by
being uploaded or by a documented override.

**If still blocked:** a session marked not expected shows ➖ and cannot be
uploaded until an administrator restores it.

- **Role:** RA or admin to upload; administrator for the override.
- **Commit gate:** none — a missing session is a coverage finding, not a commit
  gate.
- **Data, backup and audit:** the override writes
  `derivatives/qc/session_status.tsv`, a timestamped backup and an audit record;
  BIDS and DICOM files are not changed.

![Dashboard missing-session row showing the subject/session, severity, code, message and expected/observed values](assets/dicom-ingest/04-dashboard-missing-session.png)

*Missing-session evidence. Synthetic demo data.*

![Action column of the same missing-session row with Prepare upload and Not expected (dropout)](assets/dicom-ingest/05-dashboard-missing-session-actions.png)

*Missing-session actions. Synthetic demo data.*

![Not-expected panel header naming the subject and session and explaining that BIDS and DICOM files are not changed](assets/dicom-ingest/21a-issue-not-expected-header.png)

*Not-expected override header. Synthetic demo data.*

![Not-expected panel controls: reason category, required reason and the disabled apply button](assets/dicom-ingest/21b-issue-not-expected-controls.png)

*Not-expected override controls. Synthetic demo data.*

### Mixed participants in one upload

**When you see this:** "This upload contains multiple PatientName values. Verify
the study record and exclude any series belonging to another participant.",
"These series belong to a different DICOM patient identity than the rest of this
job: …", a 🧬 series row, or `identity_mixed_patients` on the dashboard.

**What it means:** the scanner export folder contains scans from more than one
person. Only part of the job is wrong.

**Steps:**

1. Open the job in **Review & Commit** and read the foreign-series alert.
2. For each 🧬 series, choose **Exclude (bad)** and record a reason.
3. Click **Save mapping decisions** and re-check the DICOM data checks.
4. Do **not** reassign the job: reassignment would move the correct series too.

**Expected result:** the foreign-series alert disappears and the DICOM data check
can pass.

**If still blocked:** if the whole folder belongs to another participant, use
**Remove & upload again** and upload the correct export.

- **Role:** RA or admin; if the check still fails, an administrator or
  authorized identity reviewer (`identity_confirm`) override with a written
  non-PHI reason is required (plain RAs without `identity_confirm` remain
  blocked).
- **Commit gate:** a failed DICOM identity/data check blocks commit.
- **Data, backup and audit:** excluding a series changes only the proposed
  mapping; no DICOM is deleted.

![Dashboard identity row for the mixed-participant upload showing the subject and session, the fail severity, the identity_mixed_patients code and both recorded patient names](assets/dicom-ingest/18-issue-mixed-patients.png)

*Mixed-participant finding. Synthetic demo data.*

![Foreign series row header with the 🧬 marker, the series description and its proposed BIDS target](assets/dicom-ingest/19a-issue-foreign-series-row.png)

*The foreign series row. Synthetic demo data.*

![Review action control of the foreign series row, still set to Include](assets/dicom-ingest/19b-issue-foreign-series-action.png)

*Change this review action to Exclude (bad). Synthetic demo data.*

![Reason field and BIDS mapping controls of the same foreign series row](assets/dicom-ingest/19c-issue-foreign-series-mapping.png)

*Reason and mapping fields for the same row. Synthetic demo data.*

### Identity metadata mismatch

**When you see this:** `identity_patient_id_mismatch` ("DICOM PatientID does not
match the target subject ID."), `identity_name_mismatch` (two session names shown
side by side), `identity_name_not_checked` ("Not checked, not a match"),
`identity_birth_date_mismatch`, `identity_history_mismatch`,
`identity_stored_key_mismatch` / `identity_dicom_key_mismatch` ("DICOM identity
hash differs from the stored key"), or a stored-key caution message
("This T1w appears to duplicate another session. Updating the stored identity key…",
"DICOM identity/data checks failed. Updating the stored identity key…",
"T1 image identity did not pass. Updating the stored identity key…") or
fresh-account denial ("Your account is no longer authorized to update a stored
identity key in this project…").

**What it means:** the scanner paperwork disagrees with the study record. Case
and punctuation differences are normalised; other spelling differences are
warnings, not automatic failures. A missing name is reported as *not checked*,
never as a match.

**Steps:**

1. Open the finding from the dashboard or **Review & Commit**, and compare the
   names, the scan clock, and the T1 overlay if a score exists.
2. If a stored identity key mismatch is flagged (including legacy stored-key
   mismatch jobs whose Best NMI is in the pass or warn band — the status badge
   may still show ❌ Fail or ⚠️ Warn because of the stored-key mismatch) and
   DICOM `data_checks` pass, update the stored key **first** in
   **Review & Commit** → **T1 identity check**: an identity reviewer expands
   **🔑 Identity reviewer: update the stored identity key**, enters a brief
   non-PHI reason, ticks **I confirm these DICOM identifiers belong to this
   participant**, and clicks **Update identity key**. This rewrites
   `t1_identity.json` and clears the stored-key mismatch code and cached
   summaries (without clearing duplicate-session blocking).
3. Open **Verify Identity** (or click **Open Identity Review**) and decide
   every open case still on this attempt (including any `identity_t1_warn` case
   or co-existing metadata/history case): choose an outcome, write a brief
   non-PHI evidence note of at least 10 characters (never enter patient names,
   PatientIDs or birth dates), and click **Save decision**.
4. Return to **Review & Commit**: if T1 status is `warn`, ensure the open
   `identity_t1_warn` case is decided in **Verify Identity** and tick
   **I inspected the registered T1 overlay**. If a T1 failure/duplicate/
   unavailable status or failing DICOM `data_checks` remains active, an
   authorized identity reviewer (`identity_confirm`) or administrator ticks the
   matching override checkbox (**Identity reviewer override: import despite T1
   identity failure**, **Identity reviewer override: T1 identity check
   unavailable**, or **Identity reviewer override: import despite DICOM
   data-check failure**) and enters a non-PHI override reason. Wait for the
   brief `Checking identity review status…` check to finish and confirm every
   gate is clear; then click **Commit to BIDS**.

**Expected result:** the stored-key mismatch clears (when updated), every
remaining open case is resolved (leaving the current worklist and remaining
readable under **Verify Identity → Resolved**), and commit is unblocked once
every gate (including any required explicit override checkbox and non-PHI
reason) is clear.

**If still blocked:** a strong identity conflict requires an identity-reviewer
decision (an administrator, or a valid, enabled RA/analyst account explicitly
granted `identity_confirm`). Authorized identity reviewers (`identity_confirm`)
and administrators can also update the stored identity key (when the panel is
shown for `warn`/`fail` stored-key mismatch; when T1 is missing/unavailable,
the key-update panel is not shown for anyone — use the commit-area
T1-unavailable override instead) and commit with an explicit audited override
checkbox and non-PHI reason when T1 detects a duplicate session
(`identity_duplicate_session`, NMI ≥ 1.98 matching another session), when T1 NMI
fails (`identity_t1_low`) or is missing/unavailable, or when DICOM `data_checks`
failed (for example, `PatientID` mismatch). Duplicate-session and low-NMI
failures remain active in `t1_identity.json` (never silently turned into
`"pass"`). Plain RAs and analysts **without** `identity_confirm`, disabled
accounts, and stale-session demotions remain strictly blocked on both UI and
backend. Never enter patient names, PatientIDs or birth dates in review notes
or override reasons.

- **Role:** RA or admin; the stored-key update, strong-conflict confirmation,
  and explicit audited overrides for `identity_duplicate_session` (NMI ≥ 1.98),
  `identity_t1_low` / missing-or-unavailable T1 (where the key-update panel is
  not shown for anyone — use the commit-area T1-unavailable override instead),
  and failing DICOM `data_checks` require an administrator or the explicit
  `identity_confirm` grant (the role alone is not enough). Committing despite
  unresolved identity cases stays strictly administrator-only.
- **Commit gate:** an open identity case blocks commit.
- **Data, backup and audit:** decisions are hash-chained in
  `.neuconn/audit/identity_review.jsonl`; the key update writes
  `identity_key_update.json` in the job directory.

![Identity dashboard row for a committed session with the severity, code, message, per-session names and observed score](assets/dicom-ingest/06-dashboard-identity-issue.png)

*Identity finding evidence. Synthetic demo data.*

![Identity case header with the open-case switcher, the case question, per-session names and the attempt/evidence caption](assets/dicom-ingest/22-issue-identity-case-header.png)

*Identity case context. Synthetic demo data.*

### T1 identity score

**When you see this:** `identity_t1_low` (fail), `identity_t1_warn` (warning
band), `identity_t1_unavailable` ("T1 identity could not be computed.
Administrator or authorized identity reviewer review is required."), "T1
identity is in the warning band. Inspect the overlay before importing." or
`identity_duplicate_session` (NMI ≥ 1.98 matching another session).

**What it means:** the new T1w was rigidly registered to the existing reference.
Pass is NMI ≥ 1.12, warn is 1.08–1.12, fail is < 1.08. A score at or above 1.98
means the upload is a duplicate of a reference from a **different** session; it
is preserved even when a stored-key mismatch is also present and must not be
committed as a new session unless an authorized identity reviewer or
administrator records an explicit audited override.

**Steps:**

1. Inspect the registered overlay in **Verify Identity** or **Compare T1w**.
2. For a warning (`identity_t1_warn`), decide the open `identity_t1_warn` case
   in **Verify Identity** and tick **I inspected the registered T1 overlay** on
   Review & Commit before clicking **Commit to BIDS**.
3. For a failure (`identity_t1_low`) or missing/unavailable T1
   (`identity_t1_unavailable`), correct the assignment (reassign, swap or remove
   & upload again), or have an administrator or authorized identity reviewer
   (`identity_confirm`) record the matching override checkbox and a non-PHI
   reason before clicking **Commit to BIDS**.
4. For a duplicate session (`identity_duplicate_session`, NMI ≥ 1.98 matching
   another session), do not commit blindly; remove the attempt and upload the
   correct session, or have an administrator or authorized identity reviewer
   (`identity_confirm`) record **Identity reviewer override: import despite T1
   identity failure** with a non-PHI reason after verifying the evidence.

**Expected result:** commit is unblocked after a documented decision (and an
explicit audited override checkbox + non-PHI reason when required).

**If still blocked:** plain RAs and analysts **without** `identity_confirm`,
disabled accounts, and stale-session demotions **cannot** update the stored
identity key or commit when T1 detects a duplicate session
(`identity_duplicate_session`, NMI ≥ 1.98 matching another session), when T1 NMI
fails (`identity_t1_low`) or is missing/unavailable (when T1 is
missing/unavailable, the key-update panel is not shown for anyone — authorized
identity reviewers use the commit-area T1-unavailable override instead), or when
DICOM `data_checks` failed. Authorized identity reviewers (`identity_confirm`)
and administrators can override those three checks with a confirmation checkbox
and a non-PHI written reason (recorded in `commit_overrides.jsonl`,
`manifest.json`, and `auth.jsonl`).

- **Role:** RA or admin; overrides and stored-key updates for duplicate-session,
  low, unavailable T1 (where the key-update panel is not shown for anyone —
  authorized identity reviewers use the commit-area T1-unavailable override
  instead), and failing DICOM `data_checks` require an administrator or an
  enabled account granted `identity_confirm`. Plain RAs without
  `identity_confirm` remain strictly blocked.
- **Commit gate:** a failed or unavailable T1 identity blocks commit.
- **Data, backup and audit:** the manifest records the score, thresholds and FSL
  result; an override is written to the ledger only after a successful commit.

![T1 identity check panel showing a warning-band score with its thresholds](assets/dicom-ingest/14-review-identity-evidence.png)

*T1 identity warning band. Synthetic demo data.*

![Commit area showing the T1 warning-band confirmation and the identity-case gate](assets/dicom-ingest/16-review-commit-gates.png)

*The commit gates that depend on the T1 result. Synthetic demo data.*

### Overlay, registration and similarity evidence

**When you see this:** "Interactive viewer unavailable: …", "Could not compute
cross-session T1w similarity: …", "Could not compute within-session similarity:
…", "No saved image-similarity score is available. Use the compute buttons
below.", "Within-session similarity has not been computed for this older job.",
"No eligible within-session comparisons were found.", "Configured DeepBet
executable is not available", "FSL FLIRT is not available.", "Neither DeepBet nor
FSL BET is available for brain extraction." or "The configured ITK-Elastix Python
interpreter is not available."

**What it means:** the optional image-evidence tools are missing, misconfigured
or failed. These checks are supporting evidence only; they never change BIDS,
the NMI score or the identity decision.

**Steps:**

1. Use **Compute cross-session T1w similarity** / **Compute within-session run
   similarity** in the case view if no score exists.
2. For older jobs, run the resumable backfill:
   `python script/backfill_image_identity.py --project longevity --apply`.
3. If a tool is unavailable, an administrator checks `external_tools` in the
   project config (`fsl_dir`, `deepbet_cli`, `elastix_python`).
4. Continue the review with the metadata and scan-clock evidence.

**Expected result:** scores and overlays appear, or the case is decided on the
remaining evidence with that limitation noted.

**If still blocked:** the interactive brain-extracted overlay is available only
for T1w–T1w comparisons; it is never applied to unvalidated modalities.

- **Role:** RA or admin; tool configuration is administrator-only.
- **Commit gate:** none — these checks do not gate commit.
- **Data, backup and audit:** results are written under
  `derivatives/qc/identity/<subject>/`; no BIDS file and no commit state changes.

No screenshot is provided for this procedure: the interactive overlay and the
registration engines (FSL flirt/BET, DeepBet, Elastix) are quarantined in the
synthetic E2E lane and cannot be exercised by the capture harness.

### Identity case still open at commit

**When you see this:** "N identity case(s) still require a decision. Open
**Verify Identity** before committing.", "Evidence changed since this case was
opened. Rescan before deciding.", "A strong identity conflict requires an
administrator or an authorized identity reviewer.", "A review note of at least
10 characters is required.", "Do not enter PatientName in the audit note…",
"Committed sessions are read-only; request an admin quarantine review." or "No
specific series can be set aside for this case."

**What it means:** commit is blocked until every active open or escalated
identity case on the current attempt has a decision that still matches the
current evidence. Review & Commit scopes single-job identity checks to the
selected subject (fast) and shows a brief `Checking identity review status…`
spinner before rendering **Commit to BIDS**. Previously resolved or vanished
`escalate` or `confirmed_same` cases no longer create invisible stale commit
blockers; only a `set_aside` decision requires explicit re-handling if evidence
changes after the original issue cleared.

**Steps:**

1. Open **Verify Identity** (the **Open Identity Review** button on the commit
   gate takes you to the exact case).
2. Choose an outcome — **Keep / confirm same participant**, **Set flagged series
   aside** or **Escalate / ask a senior** — and write a non-PHI note of at least
   10 characters describing the evidence, never identifiers.
3. Click **Save decision** and return to **Review & Commit**.
4. Wait for the brief `Checking identity review status…` check to finish. If
   an active case's evidence changed after the decision (or a vanished
   `set_aside` case's evidence changed), rescan and decide again.

**Expected result:** the open-case error disappears and commit becomes
available.

**If still blocked:** an escalated case keeps blocking commit until it is
resolved. An administrator can instead tick **Administrator override: commit
despite unresolved identity cases** on Review & Commit and enter an override
reason of at least 10 characters; the override is written to the ledger only
after a successful commit. A committed session is read-only and needs a separate
administrator backup/quarantine review.

- **Role:** RA or admin; strong conflicts require an identity reviewer (an
  administrator, or a valid, enabled RA/analyst account explicitly granted
  `identity_confirm`).
- **Commit gate:** blocks commit.
- **Data, backup and audit:** decisions are hash-chained and bound to the current
  mapping actions and check artifacts; setting a series aside changes only its
  proposed mapping and deletes no DICOM.

![Outcome radio with Keep / confirm same participant, Set flagged series aside and Escalate / ask a senior](assets/dicom-ingest/23a-issue-identity-case-outcomes.png)

*Decision outcomes. Synthetic demo data.*

![Evidence note filled with a short reason and the still-disabled Save decision button](assets/dicom-ingest/23b-issue-identity-case-note.png)

*Evidence note; Save decision stays disabled until an outcome is chosen. Synthetic demo data.*

![Commit gate listing the identity cases that still require a decision](assets/dicom-ingest/16-review-commit-gates.png)

*The identity-case commit gate. Synthetic demo data.*

### Protocol series count

**When you see this:** `protocol_series_missing` ("T1w: 1 expected series
missing.") or `protocol_series_extra` ("… expected N series, found M."), usually
with **Missing expected series: …** on Review & Commit.

**What it means:** the converted job does not contain the expected number of
series for one sequence label. This is a review finding; it does not change the
commit gates.

**Steps:**

1. Open the finding with **Review & resolve protocol**; the exact session,
   attempt, sequence and code are carried into Review & Commit.
2. Inspect the affected series and decide: **Exclude (bad)** for wrong or
   unsupported data, or **Import + flag Fail** with a documented reason for an
   acceptable deviation.
3. Click **Save mapping decisions**, then **Return to Dashboard** and recheck the
   finding.
4. If the sequence was genuinely not acquired, use
   [Accept a genuinely missing acquisition](#accept-a-genuinely-missing-acquisition).

**Expected result:** the finding leaves the current worklist after the mapping is
saved and the dashboard is rechecked.

**If still blocked:** **Open Protocol Rules** shows the reference protocol;
update `config/ingest_rules_<project>.yaml` when the scanner protocol changes.

- **Role:** RA or admin.
- **Commit gate:** none — protocol findings are review findings.
- **Data, backup and audit:** mapping decisions are written to the job; the
  original DICOMs are preserved.

![Dashboard protocol row for a committed session showing the sequence, the protocol_series_missing code, the message and the expected/observed counts](assets/dicom-ingest/20a-issue-protocol-finding.png)

*Protocol finding row. Synthetic demo data.*

### Protocol sequence parameters

**When you see this:** `sequence_volume_mismatch`, `sequence_geometry_mismatch`,
`sequence_voxel_size_mismatch`, `sequence_tr_mismatch` or
`sequence_phase_encoding_mismatch`, with expected and observed values.

**What it means:** one converted series differs from the configured sequence
rule (volume count, matrix/geometry, voxel size, TR or phase-encoding
direction).

**Steps:**

1. Open the finding with **Review & resolve protocol** and read the expected
   versus observed values.
2. Decide per series: **Exclude (bad)** if the data is wrong or unsupported, or
   **Import + flag Fail** with a documented reason if the deviation is
   acceptable.
3. Save the mapping decisions and recheck the dashboard.

**Expected result:** the finding is resolved with a documented decision.

**If still blocked:** if the scanner protocol genuinely changed, an
administrator updates `config/ingest_rules_<project>.yaml` so the reference page
and the dashboard checks stay consistent.

- **Role:** RA or admin; rules changes are administrator-only.
- **Commit gate:** none.
- **Data, backup and audit:** decisions are stored with the job; flagged series
  are copied to BIDS and written to the QC database.

![Dashboard protocol row for the sequence and code under review](assets/dicom-ingest/20a-issue-protocol-finding.png)

*The same protocol row is used for sequence-parameter findings. Synthetic demo data.*

### Protocol DWI gradients

**When you see this:** `dwi_gradient_missing` or `dwi_gradient_count_mismatch`.

**What it means:** a DWI run has no `.bval`/`.bvec` gradients, or the gradient
count does not match the volumes. Longevity expects five DWI runs; Loneliness has
no configured DWI sequence.

**Steps:**

1. Open the finding with **Review & resolve protocol** and inspect the affected
   DWI series.
2. Exclude the run if the gradients are genuinely missing, or flag it with a
   documented reason if the data is usable.
3. Save the mapping decisions and recheck the dashboard.

**Expected result:** the finding is resolved and the remaining DWI runs keep
their gradients.

**If still blocked:** check that the conversion produced `.bval`/`.bvec` files;
a failed conversion is reported separately as
[Conversion and data integrity](#conversion-and-data-integrity).

- **Role:** RA or admin.
- **Commit gate:** none.
- **Data, backup and audit:** no BIDS file is modified by a review decision.

![Dashboard protocol row for the sequence and code under review](assets/dicom-ingest/20a-issue-protocol-finding.png)

*The same protocol row is used for DWI gradient findings. Synthetic demo data.*

### Accept a genuinely missing acquisition

**When you see this:** **Accept as not acquired** on a committed protocol row, or
"Only a protocol_series_missing finding can be accepted with this action.",
"The protocol finding changed after the preview. Rescan and review it again.",
"Acceptance currently requires a committed physical BIDS session.", "A documented
reason is required." or "Protocol acceptance requires an RA, analyst or admin role."

**What it means:** a required sequence was genuinely not acquired or is
permanently unavailable. Acceptance is a documented session-level statement, not
a placeholder file.

**Steps:**

1. Open **Dashboard → Protocol mismatch** and use **Accept as not acquired** on
   the `protocol_series_missing` row.
2. Enter a documented reason and type `ACCEPT`.
3. The action re-evaluates the current BIDS session before applying and rejects a
   stale preview.

**Expected result:** the finding leaves the active worklist and appears under
**Accepted missing sequences** with reason, actor, role, time and evidence.

**If still blocked:** do not use acceptance to silence an unknown or unresolved
finding; use the supplemental-upload workflow if the data might still be
acquired.

- **Role:** authorized RA or admin.
- **Commit gate:** none — acceptance does not weaken any commit gate.
- **Data, backup and audit:** records are written to
  `derivatives/qc/protocol_exceptions.tsv` with timestamped backups and
  append-only `.neuconn/audit/protocol_exceptions.jsonl` events. It creates no
  placeholder files and does not modify BIDS or DICOMs.

![Action column of a committed protocol row with Review & resolve protocol, Open Protocol Rules and Accept as not acquired](assets/dicom-ingest/27-issue-accept-not-acquired.png)

*Accept-as-not-acquired action. Synthetic demo data.*

### Mapping and target errors

**When you see this:** "N series still need a decision before commit.", "Series
N: enter a target filename.", "Series N: the filename must not contain path
separators.", "Series N: the filename must start with `sub-<ID>_ses-<session>_`.",
"Series N: <path safety error>", "Mapping has an empty target path.", "Duplicate
target in commit plan: …", "Target already exists and will not be overwritten: …"
or "Unsafe target path for …".

**What it means:** the proposed BIDS target is incomplete, unsafe, duplicated or
already present in BIDS.

**Steps:**

1. Decide every unresolved series (❓) first.
2. Correct the **Modality folder** and **Target filename** so the filename starts
   with `sub-<subject>_ses-<session>_` and contains no path separators or `..`.
3. Click **Save mapping decisions**.
4. If a target already exists, enable **Allow replacing existing BIDS files
   (backed up first)** so the old files are copied to a timestamped backup
   first. Leave it unchecked for a new session.

**Expected result:** the commit plan is valid and **Commit to BIDS** becomes
available.

**If still blocked:** only an administrator can move existing BIDS files to
`bids_excluded`; RAs correct mappings and enable replacement instead.

- **Role:** RA or admin; `bids_excluded` moves are administrator-only.
- **Commit gate:** unresolved series, empty/duplicate/unsafe targets and
  unreplaced existing targets all block commit.
- **Data, backup and audit:** replacement copies the old files to
  `.neuconn/backups/<timestamp>/` before writing.

![Series mapping with an unresolved series and the BIDS mapping controls](assets/dicom-ingest/15-review-series-mapping.png)

*Mapping controls and the unresolved-series state. Synthetic demo data.*

![Commit gate showing that unresolved series still block commit](assets/dicom-ingest/16-review-commit-gates.png)

*The unresolved-series commit gate. Synthetic demo data.*

### Conversion and data integrity

**When you see this:** `integrity_conversion_failed` ("Series N (…) could not be
converted."), `integrity_instance_gap` ("Series N (…) has M missing DICOM
instance(s)."), `integrity_multiple_studies` ("The upload contains N different
studies."), `integrity_mapping_unresolved`, `integrity_worker_failed` ("The
ingest worker failed. Open the job log for details."), `integrity_dicom_failure`
or "dcm2niix failed for series …".

**What it means:** conversion or the DICOM set itself is incomplete. These are
integrity findings; unresolved mappings and failed DICOM checks also block
commit.

**Steps:**

1. Open the job log (**Download log** on the dashboard row or **Jobs &
   History**) and read the converter output.
2. For an instance gap, decide whether the series is still usable
   (**Import + flag Fail** with a reason) or must be excluded.
3. For a conversion failure, exclude the series or **Remove & upload again** with
   a corrected export.
4. For a failed worker, use **Re-ingest** (admin) when the source is available.

**Expected result:** the integrity finding is resolved or documented, and the
commit gates are clear.

**If still blocked:** a failed DICOM identity/data check still blocks commit
until an administrator or authorized identity reviewer (`identity_confirm`)
override with a written non-PHI reason.

- **Role:** RA or admin; re-ingest is administrator-only, and check overrides
  require an administrator or an enabled account granted `identity_confirm`.
- **Commit gate:** failed DICOM identity/data checks and unresolved mappings
  block commit; instance gaps and multiple studies are warnings.
- **Data, backup and audit:** excluding a series deletes no DICOM; raw DICOMs
  stay archived under `.neuconn/dicom_archive/`.

![Commit gates showing the unresolved-series warning and the disabled commit button](assets/dicom-ingest/16-review-commit-gates.png)

*Commit gates after an integrity or mapping problem. Synthetic demo data.*

### Jobs, logs and cancellation

**When you see this:** "No ingest jobs yet.", "No log yet.", "Could not read job
status: …", "The worker failed. Open Jobs & History to inspect the log.",
"Cannot start a worker for job status …" or "A worker is already running for this
job."

**What it means:** the job list or the worker state prevents a new run.
Cancelling a job, re-ingesting a failed job and **Retry conversion worker** are
administrator-only actions; an RA sees the same controls disabled and labelled
"(admin required)".

**Steps:**

1. Open **Data Ingest → Jobs & History** and select the job.
2. Read or download the log. Any project-authorized user can do this.
3. To stop an active attempt, an administrator uses **Cancel job** on
   **Jobs & History** (for `queued`, `extracting` and `mapping` jobs) or in the
   dashboard's **Recent jobs** list. Cancelling does not change BIDS.
4. To run a failed job again, an administrator uses **Retry conversion worker**
   on **Jobs & History**, or **Re-ingest** on the dashboard row when the DICOM
   source is still available.

**Expected result:** the job leaves the active list or a new attempt starts.

**If still blocked:** a worker that is already running must finish or be
cancelled before another attempt can start. **Cancel job** on **Jobs & History**
and in **Recent jobs** is administrator-only; a project-authorized RA can
instead discard a **pending** attempt with **Remove & upload again**, which
cancels that job without changing BIDS.

- **Role:** RA or admin may read logs and use **Remove & upload again** on a
  pending attempt; **Cancel job**, **Re-ingest** and **Retry conversion worker**
  are administrator-only.
- **Commit gate:** a failed or cancelled attempt cannot be committed.
- **Data, backup and audit:** cancellation leaves BIDS untouched and keeps the
  job record for audit.

![Review and Commit queue filter and attempt selector](assets/dicom-ingest/13-review-pair-attempt.png)

*Attempts are selected per subject/session pair. Synthetic demo data.*

### Review navigation and attempts

**When you see this:** "Attempt … is not available for … The invalid attempt link
was cleared; select an attempt manually.", "The selected attempt changed or no
longer belongs to this project/subject/session. Reload the session before taking
any action.", "… The invalid link was cleared; select a subject/session
manually.", "No visible ingest attempt is available for this session.", "This job
has no series summary yet." or "This historical session has no ingest-job
attempt."

**What it means:** the deep link or the stored selection no longer matches the
project/subject/session/attempt ownership. The app never falls back to an
unrelated attempt.

**Steps:**

1. Select the **Subject / session** pair and then the **Attempt** manually.
2. If the session has no job but has BIDS data, use **Committed BIDS history** to
   preview guarded recovery.
3. If the job has no series summary, inspect **Jobs & History** for a failed
   worker.

**Expected result:** the correct attempt opens and its controls are usable.

**If still blocked:** superseded or invalid links are cleared by design; reload
the session rather than retrying the old URL.

- **Role:** RA or admin; recovery is administrator-only.
- **Commit gate:** none directly, but actions on the wrong attempt are refused.
- **Data, backup and audit:** nothing is written by a cleared link.

![Pair and attempt selectors in Review & Commit](assets/dicom-ingest/13-review-pair-attempt.png)

*Pair-first selection. Synthetic demo data.*

### Committed without BIDS, or BIDS without a source

**When you see this:** `committed_without_bids` ("BIDS session missing despite a
committed job record"), "Committed BIDS session is missing: …", "BIDS sessions
without a DICOM source (N)" or "Every committed BIDS session has an available
DICOM source."

**What it means:** either a job is marked committed but the physical BIDS session
directory is absent (an integrity discrepancy), or a committed session's source
DICOMs were never found in the inbox, archive or job sources.

**Steps:**

1. For a job marked committed without BIDS, inspect **Jobs & History** and the
   backup directory, then use **Remove & upload again** or recovery.
2. For a session without a DICOM source, confirm whether the raw data is still
   required; recovery is still possible but identity verification is limited.
3. Re-run **Rescan all checks** after any repair.

**Expected result:** the discrepancy leaves the dashboard after the repair.

**If still blocked:** recovery remains administrator-only.

- **Role:** RA or admin for inspection; administrator for recovery.
- **Commit gate:** none.
- **Data, backup and audit:** repairs use the existing backup, typed-confirmation
  and derivative/HPC guards.

![BIDS sessions without a DICOM source expander with the left half of its table, showing Subject and Session](assets/dicom-ingest/28a-issue-bids-without-source-sessions.png)

*BIDS sessions without a DICOM source, left half of the table. Synthetic demo data.*

![Right half of the same table showing the Status column](assets/dicom-ingest/28b-issue-bids-without-source-status.png)

*Right half of the same table. Synthetic demo data.*

### Reassign, swap and migrate

**When you see this:** "This job is already committed. Use the committed-subject
migration tool instead.", "Cannot reassign a job with status …", "Choose two
different ingest jobs.", "The two jobs already have the same subject assignment.",
"Job … changed after the preview. Preview again.", "Source and target subject IDs
are identical.", "Target subject already exists: …", "Target file already
exists: …", "… already exists in participants.tsv." or "Derivative files still
reference the old subject ID. Move/rename or re-run preprocessing before
migrating raw BIDS."

**What it means:** the destination must be registered, the session must be
configured, the job must still be pending, and committed data needs a full
migration with derivative checks.

**Steps:**

1. **Pending job:** open **Review & Commit**, expand **Reassign this job to a
   different subject/session**, enter the correct IDs and confirm.
2. **Two pending jobs:** expand **Swap subject with another pending job**, choose
   the second `review_ready` job, click **Preview subject swap**, verify both
   identities, type `SWAP` and apply.
3. **Committed subject:** use **Migrate committed subject ID** (or
   `python script/migrate_subject.py --project … --from-sub … --to-sub …`) with a
   dry-run preview and typed `MIGRATE` confirmation.
4. After a reassignment or swap, both jobs have their T1 identity checks reset.
   Open each job in **Review & Commit**, go to **Longitudinal T1 comparison** and
   click **🔁 Run T1 identity check** to recompute the evidence before
   committing. If the job has no included T1w series, the control reports
   "No included T1w series is available for the check." and the mapping must be
   corrected first.

**Expected result:** the pending jobs change target, or the committed subject is
migrated with a backup.

**If still blocked:** migration **blocks apply** while derivative files still
reference the old subject ID; move or re-run those derivatives separately.

- **Role:** RA or admin.
- **Commit gate:** reassignment and swap reset the T1 identity checks, so commit
  is blocked again until they are re-evaluated.
- **Data, backup and audit:** both jobs (or the migrated subject) are backed up
  and audited; BIDS files, inbox folders and source DICOMs are not moved by a
  pending swap.

![Foreign series row header in Review & Commit](assets/dicom-ingest/19a-issue-foreign-series-row.png)

*Review & Commit is where reassign and swap are expanded. Synthetic demo data.*

![Longitudinal T1 comparison block with the reference selector and the Run T1 identity check button](assets/dicom-ingest/29-issue-rerun-t1-check.png)

*The control that recomputes the T1 evidence after a reassignment or swap. Synthetic demo data.*

### Uncommit and replacement guards

**When you see this:** "Uncommit is blocked because derivatives reference this
session. Invalidate or review them first.", "Uncommit is blocked by an active HPC
workflow reference.", "Replacement is blocked because derivatives reference this
session.", "Replacement is blocked by an active HPC workflow.", "The job state
changed after the preview. Preview again.", "Derivatives appeared after the
preview; uncommit is blocked." or "The backup destination already exists;
preview again."

**What it means:** a committed session is referenced by derivatives or by an
active HPC workflow, so it cannot be returned to pending review or replaced.

**Steps:**

1. Open the uncommit panel (**Uncommit** on the identity row or in the identity
   case) and read the plan: file count, backup path, derivative references and
   HPC references.
2. Invalidate, move or re-run the derivatives that reference the session, or wait
   for the HPC workflow to finish.
3. Preview again and type `UNCOMMIT` to apply.

**Expected result:** the BIDS session moves to a timestamped backup and the
original job returns to pending review.

**If still blocked:** the guard is re-evaluated at apply time; a preview that
became stale is refused. The acting account and its project assignment are also
re-resolved at apply time, so a disabled, deleted, role-invalid or
project-revoked account is refused without changing any file.

- **Role:** project-authorized RA, analyst or admin.
- **Commit gate:** the session returns to pending review, so its commit gate is
  open again.
- **Data, backup and audit:** the BIDS session is moved to a timestamped backup;
  DICOMs and the participant row are preserved; QC and identity metadata are
  backed up; an intent record is written before the first file moves and the
  final audit record identifies the actor and the account's current role. The
  success record is written in the same step as the move: if it cannot be
  written, the move is undone. That undo is best effort — if it cannot complete,
  the app says so and records `uncommit_rollback_failed` instead of pretending
  nothing happened.

![Uncommit panel showing the session, the file count, the timestamped backup path and the derivatives block](assets/dicom-ingest/25-issue-uncommit-blocked.png)

*Uncommit blocked by derivative references. Synthetic demo data.*

### Remove and upload again

**When you see this:** **Remove & upload again**, "Source unavailable; use Remove
& upload again instead.", "Re-ingest (admin required)" or the error banner that
follows a failed removal.

**What it means:** the current attempt should be discarded and the data uploaded
again. For a pending job this cancels the job; for a committed session it uses
the same backup, typed confirmation and derivative/HPC checks as uncommit.

**Steps:**

1. Use **Remove & upload again** on the dashboard row, the recent-jobs row or the
   identity case.
2. Read the preview, complete the typed confirmation and apply.
3. **Upload DICOM** opens with the subject/session prefilled; upload the
   replacement.

**Expected result:** the attempt is cancelled or the committed session is backed
up and returned to pending review, and a replacement upload can start.

**If still blocked:** derivatives or an active HPC workflow block the committed
variant exactly as for uncommit.

- **Role:** project-authorized RA, analyst or admin.
- **Commit gate:** the session must pass the commit gates again.
- **Data, backup and audit:** original DICOMs are preserved; a committed session
  is moved to a timestamped backup with an audit record.

![Action column of an identity row with Uncommit, Remove & upload again, Open Identity Review, Compare T1w and Copy session link](assets/dicom-ingest/07-dashboard-identity-actions.png)

*Identity row actions. Synthetic demo data.*

### Recover a historical committed session

**When you see this:** **Committed BIDS history**, "This historical session has
no ingest-job attempt.", "Preview recovery", "No DICOM source was found. Recovery
is still possible, but identity verification will be limited.", "Recovery itself
is allowed, but uncommit/migration remains blocked until the derivative or
active-HPC references are cleared.", "An ingest job already exists for
subject/session; recovery is not needed.", "The BIDS session changed after the
preview. Preview again." or "Administrator access is required to recover a
committed session."

**What it means:** a committed BIDS session has no ingest-job metadata. Recovery
creates a committed job with staged NIfTI copies and linked source DICOMs; it
does not modify BIDS, inbox folders or archived DICOMs.

**Steps:**

1. Open **Review & Commit → 📚 Committed BIDS history** and filter by subject or
   session.
2. Click **Preview recovery** and read the NIfTI series count, DICOM source
   availability, derivative references and active-HPC references.
3. Type `RECOVER` and apply. The participant must be registered and the session
   must be configured for the project.

**Expected result:** a new committed ingest job exists for the session and the
session is selectable with attempt metadata.

**If still blocked:** derivative and active-HPC references still block the
migration and uncommit actions that follow recovery.

- **Role:** administrator.
- **Commit gate:** none — the recovered job is already committed.
- **Data, backup and audit:** staged NIfTI copies, linked source DICOMs,
  file-signature checks and an audit record are written; BIDS is unchanged.

![BIDS-only session selector and the Preview recovery button](assets/dicom-ingest/24a-issue-recovery-session.png)

*The BIDS-only session to recover. Synthetic demo data.*

![Recovery preview metrics for NIfTI series and DICOM source](assets/dicom-ingest/24b-issue-recovery-sources.png)

*NIfTI series count and DICOM source availability. Synthetic demo data.*

![Recovery preview metrics for derivative references and the active HPC reference](assets/dicom-ingest/24c-issue-recovery-guards.png)

*Derivative and active-HPC references. Synthetic demo data.*

![Recovery warning, its caption and the RECOVER confirmation field](assets/dicom-ingest/24d-issue-recovery-confirm.png)

*Typed RECOVER confirmation. Synthetic demo data.*

### Compare-series warnings

**When you see this:** "The same file is selected twice; the comparison would be
trivial.", "A and B are from the same subject and session. For a cross-session
identity check, select a different session…", "Select two available imaging
series to begin.", "No visible ingest attempts for …" or "Verification recorded.
No imaging data was changed."

**What it means:** the comparator is read-only. It compares two selected series;
it does not exclude, delete or recommit data.

**Steps:**

1. Choose **subject/session → attempt → series** for A and B.
2. For a cross-session identity check, pick a different session for B.
3. For a pending job, switch the source radio to **Ingest job** and select the
   attempt.
4. Click **Prepare images and run comparison** and read the registration result.

**Expected result:** the comparison runs and the result is recorded without
changing any imaging data.

**If still blocked:** the interactive overlay is available only for T1w–T1w
comparisons; cross-modality checks never auto-pass or exclude.

- **Role:** RA or admin.
- **Commit gate:** none.
- **Data, backup and audit:** the result is invalidated when either selected file
  changes; the audit record excludes raw PatientID and birth dates.

![Compare series page with both sources set to the same series, the DICOM identifier table and the same-file warning](assets/dicom-ingest/26-issue-compare-same-session.png)

*The same-file comparison warning. Synthetic demo data.*

### Exclusion rules and unsupported series

**When you see this:** "Show excluded / unsupported series (scouts, reports,
derived maps)", "All series are excluded or unsupported. Enable the toggle above
to inspect them.", "SeriesDescription regex is required.", "Invalid regular
expression: …", "This exclusion pattern already exists." or "Excluded N series in
M pending jobs."

**What it means:** scouts, scanner reports and scanner-derived DWI scalar maps
(FA, ADC, TRACEW, ColFA, TENSOR) are excluded automatically and hidden by
default; no mapping decision is required for them.

**Steps:**

1. Enable **Show excluded / unsupported series** to inspect what was hidden.
2. Administrators can add a SeriesDescription regex under **MRI Protocol →
   Manage exclusion rules**; it is backed up and audited and can be applied to
   current pending jobs.
3. For older pending jobs created before the rules existed, run
   `python script/exclude_non_bids_series.py --project longevity --apply`.

**Expected result:** the hidden series are visible for inspection and the rule
list reflects the change.

**If still blocked:** the cleanup never overrides an RA decision and never
modifies BIDS files.

- **Role:** RA or admin; rule changes are administrator-only.
- **Commit gate:** none.
- **Data, backup and audit:** matching DICOMs are preserved; only the proposed
  mapping changes.

![Series mapping section with the Show excluded / unsupported series toggle](assets/dicom-ingest/15-review-series-mapping.png)

*The excluded-series toggle. Synthetic demo data.*

### Bulk inbox import

**When you see this:** preview lines printed by
`python script/import_inbox_batch.py`, sessions skipped as unregistered,
undefined, already in BIDS or already having a job, and the refusal of a session
whose DICOM `PatientID` disagrees with the folder subject.

**What it means:** the CLI queues an already-staged `sub-*/ses-*` tree. It never
writes to BIDS; imported jobs land in **Review & Commit** as pending.

**Steps:**

1. Run the preview first:
   `python script/import_inbox_batch.py --project loneliness`.
2. Fix the skipped sessions (register the participant, use a configured session,
   or remove the duplicate).
3. Queue the eligible sessions:
   `python script/import_inbox_batch.py --project loneliness --apply --max-workers 2`.
4. Use `--include-identity-mismatch` only when the mismatch is understood; the
   job still fails the DICOM check and commit stays blocked until an
   administrator or authorized identity reviewer (`identity_confirm`) override
   with a written non-PHI reason.

**Expected result:** the queued sessions appear as pending jobs in **Review &
Commit**.

**If still blocked:** re-running the importer is safe; it skips everything that
is already queued or committed.

- **Role:** RA or admin with shell access.
- **Commit gate:** the imported job must pass the normal commit gates.
- **Data, backup and audit:** nothing is written to BIDS by the importer; the
  inbox items are not moved.

### Unexpected errors and tracebacks

**When you see this:** a red banner with an exception message, `st.exception`
output, "The selected ingest job no longer exists.", "No active project." or
"Administrator access is required to change session expectations."

**What it means:** an unexpected state or a role restriction stopped the page.

**Steps:**

1. Note the exact message and the page you were on.
2. Reload the page; ingest pages are synchronised with the URL, so **Back**
   returns to the previous ingest page.
3. If the message names a job, open **Jobs & History** and confirm the job still
   exists.
4. Report the message with the job ID and the page to the administrator; do not
   retry destructive actions blindly.

**Expected result:** the page reloads into a usable state.

**If still blocked:** an administrator inspects the sanitized server log; the
capture harness and the E2E lane write sanitized logs for exactly this purpose.

- **Role:** any user; resolution is administrator-only.
- **Commit gate:** none by itself.
- **Data, backup and audit:** nothing is written by a read-only page failure;
  destructive actions always require their own typed confirmation.

## Reference

### Large batch preflight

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

### Pair-first review workspace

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

Single-job identity checks in Review & Commit are scoped to the selected
subject (`identity_only`) so checking stays fast, and the page displays a brief
`Checking identity review status…` spinner before rendering **Commit to BIDS**.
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
authorized RAs, analysts and admins can uncommit with typed confirmation and the
existing derivative/HPC safeguards; the account and its project assignment are
re-checked when the action is applied.

### Ingest exception dashboard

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

#### Accepting genuinely missing acquisitions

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
project-authorized RAs, analysts and admins can use **Uncommit**: after a
preview and typed `UNCOMMIT` confirmation, the BIDS session is moved to a
timestamped backup and the original job returns to pending review. Uncommit is
blocked when derivatives or an active HPC workflow reference the session. DICOMs
and the participant row are preserved; QC and identity metadata are backed up as
needed, and the audit record identifies the actor and role. An intent record is
written before the first file moves, and the action is refused outright when that
record cannot be written.

Identity issues also provide **Remove & upload again** to project-authorized RAs,
analysts and admins. For pending jobs this cancels the job without changing BIDS;
for committed sessions it uses the same backup, typed confirmation, and
derivative/HPC checks as uncommit. After confirmation, Upload DICOM opens with
the subject/session prefilled so a replacement can be uploaded. Original DICOMs
are preserved.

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


### Identity review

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

### Identity review details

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
   - **Keep / confirm same participant** (strong conflicts require an authorized
     identity reviewer: an administrator, or a valid, enabled RA/analyst account
     explicitly granted `identity_confirm`);
   - **Set flagged series aside** (pending jobs only, with specific candidates);
   - **Escalate / ask a senior** (remains unresolved and blocks commit).

An administrator can delegate strong-conflict review without granting full
administrator access:

```bash
python script/neuconn_users.py set-permissions --username <username> --permissions identity_confirm
```

Use `--permissions ""` to clear the account's optional capabilities. The user
must sign out and sign back in after either change. The permission allows
confirming strong identity conflicts, updating the stored DICOM identity key
(when the key-update panel is shown for `warn`/`fail` stored-key mismatch; when
T1 is missing/unavailable, the key-update panel is not shown for anyone —
authorized identity reviewers use the commit-area T1-unavailable override
instead), and committing with an explicit confirmation checkbox and non-PHI
override reason (audited in `commit_overrides.jsonl`, `manifest.json`, and
`auth.jsonl`) for a duplicate session (`identity_duplicate_session`, NMI ≥ 1.98
matching another session), a failed or missing/unavailable T1 check, or failing
DICOM `data_checks` (for example, `PatientID` mismatch). Detection is never
weakened: duplicate-session and low-NMI failures remain active. Plain RAs and
analysts without `identity_confirm` remain strictly blocked, and
`identity_confirm` does **not** grant Settings, user management, BIDS recovery,
re-ingest, or committing despite unresolved identity cases
(**Administrator override: commit despite unresolved identity cases**).

Setting a series aside changes only its proposed mapping and refreshes the DICOM
checks. It does not delete DICOMs. The original finding disappears from current
work, but the resolved case remains available as read-only history under
**Resolved**, even after its issue is gone. Historical cases never participate in
commit gating or hide newer findings. Previously resolved or vanished
`escalate` or `confirmed_same` cases no longer create invisible stale commit
blockers; only a `set_aside` decision requires explicit re-handling if evidence
changes after the original issue cleared. **Remove & upload again** cancels the
old attempt: its decision remains in the append-only audit ledger, but the
cancelled attempt no longer reappears in the identity case queue. Committed
sessions are read-only and require a separate administrator backup/quarantine
review.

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


### Within-session image similarity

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


### Expected MRI protocol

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


### Participant table and grouping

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

#### Grid and pasted-table editing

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

#### CSV/TSV file import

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


### Correcting a mapping

In **Review & Commit**, open the series row. The **BIDS mapping** section shows:

- **Suggested target** — the automatically generated path.
- **Modality folder** — `anat`, `func`, `dwi`, or `fmap`.
- **Target filename** — the BIDS filename without `.nii.gz`.

Change either field, click **Save mapping decisions**, then commit. The filename
must start with `sub-<subject>_ses-<session>_`, for example:

```
sub-961_ses-01_run-01_T1w
sub-961_ses-01_task-rest_bold
sub-961_ses-01_run-04_dwi
sub-961_ses-01_dir-AP_epi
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
through the previewed Participants import. With the explicit `identity_confirm`
capability (re-checked on every click and in the backend), RAs and analysts can
also update stored identity keys and commit with explicit audited overrides for
duplicate sessions, failed/unavailable T1 checks, and failed DICOM data checks;
plain RAs without `identity_confirm` remain blocked. Moving existing BIDS files
to `bids_excluded` and committing despite unresolved identity cases stay
administrator-only.


### Recovering historical committed BIDS sessions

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

### Wrong subject assignment

#### Mixed participants in one folder

If a scanner export folder contains scans from two people, the job fails the
DICOM data check and **Series mapping** marks every foreign series with 🧬 and a
red notice. Exclude those series, then commit. Do not reassign the job: only
part of it is wrong.

#### Swap two pending jobs before commit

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

#### Reassign one pending job before commit

Open the job in **Review & Commit**, expand **Reassign this job to a different
subject/session**, enter the correct IDs, confirm, and click **Reassign job**.
The destination participant must already be registered and the destination
session must be configured for the project. No BIDS files have been written yet,
so this only changes the pending job and its target filenames.

#### After commit

Committed BIDS data needs a migration because subject IDs appear in directory
names, filenames, `participants.tsv`, QC keys, JSON sidecars, identity records,
and derivatives. RAs and admins can use the same migration flow in the UI with
a dry-run preview, typed `MIGRATE` confirmation, and a backup. The equivalent
CLI dry-run is:

```bash
python script/migrate_subject.py --project loneliness \
  --from-sub sub-912 --to-sub sub-913
```

Review the plan. If there are no conflicting derivative paths:

```bash
python script/migrate_subject.py --project loneliness \
  --from-sub sub-912 --to-sub sub-913 --apply
```

The tool backs up the raw BIDS subject, updates filenames and JSON strings,
`participants.tsv`, QC keys, and the identity registry. It **blocks apply** if
derivative files still reference the old subject ID; move or re-run those
derivatives separately.

#### Duplicate uploads

The large batch uploader blocks committed BIDS sessions and active/pending jobs
during preflight. On Review & Commit, **Allow replacing existing BIDS files
(backed up first)** is shown on all uncommitted sessions (including brand-new
sessions); leave it unchecked for new sessions and only enable it when
intentionally overwriting existing BIDS files with a backup. Identical committed
targets are skipped, and older duplicate pending jobs are marked superseded. Raw
DICOM archives may still contain duplicate copies on disk.

### Shared inbox

Drop a session folder or ZIP into:

```
<longevity-project>/dicom/          # longevity
<loneliness-project>/dicom/         # loneliness
```

The web UI scans the inbox and copies the selected item into a private job
directory. The original inbox item is not moved or altered. The web inbox flow
treats one top-level item as one subject/session, so use the **Large batch
upload** link for a folder tree with several `sub-*/ses-*` children.

#### Bulk import of an already-staged inbox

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
with the folder subject. Add `--include-identity-mismatch` to queue such a session anyway: the job still
fails the DICOM check, so commit stays blocked until an administrator or
authorized identity reviewer (`identity_confirm`) override with a written
non-PHI reason.

Imported jobs land in **Review & Commit** as pending, exactly like web-uploaded
jobs. Nothing is written to BIDS by the importer.

### T1 identity check

For longitudinal subjects, each new T1w is rigidly registered to the existing
T1w reference with FSL FLIRT. The check reports:

- **Pass** — NMI ≥ 1.12
- **Warn** — NMI 1.08–1.12; inspect the overlay
- **Fail** — NMI < 1.08; explicit audited override required (`identity_confirm`
  or admin)
- **Not applicable** — first session or no existing T1w reference

The thresholds were calibrated on the existing two-session subjects using 2 mm
resampling. The manifest records the score, thresholds, and FSL result.

A score at or above `1.98` matching another session (`identity_duplicate_session`)
means the new T1w duplicates a reference from a **different** session.
Longitudinal rescans are never identical, so this is reported as a failure and
is preserved even when a stored-key mismatch is also present: plain RAs without
`identity_confirm` remain strictly blocked, and an administrator or authorized
identity reviewer (`identity_confirm`) must record an explicit confirmation
checkbox and non-PHI override reason to commit (audited in
`commit_overrides.jsonl`, `manifest.json`, and `auth.jsonl`).

#### Stored identity key

The identity registry stores one key per subject, built from `PatientID` plus
birth date. Older subjects were registered with a name-inclusive key, so a
legitimate spelling change (for example `SYNTHETIC^PATIENT^A` recorded as
`SYNTHETIC^PATIENT^B` in one session, or a transliteration variant such as
`SYNTHETIC PATIENT A` vs `SYNTHETIC PATIENT B`)
shows up as `DICOM identity hash differs from the stored key` even when the T1
overlay matches. When a stored identity key mismatch is flagged (including
legacy stored-key mismatch jobs whose Best NMI is in the pass or warn band — the
status badge may still show ❌ Fail or ⚠️ Warn because of the stored-key
mismatch) and DICOM `data_checks` pass, update the stored key **first** in
**Review & Commit → T1 identity check**. An administrator — or a valid, enabled
RA/analyst account explicitly granted the `identity_confirm` capability —
expands **🔑 Identity reviewer: update the stored identity key**, enters a brief
non-PHI reason, ticks **I confirm these DICOM identifiers belong to this
participant**, and clicks **Update identity key**: this rewrites the registry
and `t1_identity.json`, records `identity_key_update.json` in the job
directory, and clears the stored-key mismatch code and cached summaries. Then
open **Verify Identity** and decide every remaining open case (including any
`identity_t1_warn` case or co-existing metadata/history case — updating the key
first avoids reopening earlier decisions because `t1_identity.json` is part of
the evidence fingerprint). Return to **Review & Commit**, tick **I inspected the
registered T1 overlay** if T1 status is `warn`, wait for the brief
`Checking identity review status…` check to finish, and click **Commit to BIDS**.

The role alone is not enough, and the capability is re-checked against the
current account immediately before the registry is rewritten and before commit.
Authorized identity reviewers (`identity_confirm`) and administrators can also
update the stored identity key (when the panel is shown for `warn`/`fail`
stored-key mismatch; when T1 is missing/unavailable, the key-update panel is not
shown for anyone — use the commit-area T1-unavailable override instead) and
commit with an explicit confirmation checkbox and non-PHI override reason when
T1 detects a duplicate session (`identity_duplicate_session`, NMI ≥ 1.98
matching another session), when T1 NMI fails (`identity_t1_low`) or is
missing/unavailable, or when DICOM `data_checks` failed (for example,
`PatientID` mismatch). Duplicate-session and low-NMI failures remain `"fail"`
in `t1_identity.json` (never silently turned into `"pass"`). Plain RAs and
analysts **without** `identity_confirm`, disabled accounts, and stale-session
demotions remain strictly blocked on both UI and backend, and committing
despite unresolved identity cases remains administrator-only.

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

### Privacy

- DICOM source names are replaced with content hashes.
- The original-name map is admin-only under the job's `private/` directory.
- RA-visible pages, manifests, and logs show series descriptions, not source
  filenames.
- DICOM PatientName is visible only on authenticated, project-authorized ingest
  pages for identity verification. It is stored in protected job/identity
  metadata, not in BIDS sidecars or `participants.tsv`.
- Raw DICOMs are archived under `.neuconn/dicom_archive/` and are not served
  through the UI.
