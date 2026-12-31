# DICOM Ingest Task Workflows (Longevity + Loneliness)

This page is the **task-based entry point** for the DICOM ingest module. Start
here, find the job you have to do, and follow that workflow end to end.

The **detailed, authoritative reference** is
[`dicom-ingest.md`](dicom-ingest.md): the numbered normal ingest path, one
procedure for every user-actionable message the module can raise, and the
technical reference. This page does not repeat that material — it assembles it
into complete tasks and links to the exact section you need.

## What do you need to do?

| Your goal | Stage | Primary role | Workflow |
|---|---|---|---|
| Register a participant and get their first session into BIDS | before commit | RA | [1. Register a new participant and upload ses-01](#1-register-a-new-participant-and-upload-ses-01) |
| Add the follow-up session of a participant who already has ses-01 | before commit | RA | [2. Add ses-02 for an existing participant](#2-add-ses-02-for-an-existing-participant) |
| Replace a session, or add data that was missing from it | before and after commit | RA, admin for some branches | [3. Replace or supplement an existing session](#3-replace-or-supplement-an-existing-session) |
| A proposed BIDS filename or mapping is wrong, duplicated or unsafe | before commit | RA | [4. Resolve a BIDS filename or mapping conflict](#4-resolve-a-bids-filename-or-mapping-conflict) |
| The scanner paperwork disagrees with the study record | before commit | RA, admin for strong conflicts | [5. Resolve a participant-name or identity conflict](#5-resolve-a-participant-name-or-identity-conflict) |
| A pending upload was assigned to the wrong subject or session | before commit | RA | [6. Correct a pending upload assigned to the wrong subject or session](#6-correct-a-pending-upload-assigned-to-the-wrong-subject-or-session) |
| Committed BIDS data is under the wrong subject or session | after commit | RA, admin for recovery | [7. Correct committed data assigned to the wrong subject or session](#7-correct-committed-data-assigned-to-the-wrong-subject-or-session) |
| One upload folder contains scans from two people | before commit | RA | [8. Handle a mixed-participant upload](#8-handle-a-mixed-participant-upload) |
| A sequence was never acquired, or a session will not happen | before and after commit | RA, admin for overrides | [9. Handle a missing acquisition, dropout or restoration](#9-handle-a-missing-acquisition-dropout-or-restoration) |
| Conversion failed, a worker failed, or the protocol does not match | before commit | RA, admin for retry | [10. Resolve protocol, conversion or worker failures](#10-resolve-protocol-conversion-or-worker-failures) |
| Committed BIDS has no job record, or a job has no BIDS | after commit | admin | [11. Recover historical BIDS or investigate integrity discrepancies](#11-recover-historical-bids-or-investigate-integrity-discrepancies) |
| Many sessions at once, or an inbox tree already on disk | before commit | RA or admin; shell access for the CLI | [12. Upload many sessions or import an already-staged inbox tree](#12-upload-many-sessions-or-import-an-already-staged-inbox-tree) |

## Before you start

- **Project.** Every workflow below assumes the **Longevity** project unless it
  says otherwise; the application code and the workflow are shared with
  Loneliness, which differs only in its configured protocol (no DWI, task fMRI
  present). See
  [`dicom-ingest.md#longevity-and-loneliness-differences`](dicom-ingest.md#longevity-and-loneliness-differences).
- **Roles.** **RA** means a project-authorized research assistant; **admin**
  means an administrator. Each workflow states who may act, and which step is
  administrator-only. RAs only see their assigned project. An **analyst**
  account has the same ingest and QC permissions as an RA, plus the analysis
  categories the project exposes; it never gains an administrator-only action.
  **Identity reviewer** means an administrator, or a valid, enabled RA/analyst
  account explicitly granted the `identity_confirm` capability; the role alone
  is not enough, and the grant is re-checked when the change is applied.
- **Examples.** All examples use the synthetic cast `sub-901`, `sub-902` and
  `sub-957` with sessions `ses-01` and `ses-02`. No real subject appears
  anywhere on this page.
- **Nothing is written to BIDS before commit.** Uploading stages data only;
  the session reaches BIDS when **Commit to BIDS** succeeds.
- **Two different kinds of "wrong".** A *filename or mapping* conflict is about
  the proposed BIDS target of one series — fix it in the series row
  ([workflow 4](#4-resolve-a-bids-filename-or-mapping-conflict)). An *identity*
  conflict is about whether the data belongs to this participant at all —
  resolve it as a case
  ([workflow 5](#5-resolve-a-participant-name-or-identity-conflict)) or correct
  the assignment ([workflows 6](#6-correct-a-pending-upload-assigned-to-the-wrong-subject-or-session)
  and [7](#7-correct-committed-data-assigned-to-the-wrong-subject-or-session)).
- **Pending versus committed.** A pending job can be reassigned, swapped or
  discarded freely. Committed data needs uncommit or migration, with backup,
  typed confirmation and derivative/HPC guards.
- **Privacy.** Never write PatientName, PatientID or a birth date into a review
  note or a reason field. See [`dicom-ingest.md#privacy`](dicom-ingest.md#privacy).

The session buttons on **Upload DICOM** show where a session stands; the legend
above them explains every icon.

![Upload page with two participant panels, each showing its two session buttons with status icons](assets/dicom-ingest/09-upload-session-buttons.png)

*Session buttons: ✅ committed, 🟡 awaiting review, 🔳 not uploaded. Synthetic demo data.*

![Second legend column: Awaiting Review & Commit and Committed in BIDS](assets/dicom-ingest/10b-upload-status-legend-review.png)

*Legend column for the review and committed states. Synthetic demo data.*

## Where the screenshots come from

Every screenshot on this page is a **staged, synthetic demonstration** produced
by the opt-in harness
[`tests/e2e/ingest_doc_capture.py`](../../../tests/e2e/ingest_doc_capture.py).
Subjects are synthetic, DICOM patient names are `SYNTHETIC^PATIENT^A` or
`SYNTHETIC^PATIENT^B`, and no birth date exists in the staged data. They show
driven UI states on synthetic fixtures — not a real conversion, registration or
quarantine review. The full provenance statement is
[`dicom-ingest.md#about-the-screenshots`](dicom-ingest.md#about-the-screenshots).

---

## 1. Register a new participant and upload ses-01

**Use this when:** a participant is new to the project and their first session
has to reach BIDS.

**Starting state:** the participant is **not** in `participants.tsv`. No job,
no upload directory and no BIDS file exists for them. `ses-01` is a configured
session of the project.

**Role and safety:** a project-authorized RA or admin. Registration is a
precondition for every upload; applying a participant update writes a
timestamped backup and an audit record, while a preview writes nothing.

**Steps:**

1. Sign in and choose the project. If sign-in is refused, follow
   [`dicom-ingest.md#sign-in-and-project-access`](dicom-ingest.md#sign-in-and-project-access).
2. Open **Data Ingest → Participants** and import the source table (CSV/TSV,
   **Edit grid** or **Paste table**). Required columns are `participant_id` and
   `group`. Read the diff, tick the confirmation and apply.

   ![Import preview diff table that has to be regenerated after a concurrent change](assets/dicom-ingest/08a-participants-import-diff-left.png)

   *Import preview: review the diff before applying. Synthetic demo data.*

   ![Confirmation checkbox that must be ticked before the participant update can be applied to participants.tsv](assets/dicom-ingest/08c-participants-import-confirm.png)

   *The confirmation gate. Synthetic demo data.*

3. Open **Data Ingest → Upload DICOM** and click the participant's `ses-01`
   button so it becomes the highlighted target.
4. Choose a data source — browser upload (one ZIP or individual DICOM files,
   500 MB), **Large batch upload**, or the shared DICOM inbox — then **Start
   ingest**. Nothing is committed at this point.

   ![Data source radio, browser drop zone and the disabled Start ingest button](assets/dicom-ingest/11-upload-data-source.png)

   *Data source selection; Start ingest stays disabled until a target and files exist. Synthetic demo data.*

5. Wait for the worker, then open **Data Ingest → Review & Commit**, choose the
   **Subject / session** pair first and the **Attempt** second.

   ![Pair and attempt selectors in Review & Commit](assets/dicom-ingest/13-review-pair-attempt.png)

   *Pair-first review. Synthetic demo data.*

6. Read the **DICOM data checks**, the **T1 identity check** and the
   **Within-session image similarity** evidence, then decide every series:
   **Include**, **Exclude (bad)** or **Import + flag Fail**, with a reason.

   ![Series mapping section with the Show excluded / unsupported series toggle](assets/dicom-ingest/15-review-series-mapping.png)

   *Series mapping; an unresolved series (❓) blocks commit. Synthetic demo data.*

7. Click **💾 Save mapping decisions**, wait for the brief
   `Checking identity review status…` check to finish (Review & Commit scopes
   single-job identity checks to the selected subject so this check stays fast),
   leave **Allow replacing existing BIDS files (backed up first)** **unchecked**
   for a new session (the checkbox is shown on all uncommitted sessions,
   including brand-new ones; only tick it when intentionally overwriting existing
   BIDS files), clear every remaining commit gate (including deciding any open
   identity case in **Verify Identity**), and click **Commit to BIDS**.

   ![Commit gates showing the unresolved-series warning and the disabled commit button](assets/dicom-ingest/16-review-commit-gates.png)

   *Commit stays disabled until every gate is clear. Synthetic demo data.*

8. Confirm the result in the **Committed** queue and on the dashboard.

   ![Review and Commit queue filtered to Committed, showing the committed subject/session pair and its committed attempt](assets/dicom-ingest/17-committed-queue.png)

   *The Committed queue is defined by physical BIDS presence. Synthetic demo data.*

**Decision branches:**

- The import preview lists errors → fix the source and preview again; the error
  list cannot be bypassed
  ([`#participant-import-and-edit-errors`](dicom-ingest.md#participant-import-and-edit-errors)).
- "participants.tsv changed after the preview" → someone else edited it; preview
  again and re-read the new diff
  ([`#participant-table-changed-after-the-preview`](dicom-ingest.md#participant-table-changed-after-the-preview)).
- The session is not in the project's configured list → an administrator must
  configure `expected_sessions`
  ([`#unregistered-subject-or-undefined-session`](dicom-ingest.md#unregistered-subject-or-undefined-session)).
- The upload source is refused → use the large batch uploader or the inbox
  ([`#upload-source-problems`](dicom-ingest.md#upload-source-problems),
  [`#batch-preflight-blocked`](dicom-ingest.md#batch-preflight-blocked)).
- The T1 identity check warns or fails → [workflow 5](#5-resolve-a-participant-name-or-identity-conflict).
- A series target is wrong or duplicated → [workflow 4](#4-resolve-a-bids-filename-or-mapping-conflict).

**Expected final state:** the participant is registered, `ses-01` has a
committed ingest job and a physical BIDS session directory, and the session
leaves the missing-session worklist.

**What not to do:**

- Do not upload before the participant exists; Upload DICOM never creates
  subjects or sessions.
- Do not delete original participant rows in the grid; use the migration tools
  for an intentional ID change.
- Do not commit while any gate is red, and leave **Allow replacing existing
  BIDS files (backed up first)** unchecked for a new session (only tick it when
  intentionally overwriting matching existing BIDS files).

**Detailed reference:**
[`#normal-ingest-path`](dicom-ingest.md#normal-ingest-path),
[`#participant-table-and-grouping`](dicom-ingest.md#participant-table-and-grouping),
[`#csvtsv-file-import`](dicom-ingest.md#csvtsv-file-import).

---

## 2. Add ses-02 for an existing participant

**Use this when:** a participant already has a committed `ses-01` and the
follow-up session has to be added. This is the complete longitudinal
walkthrough.

**Starting state:** `sub-901 / ses-01` is committed in BIDS. `sub-901 / ses-02`
is expected by the project but has no inbox item, no job and no BIDS directory,
so the dashboard lists it as `session_missing` and its session button reads 🔳.

**Role and safety:** a project-authorized RA or admin. The follow-up session is
compared against the committed `ses-01` T1w, so the cross-session T1 identity
check is part of this task, not an optional extra.

**Steps:**

1. Open **Data Ingest → Dashboard** and read the missing-session row.

   ![Dashboard missing-session row for the expected follow-up session showing the subject/session, severity, code, message and expected/observed values](assets/dicom-ingest/32-workflow-ses02-missing.png)

   *`sub-901 / ses-02` is expected and not found. Synthetic demo data.*

   ![Action column of the same missing-session row with Prepare upload and Not expected (dropout)](assets/dicom-ingest/05-dashboard-missing-session-actions.png)

   *The row actions are the same for every missing session: Prepare upload, or the administrator-only Not expected (dropout). Synthetic demo data.*

2. Use **Prepare upload** (or open **Upload DICOM** yourself) and click the
   `ses-02` button so it becomes the highlighted upload target.

   ![Upload page with the follow-up session selected as the target and the confirmation banner naming the subject and session](assets/dicom-ingest/33-workflow-ses02-upload-target.png)

   *`sub-901 / ses-02` selected as the upload target. Synthetic demo data.*

3. Choose the data source and **Start ingest**. Wait for conversion and the
   background checks.
4. Open **Review & Commit**, select the `sub-901 / ses-02` pair, then the
   attempt.

   ![Pair and attempt selectors in Review & Commit](assets/dicom-ingest/13-review-pair-attempt.png)

   *Pair-first review of the follow-up session. Synthetic demo data.*

5. Read the DICOM data checks and the T1 identity result for this attempt.

   ![T1 identity check panel showing a warning-band score with its thresholds](assets/dicom-ingest/14-review-identity-evidence.png)

   *Data checks pass; the T1 identity score sits in the warning band. Synthetic demo data.*

6. Check the cross-session evidence in **Longitudinal T1 comparison**: the
   reference is the committed `ses-01` T1w. If no score exists, run it here.

   ![Longitudinal T1 comparison block with the reference selector and the Run T1 identity check button](assets/dicom-ingest/29-issue-rerun-t1-check.png)

   *The cross-session comparison against the committed reference. Synthetic demo data.*

7. Decide every series, **Save mapping decisions**, wait for the brief
   `Checking identity review status…` check to finish, clear every remaining
   gate (including deciding any open identity case in **Verify Identity** and
   ticking **I inspected the registered T1 overlay** if T1 status is `warn`),
   leave **Allow replacing existing BIDS files (backed up first)** **unchecked**
   for a new follow-up session, and click **Commit to BIDS**.

   ![Commit gates showing the unresolved-series warning and the disabled commit button](assets/dicom-ingest/16-review-commit-gates.png)

   *Every gate must be clear before commit. Synthetic demo data.*

8. Confirm that both sessions of the participant now read as committed.

   ![Upload page panel for one participant showing both session buttons committed in BIDS](assets/dicom-ingest/34-workflow-both-sessions-final.png)

   *Both sessions of `sub-901` read as committed. This is a **staged** committed state produced by the capture harness, not the result of a real commit. Synthetic demo data.*

**Decision branches:**

- The follow-up will never be acquired → do **not** upload; use the dropout
  override in [workflow 9](#9-handle-a-missing-acquisition-dropout-or-restoration).
- `ses-02` shows ➖ and upload is disabled → an administrator marked it not
  expected and must restore it
  ([`#session-marked-not-expected`](dicom-ingest.md#session-marked-not-expected)).
- "Already uploaded" → an active attempt already exists; review it instead of
  creating a duplicate
  ([`#duplicate-or-already-uploaded-session`](dicom-ingest.md#duplicate-or-already-uploaded-session)).
- T1 identity warns → inspect the overlay, decide the open `identity_t1_warn`
  case in **Verify Identity**, and tick **I inspected the registered T1
  overlay** before clicking **Commit to BIDS**; fails or unavailable →
  [workflow 5](#5-resolve-a-participant-name-or-identity-conflict).
- `identity_duplicate_session` (NMI ≥ 1.98 matching another session) → the
  upload duplicates a session already in BIDS; do not commit it as a new
  session unless an administrator or authorized identity reviewer
  (`identity_confirm`) records an explicit audited override
  ([`#t1-identity-score`](dicom-ingest.md#t1-identity-score)). Plain RAs
  without `identity_confirm` remain blocked.

**Expected final state:** `sub-901` has committed BIDS directories for both
`ses-01` and `ses-02`, one current attempt per session, and no open identity
case.

**What not to do:**

- Do not commit a follow-up whose T1 evidence has not been inspected.
- Do not treat a warning-band score as a pass, and do not ask for an override
  before looking at the overlay.
- Do not upload the follow-up into `ses-01`; use
  [workflow 6](#6-correct-a-pending-upload-assigned-to-the-wrong-subject-or-session)
  if the target is wrong.

**Detailed reference:**
[`#normal-ingest-path`](dicom-ingest.md#normal-ingest-path),
[`#missing-session-and-dropout`](dicom-ingest.md#missing-session-and-dropout),
[`#t1-identity-check`](dicom-ingest.md#t1-identity-check),
[`#within-session-image-similarity`](dicom-ingest.md#within-session-image-similarity).

---

## 3. Replace or supplement an existing session

**Use this when:** data already exists for a session and you have to add
something to it or replace it.

**Starting state:** a committed BIDS session, or a pending attempt, already
exists for the subject/session. Decide first whether this is a **replacement**
(the new export supersedes the old one) or a **supplement** (the old data stays
and only the missing part is added).

**Role and safety:** RA or admin for **Uncommit**, **Remove & upload again** and
the replacement checkbox. **Cancel job**, **Re-ingest** and **Retry conversion
worker** are administrator-only. Both committed-side actions read a preview
first, require their own typed confirmation, move the session to a timestamped
backup and write an audit record; the guards are re-evaluated at apply time.

**Steps:**

1. Identify the current attempt in **Review & Commit** or **Jobs & History**.
   Read the job log before deciding anything.
2. Decide which route you are on. The four routes below are not
   interchangeable, and each has its own confirmation.

   ![Action column of an identity row with Uncommit, Remove & upload again, Open Identity Review, Compare T1w and Copy session link](assets/dicom-ingest/07-dashboard-identity-actions.png)

   *The row actions that start a committed-side correction. Synthetic demo data.*

3. **Replacement of a pending attempt:** click **Remove & upload again**. The
   panel states that the pending job will be cancelled, that no BIDS file is
   changed and that the original DICOMs are preserved. Type `UPLOAD` and click
   **Remove and prepare new upload**; Upload DICOM then opens with the
   subject/session prefilled.
4. **Committed session, keep the job for review — Uncommit:** click
   **Uncommit**, read the preview (file count, backup path, derivative and HPC
   references), type `UNCOMMIT` and click **Uncommit to pending review**. The
   BIDS session moves to a timestamped backup and the original job returns to
   pending review.
5. **Committed session, discard and re-upload — Remove & upload again:** click
   **Remove & upload again**. For a committed session the panel shows the same
   backup preview and the same derivative/HPC guards. Type `UPLOAD` and click
   **Remove and prepare new upload**.
6. **Supplement:** upload the extra data for the same subject/session and commit
   it. A supplement that only adds missing series needs **no** replacement
   checkbox, and a file that is byte-identical to the committed one is skipped
   automatically. Enable **Allow replacing existing BIDS files (backed up
   first)** only for the series you intentionally replace: it replaces matching
   target names from a backup and leaves every other file in the session alone.
7. Re-run the review for the new attempt: decide every series, save the
   mapping, clear the gates and commit again.

**Decision branches:**

- Uncommit or replacement is blocked by derivatives or an active HPC workflow →
  invalidate, move or re-run the derivatives, or wait for the workflow, then
  preview again. The guard is re-evaluated at apply time.

  ![Uncommit panel showing the session, the file count, the timestamped backup path and the derivatives block](assets/dicom-ingest/25-issue-uncommit-blocked.png)

  *Uncommit blocked by derivative references. Synthetic demo data.*

- The new export supersedes an active pending attempt → discard the active
  attempt first; a duplicate is refused
  ([`#duplicate-or-already-uploaded-session`](dicom-ingest.md#duplicate-or-already-uploaded-session)).
- A job is stuck in `queued`, `extracting` or `mapping` → only an administrator
  can **Cancel job**
  ([`#jobs-logs-and-cancellation`](dicom-ingest.md#jobs-logs-and-cancellation)).
- The supplement targets a file that already exists and is **not** identical →
  commit is refused with "Target already exists and will not be overwritten";
  either correct the target
  ([workflow 4](#4-resolve-a-bids-filename-or-mapping-conflict)) or enable
  replacement if you really intend to replace that file.
- A sequence is genuinely missing from the committed session and will never be
  acquired → do not replace; use [workflow 9](#9-handle-a-missing-acquisition-dropout-or-restoration).

**Expected final state:** exactly one current attempt per subject/session, a
timestamped backup of anything that was replaced or uncommitted, and a
committed session that reflects the data you intend to keep.

**What not to do:**

- Do not create a second attempt while an active one exists.
- Do not tick **Allow replacing existing BIDS files (backed up first)** for a
  supplement that only adds missing series; nothing is replaced, and identical
  files are skipped anyway.
- Do not enable replacement to "make the error go away"; it overwrites matching
  BIDS targets.
- Do not retry a destructive action blindly after an error banner; read
  [`#unexpected-errors-and-tracebacks`](dicom-ingest.md#unexpected-errors-and-tracebacks).

**Detailed reference:**
[`#remove-and-upload-again`](dicom-ingest.md#remove-and-upload-again),
[`#uncommit-and-replacement-guards`](dicom-ingest.md#uncommit-and-replacement-guards),
[`#duplicate-uploads`](dicom-ingest.md#duplicate-uploads).

---

## 4. Resolve a BIDS filename or mapping conflict

**Use this when:** the proposed BIDS target of a series is incomplete, unsafe,
duplicated inside the commit plan, or already present in BIDS.

**Starting state:** a pending attempt in **Review & Commit** whose mapping
shows an unresolved series (❓), an empty target, a target that does not start
with `sub-<ID>_ses-<session>_`, a path separator or `..`, a duplicate target, or
an existing target that would be overwritten.

**Role and safety:** RA or admin. Moving existing BIDS files to `bids_excluded`
is administrator-only; RAs correct the mapping and enable replacement instead.
This is a **mapping** problem, not an identity problem — nothing here says the
data belongs to another participant.

**Steps:**

1. Decide every unresolved series first; commit stays blocked while any ❓
   remains.
2. Open the series row and correct **Modality folder** and **Target filename**.
   The filename is written without `.nii.gz` and must start with
   `sub-<subject>_ses-<session>_`.

   ![Series mapping section with the Show excluded / unsupported series toggle](assets/dicom-ingest/15-review-series-mapping.png)

   *Mapping controls and the unresolved-series state. Synthetic demo data.*

3. If the series is simply wrong or unsupported, choose **Exclude (bad)** with a
   reason instead of inventing a target.
4. Click **💾 Save mapping decisions**; this also refreshes the DICOM checks.
5. If a target already exists in BIDS, enable **Allow replacing existing BIDS
   files (backed up first)** so the old files are copied to a timestamped
   backup first.
6. Re-check the commit area and commit when every gate is clear.

**Decision branches:**

- The series is a scout, a scanner report or a scanner-derived DWI map → it is
  excluded automatically; enable **Show excluded / unsupported series** to
  inspect it, no decision required
  ([`#exclusion-rules-and-unsupported-series`](dicom-ingest.md#exclusion-rules-and-unsupported-series)).
- Two series propose the same target → change one target or exclude one series;
  the duplicate blocks commit.
- The target is unsafe (path separators, `..`) → it is refused outright; correct
  it rather than working around it.
- An administrator must move an existing BIDS file out of the way → only an
  administrator can use `bids_excluded`.
- The mapping problem turns out to be a wrong subject or session → stop and use
  [workflow 6](#6-correct-a-pending-upload-assigned-to-the-wrong-subject-or-session).

**Expected final state:** a valid commit plan — every series decided, every
target safe, unique and prefixed — and **Commit to BIDS** available.

**What not to do:**

- Do not commit with an unresolved series or an empty target.
- Do not put a path separator, `..` or a different subject/session prefix into
  a filename.
- Do not overwrite an existing BIDS target without the replacement checkbox; the
  old file would not be backed up.

**Detailed reference:**
[`#mapping-and-target-errors`](dicom-ingest.md#mapping-and-target-errors),
[`#correcting-a-mapping`](dicom-ingest.md#correcting-a-mapping),
[`#exclusion-rules-and-unsupported-series`](dicom-ingest.md#exclusion-rules-and-unsupported-series).

---

## 5. Resolve a participant-name or identity conflict

**Use this when:** the scanner paperwork disagrees with the study record — a
PatientName spelling change, a PatientID or birth-date disagreement, a stored
identity-key mismatch, a mixed identity, or a T1 identity score that warns,
fails or is unavailable.

**Starting state:** an open identity case or a dashboard identity finding on a
pending attempt or a committed session. Commit is blocked while a case is open.

**Role and safety:** RA or admin may inspect evidence and record a decision.
**Identity reviewer** (an administrator, or a valid, enabled RA/analyst account
explicitly granted `identity_confirm`) may confirm a strong conflict, update
the stored identity key (including when T1 detects a duplicate session, when T1
NMI fails, or when DICOM `data_checks` failed — duplicate-session and low-NMI
failures remain active in `t1_identity.json` and are never silently turned into
`"pass"`), and commit with an explicit confirmation checkbox and non-PHI
override reason (audited in `commit_overrides.jsonl`, `manifest.json`, and
`auth.jsonl`) for:

- T1 duplicate session (`identity_duplicate_session`, NMI ≥ 1.98 matching
  another session),
- T1 NMI fail (`identity_t1_low`, < 1.08) or missing/unavailable
  (`identity_t1_unavailable`; when T1 is missing/unavailable, the key-update
  panel is not shown for anyone — authorized identity reviewers use the
  commit-area T1-unavailable override instead), and
- failing DICOM `data_checks` (for example, `PatientID` mismatch).

The role alone is never enough, and the `identity_confirm` grant is re-checked
against the current account when the change is applied and inside the backend.
Plain RAs and analysts **without** `identity_confirm`, disabled accounts, and
revoked/stale sessions remain strictly blocked on both UI and backend.
**Admin-only boundary:** committing despite unresolved identity cases
(**Administrator override: commit despite unresolved identity cases**) remains
strictly administrator-only. Never enter patient names, PatientIDs or birth
dates in review notes or override reasons.

**Steps:**

1. Open the case from the dashboard row with **Open Identity Review** (or
   **Verify Identity**), and confirm you are looking at the right attempt.

   ![Identity dashboard row for a committed session with the severity, code, message, per-session names and observed score](assets/dicom-ingest/06-dashboard-identity-issue.png)

   *Identity finding evidence. Synthetic demo data.*

   ![Identity case header with the open-case switcher, the case question, per-session names and the attempt/evidence caption](assets/dicom-ingest/22-issue-identity-case-header.png)

   *The case context: which attempt, which evidence. Synthetic demo data.*

2. Weigh the three kinds of evidence: the T1/NMI result and overlay, the scan
   clock, and the scanner paperwork. Use **Compare T1w** or **Compute
   cross-session T1w similarity** if no score exists.
3. If a stored identity key mismatch is flagged (including legacy stored-key
   mismatch jobs whose Best NMI is in the pass or warn band — the status badge
   may still show ❌ Fail or ⚠️ Warn because of the stored-key mismatch) and
   DICOM `data_checks` pass, update the stored key **first** in
   **Review & Commit** → **T1 identity check**: an identity reviewer expands
   **🔑 Identity reviewer: update the stored identity key**, enters a brief
   non-PHI reason, ticks **I confirm these DICOM identifiers belong to this
   participant**, and clicks **Update identity key**. *(Updating the key first
   avoids rewriting `t1_identity.json` after case decisions are saved, which
   would otherwise reopen co-existing cases or leave a new `identity_t1_warn`
   case open.)*
4. Open **Verify Identity** and decide every open case still on this attempt
   (including any `identity_t1_warn` case or co-existing metadata/history case):
   choose an outcome, write a brief non-PHI evidence note of at least 10
   characters (do **not** enter patient names, PatientIDs or birth dates), and
   click **Save decision**.

   ![Outcome radio with Keep / confirm same participant, Set flagged series aside and Escalate / ask a senior](assets/dicom-ingest/23a-issue-identity-case-outcomes.png)

   *Nothing is preselected. Synthetic demo data.*

   ![Evidence note filled with a short reason and the still-disabled Save decision button](assets/dicom-ingest/23b-issue-identity-case-note.png)

   *Save decision stays disabled until an outcome is chosen. Synthetic demo data.*

5. Return to **Review & Commit** and scroll to **Commit to BIDS**: if T1 status
   is `warn`, ensure the open `identity_t1_warn` case is decided in
   **Verify Identity** and tick **I inspected the registered T1 overlay**. If a
   duplicate-session/low/unavailable T1 failure or failing DICOM `data_checks`
   remains active, an authorized identity reviewer (`identity_confirm`) or
   administrator must tick the matching override checkbox
   (**Identity reviewer override: import despite T1 identity failure**,
   **Identity reviewer override: T1 identity check unavailable**, or
   **Identity reviewer override: import despite DICOM data-check failure**) and
   enter a non-PHI override reason. Wait for the brief
   `Checking identity review status…` check to finish and confirm every gate is
   clear (leave **Allow replacing existing BIDS files (backed up first)**
   unchecked unless intentionally overwriting existing BIDS files); then click
   **Commit to BIDS**.

**Decision branches:**

- **PatientName spelling only, images match** → an identity reviewer updates the
  stored key once per subject in **Review & Commit → T1 identity check** **first**
  (when the Best NMI is in the pass or warn band — the status badge may still
  show ❌ Fail or ⚠️ Warn because of the stored-key mismatch — and DICOM
  `data_checks` pass), then confirms any remaining open case in
  **Verify Identity**
  ([`#stored-identity-key`](dicom-ingest.md#stored-identity-key)).
- **Name not readable in one session** → the row says *Not checked, not a
  match*; decide on the image evidence, never treat it as a match.
- **T1 warning band** → inspect the overlay, decide the open `identity_t1_warn`
  case in **Verify Identity**, and tick **I inspected the registered T1
  overlay** before clicking **Commit to BIDS**.
- **T1 fail (`identity_t1_low`) or missing/unavailable
  (`identity_t1_unavailable`)** → plain RAs without `identity_confirm` remain
  blocked; authorized identity reviewers (`identity_confirm`) or administrators
  may update the stored identity key when shown (`fail` with stored-key
  mismatch; when T1 is missing/unavailable, the key-update panel is not shown
  for anyone — use the commit-area T1-unavailable override instead) and commit
  using **Identity reviewer override: import despite T1 identity failure** or
  **Identity reviewer override: T1 identity check unavailable** with a non-PHI
  reason (or correct the assignment via
  [workflow 6](#6-correct-a-pending-upload-assigned-to-the-wrong-subject-or-session)).
- **NMI ≥ 1.98 matching another session (`identity_duplicate_session`)** → the
  duplicate-session failure is preserved even when a stored-key mismatch is also
  present and is never silently turned into `"pass"`. Plain RAs without
  `identity_confirm` remain blocked. An authorized identity reviewer
  (`identity_confirm`) or administrator may update the stored identity key
  (keeping `identity_duplicate_session` active) and, only if verified not to be
  an accidental duplicate, commit using **Identity reviewer override: import
  despite T1 identity failure** with a non-PHI reason.
- **DICOM `data_checks` failed (for example, `PatientID` mismatch)** → plain RAs
  without `identity_confirm` remain blocked. Fix exclusions first for mixed
  uploads, or have an authorized identity reviewer (`identity_confirm`) or
  administrator update the stored key if needed and commit using
  **Identity reviewer override: import despite DICOM data-check failure** with a
  non-PHI reason.
- **More than one DICOM patient identity in the job** → that is
  [workflow 8](#8-handle-a-mixed-participant-upload), not a case decision.
- **Previously resolved or vanished `escalate` or `confirmed_same` case** →
  vanished `escalate` or `confirmed_same` cases no longer create invisible stale
  commit blockers. Only a `set_aside` decision requires explicit re-handling if
  evidence changes after the original issue cleared; active open or escalated
  cases still block commit.
- **Active case evidence changed after opening or deciding** → rescan and decide
  again; a stale decision on an active case does not unblock commit.
- **Overlay or registration tooling is missing** → the case can still be decided
  on the remaining evidence, with the limitation noted
  ([`#overlay-registration-and-similarity-evidence`](dicom-ingest.md#overlay-registration-and-similarity-evidence)).

**Expected final state:** every open identity case on the current attempt has a
decision that still matches the current evidence, the finding leaves the
worklist (it stays readable under **Verify Identity → Resolved**), and commit
is unblocked.

**What not to do:**

- Do not enter PatientName, PatientID or birth dates in a review note or reason.
- Do not override a failed identity check to get past the gate; correct the
  assignment or escalate.
- Do not assume a missing name is a match, and do not treat a T1 score as an
  automatic verdict on its own.

**Detailed reference:**
[`#identity-metadata-mismatch`](dicom-ingest.md#identity-metadata-mismatch),
[`#t1-identity-score`](dicom-ingest.md#t1-identity-score),
[`#identity-case-still-open-at-commit`](dicom-ingest.md#identity-case-still-open-at-commit),
[`#identity-review-details`](dicom-ingest.md#identity-review-details).

---

## 6. Correct a pending upload assigned to the wrong subject or session

**Use this when:** an upload that has **not** been committed was attached to the
wrong participant or the wrong session.

**Starting state:** the normal path is one or two pending `review_ready`
attempts whose subject or session is wrong. No BIDS file has been written yet,
so only the job and its proposed targets change. A single job can also be
reassigned while it is `failed` or `cancelled`: the app accepts those two
statuses and returns the job to `review_ready`. A **swap** is stricter — both
jobs must be `review_ready`. A committed job can never be reassigned or swapped.

**Role and safety:** RA or admin. The destination participant must already be
registered and the destination session must be configured for the project. A
reassignment or swap resets the T1 identity checks on the affected jobs, so
commit is blocked again until they are recomputed.

**Steps:**

1. Open the job in **Review & Commit** and confirm the pair and attempt at the
   top of the page.
2. **One job is wrong:** expand **🔀 Reassign this job to a different
   subject/session**, enter the correct subject and session, tick the
   confirmation and click **Reassign job**.

   ![Reassign panel of a pending job with the destination subject and session typed and the confirmation ticked](assets/dicom-ingest/30-workflow-reassign-pending.png)

   *Reassignment is prepared, not applied, in this capture: the destination is typed and the confirmation ticked. Synthetic demo data.*

3. **Two jobs are swapped:** expand **🔁 Swap subject with another pending
   job**, choose the second `review_ready` job and click **Preview subject
   swap**. Verify both identities and both destinations in the preview, then
   type `SWAP` and apply.

   ![Swap preview listing both pending jobs with their recorded patient names and the before and after subject assignments, above the typed SWAP confirmation field](assets/dicom-ingest/31-workflow-swap-preview.png)

   *The preview before applying: one recorded name per job, and both destinations. Synthetic demo data.*

4. Re-open each affected job and recompute the evidence: in **Longitudinal T1
   comparison** click **🔁 Run T1 identity check**.

   ![Longitudinal T1 comparison block with the reference selector and the Run T1 identity check button](assets/dicom-ingest/29-issue-rerun-t1-check.png)

   *Reassignment and swap reset the T1 checks; recompute them before committing. Synthetic demo data.*

5. Re-check the DICOM data checks, the mapping targets (they follow the new
   assignment) and every commit gate, then commit.

**Decision branches:**

- The destination participant is not registered or the session is not
  configured → register or configure it first; the reassignment is refused
  otherwise.
- The job is `failed` or `cancelled` → reassignment is still accepted and
  returns the job to `review_ready`, but a swap is refused because both jobs
  must be `review_ready`.
- The job is already committed → reassignment is refused; use
  [workflow 7](#7-correct-committed-data-assigned-to-the-wrong-subject-or-session).
- Only part of the job belongs to another participant → do **not** reassign or
  swap; use [workflow 8](#8-handle-a-mixed-participant-upload).
- The job has no included T1w series → the control reports that no T1w is
  available; correct the mapping first
  ([workflow 4](#4-resolve-a-bids-filename-or-mapping-conflict)).
- The preview became stale (a job changed after the preview) → preview again
  before applying.

**Expected final state:** each pending job points at the correct
subject/session, its proposed BIDS targets follow the new assignment, its T1
identity evidence has been recomputed, and commit is available again.

**What not to do:**

- Do not reassign a job to "see what happens"; the destination must be a real,
  registered participant and a configured session.
- Do not commit after a reassignment or swap without re-running the T1 identity
  check.
- Do not reassign or swap a mixed-participant job — moving the whole job would
  move the correct series too; use
  [workflow 8](#8-handle-a-mixed-participant-upload).
- Do not edit a job directory by hand; the job record, mapping and audit trail
  must stay consistent.

**Detailed reference:**
[`#reassign-swap-and-migrate`](dicom-ingest.md#reassign-swap-and-migrate),
[`#reassign-one-pending-job-before-commit`](dicom-ingest.md#reassign-one-pending-job-before-commit),
[`#swap-two-pending-jobs-before-commit`](dicom-ingest.md#swap-two-pending-jobs-before-commit).

---

## 7. Correct committed data assigned to the wrong subject or session

**Use this when:** BIDS data that has already been committed sits under the
wrong subject or session.

**Starting state:** a committed BIDS session whose subject ID is wrong. Subject
IDs appear in directory names, filenames, `participants.tsv`, QC keys, JSON
sidecars, identity records and derivatives, so this is a migration, not a
rename.

**Role and safety:** RA or admin for **Uncommit**; the migration flow is
available in the UI and as a CLI. Recovery of a session that has no job record
is administrator-only. Every committed-side action creates a timestamped backup
and an audit record, and refuses a stale preview.

**Steps:**

1. Decide between the two routes:
   - **Uncommit, correct, recommit** — use this when the pending job should be
     corrected and re-reviewed (for example the mapping or identity evidence
     must be redone).
   - **Migrate the committed subject ID** — use this when the committed data
     itself is correct and only the subject ID is wrong.
2. **Uncommit route:** open the identity row or case, click **Uncommit**, read
   the preview (file count, backup path, derivative and HPC references), then
   type `UNCOMMIT`. The session returns to pending review; correct it with
   [workflow 6](#6-correct-a-pending-upload-assigned-to-the-wrong-subject-or-session)
   and commit again.
3. **Migration route:** open **🔀 Migrate committed subject ID** on the
   committed job (or run `python script/migrate_subject.py --project … --from-sub …
   --to-sub …` for a dry run), review the plan, then type `MIGRATE` to apply.
4. After either route, run **Rescan all checks** and confirm that coverage,
   identity history and QC keys agree with the corrected subject.

**Decision branches:**

- Uncommit or migration is blocked because derivatives reference the old
  subject or session → move, invalidate or re-run those derivatives first; the
  guard is re-evaluated at apply time.

  ![Uncommit panel showing the session, the file count, the timestamped backup path and the derivatives block](assets/dicom-ingest/25-issue-uncommit-blocked.png)

  *Uncommit blocked by derivative references. Synthetic demo data.*

- An active HPC workflow references the session → wait for it to finish.
- The committed session has no ingest job at all → recover it first
  ([workflow 11](#11-recover-historical-bids-or-investigate-integrity-discrepancies));
  recovery does not bypass the migration or uncommit guards.
- The destination subject already exists or already has files → the plan is
  refused; resolve the conflict before applying.

**Expected final state:** the BIDS session sits under the correct subject with
consistent filenames, sidecars, `participants.tsv`, QC keys and identity
records; a timestamped backup and an audit record exist for the change; and the
dashboard no longer reports the old subject.

**What not to do:**

- Do not rename BIDS folders or files by hand; sidecars, QC keys and identity
  records would silently disagree.
- Do not apply a migration while derivative files still reference the old
  subject ID.
- Do not treat a stale preview as valid — preview again after any change.
- Do not use the pending-job reassignment panel on a committed job; it refuses
  committed sessions by design.

**Detailed reference:**
[`#uncommit-and-replacement-guards`](dicom-ingest.md#uncommit-and-replacement-guards),
[`#after-commit`](dicom-ingest.md#after-commit),
[`#reassign-swap-and-migrate`](dicom-ingest.md#reassign-swap-and-migrate).

---

## 8. Handle a mixed-participant upload

**Use this when:** one scanner export folder contains scans from more than one
person.

**Starting state:** a pending attempt that fails the DICOM data check with
`identity_mixed_patients`; **Series mapping** marks every foreign series with
🧬 and a red notice. Only part of the job is wrong.

**Role and safety:** RA or admin. If the DICOM check still fails after the
foreign series are excluded, an administrator or authorized identity reviewer
(`identity_confirm`) override with a written non-PHI reason is required. Plain
RAs without `identity_confirm` remain blocked. Excluding a series changes only
the proposed mapping; no DICOM is deleted.

**Steps:**

1. Read the finding on the dashboard.

   ![Dashboard identity row for the mixed-participant upload showing the subject and session, the fail severity, the identity_mixed_patients code and both recorded patient names](assets/dicom-ingest/18-issue-mixed-patients.png)

   *The mixed-participant finding. Synthetic demo data.*

2. Open the job in **Review & Commit** and identify every 🧬 series.

   ![Foreign series row header in Review & Commit](assets/dicom-ingest/19a-issue-foreign-series-row.png)

   *A foreign series row. Synthetic demo data.*

3. For each foreign series, change the review action from **Include** to
   **Exclude (bad)** and record a reason.

   ![Review action control of the foreign series row, still set to Include](assets/dicom-ingest/19b-issue-foreign-series-action.png)

   *Change this action to Exclude (bad). Synthetic demo data.*

   ![Reason field and BIDS mapping controls of the same foreign series row](assets/dicom-ingest/19c-issue-foreign-series-mapping.png)

   *The reason field for the same row. Synthetic demo data.*

4. Click **Save mapping decisions** and re-check the DICOM data checks.
5. Clear the remaining gates and commit the series that do belong to the target
   participant.

**Decision branches:**

- The whole folder belongs to another participant → use **Remove & upload
  again** and upload the correct export.
- The foreign series are the only usable data → do not commit them under this
  subject; upload them separately for the right participant.
- The check still fails after exclusion → an administrator or authorized
  identity reviewer (`identity_confirm`) override with a written non-PHI reason
  is required; plain RAs without `identity_confirm` remain blocked. Do not
  commit on a silent assumption.

**Expected final state:** the foreign-series alert is gone, the DICOM data check
can pass, and only the correct participant's series reach BIDS.

**What not to do:**

- Do **not** reassign the whole job: reassignment would move the correct series
  too.
- Do not commit a job that still reports more than one DICOM patient identity.
- Do not delete DICOM files to "clean up" the job; exclusion is a mapping
  decision.

**Detailed reference:**
[`#mixed-participants-in-one-upload`](dicom-ingest.md#mixed-participants-in-one-upload),
[`#mixed-participants-in-one-folder`](dicom-ingest.md#mixed-participants-in-one-folder).

---

## 9. Handle a missing acquisition, dropout or restoration

**Use this when:** a required sequence was genuinely never acquired, a session
will not take place, or a session previously marked not expected has to be
reopened.

**Starting state:** either a committed session with a `protocol_series_missing`
finding, an expected session that will never be acquired, or a session that an
administrator previously marked `not_expected` / `withdrawn` / `not_applicable`.

**Role and safety:** an authorized RA or admin may accept a genuinely missing
acquisition; the not-expected override and its restoration are
**administrator-only**. None of these actions changes BIDS or DICOM files; each
writes a record, a timestamped backup and an audit event.

**Steps:**

1. Decide which of the three situations you are in — they are not
   interchangeable.
2. **A sequence was genuinely not acquired in a committed session:** open
   **Dashboard → Protocol mismatch** and use **Accept as not acquired** on the
   `protocol_series_missing` row, enter a documented reason and type `ACCEPT`.

   ![Action column of a committed protocol row with Review & resolve protocol, Open Protocol Rules and Accept as not acquired](assets/dicom-ingest/27-issue-accept-not-acquired.png)

   *Accept-as-not-acquired is a documented statement, not a placeholder file. Synthetic demo data.*

3. **A whole session will not be acquired:** an administrator uses **Dashboard →
   Missing sessions → Not expected (dropout)**, selects the reason category and
   writes a reason.

   ![Not-expected panel header naming the subject and session and explaining that BIDS and DICOM files are not changed](assets/dicom-ingest/21a-issue-not-expected-header.png)

   *The override panel states that BIDS and DICOM files are not changed. Synthetic demo data.*

   ![Not-expected panel controls: reason category, required reason and the disabled apply button](assets/dicom-ingest/21b-issue-not-expected-controls.png)

   *A reason is required before apply. Synthetic demo data.*

4. **A session has to be reopened:** an administrator uses **Dashboard → Not
   expected / withdrawn sessions → Restore expected**, then confirms that the
   session button on **Upload DICOM** is enabled again.
5. Run **Rescan all checks** and confirm the finding or row has left the
   worklist.

**Decision branches:**

- The data might still be acquired → do not accept or override; use the
  supplemental upload in
  [workflow 3](#3-replace-or-supplement-an-existing-session).
- The finding is not `protocol_series_missing` → acceptance is refused; resolve
  it as a review finding instead
  ([workflow 10](#10-resolve-protocol-conversion-or-worker-failures)).
- The finding changed after the preview → the action re-evaluates the session
  and rejects a stale preview; rescan and review again.
- The session is expected again after a dropout → restore it; the override does
  not delete or modify BIDS, DICOMs, jobs, identity history or derivatives.

**Expected final state:** the missing acquisition, the dropout or the
restoration is recorded with reason, actor, role, time and evidence; the
worklist reflects reality; and no placeholder file exists anywhere in BIDS.

**What not to do:**

- Do not use acceptance to silence an unknown or unresolved finding.
- Do not accept a finding whose data might still arrive.
- Do not expect an RA to apply or restore a not-expected override — both are
  administrator-only.
- Do not add dropout metadata to BIDS `participants.tsv`; the override lives in
  its own QC record.

**Detailed reference:**
[`#accept-a-genuinely-missing-acquisition`](dicom-ingest.md#accept-a-genuinely-missing-acquisition),
[`#accepting-genuinely-missing-acquisitions`](dicom-ingest.md#accepting-genuinely-missing-acquisitions),
[`#missing-session-and-dropout`](dicom-ingest.md#missing-session-and-dropout),
[`#session-marked-not-expected`](dicom-ingest.md#session-marked-not-expected).

---

## 10. Resolve protocol, conversion or worker failures

**Use this when:** a finding or a failed job blocks or complicates a review —
missing or extra series, a sequence-parameter mismatch, missing DWI gradients, a
failed conversion, an instance gap, several studies in one upload, an
unresolved mapping, or a failed worker.

**Starting state:** a pending attempt with a dashboard finding and/or a failed
or partially failed job. Some of these are review findings only; a failed DICOM
identity/data check and unresolved mappings also block commit.

**Role and safety:** RA or admin for review decisions and for reading logs.
**Re-ingest**, **Retry conversion worker** and **Cancel job** are
administrator-only; changing `config/ingest_rules_<project>.yaml` is
administrator-only. Excluding a series deletes no DICOM.

**Steps:**

1. Work from the dashboard: filter by section, severity and subject/session,
   then open the exact session and attempt with **Review & resolve protocol** so
   the finding's sequence and code are in focus.

   ![Dashboard protocol row for the sequence and code under review](assets/dicom-ingest/20a-issue-protocol-finding.png)

   *A protocol finding row. Synthetic demo data.*

2. Decide per affected series: **Exclude (bad)** for wrong or unsupported data,
   or **Import + flag Fail** with a documented reason for an acceptable
   deviation.
3. **Save mapping decisions**, then **Return to Dashboard** and recheck the
   finding.
4. For a conversion or worker problem, open **Jobs & History** (or **Download
   log** on the dashboard row) and read the converter output before deciding.
5. Confirm the commit gates and commit when they are clear.

   ![Commit gates showing the unresolved-series warning and the disabled commit button](assets/dicom-ingest/16-review-commit-gates.png)

   *Integrity and mapping problems surface here. Synthetic demo data.*

**Decision branches:**

- **Missing or extra series** → review finding only; resolve it as above, or
  use [workflow 9](#9-handle-a-missing-acquisition-dropout-or-restoration) if the
  sequence was genuinely never acquired.
- **Sequence parameters or DWI gradients differ** → exclude or flag with a
  reason; if the scanner protocol genuinely changed, an administrator updates
  the project rules.
- **Conversion failed for a series** → exclude it, or **Remove & upload again**
  with a corrected export.
- **Instance gap** → decide whether the series is still usable (**Import + flag
  Fail** with a reason) or must be excluded.
- **Several studies in one upload** → verify the study record; this is a
  warning, not an automatic exclusion.
- **Worker failed** → an administrator uses **Retry conversion worker** or
  **Re-ingest** when the DICOM source is still available.
- **Mapping unresolved** → [workflow 4](#4-resolve-a-bids-filename-or-mapping-conflict).
- **Failed DICOM identity/data check** → commit stays blocked until an
  administrator or authorized identity reviewer (`identity_confirm`) override
  with a written non-PHI reason.

**Expected final state:** every finding is resolved or documented with a
decision and a reason, the job has one current attempt, and the commit gates are
clear.

**What not to do:**

- Do not flag a series as failed just to clear a finding; the flag is written
  to the QC database.
- Do not delete DICOMs or job directories to "reset" a failed job.
- Do not retry a destructive action blindly after an error banner
  ([`#unexpected-errors-and-tracebacks`](dicom-ingest.md#unexpected-errors-and-tracebacks)).
- Do not change the project protocol rules to make a finding disappear.

**Detailed reference:**
[`#protocol-series-count`](dicom-ingest.md#protocol-series-count),
[`#protocol-sequence-parameters`](dicom-ingest.md#protocol-sequence-parameters),
[`#protocol-dwi-gradients`](dicom-ingest.md#protocol-dwi-gradients),
[`#conversion-and-data-integrity`](dicom-ingest.md#conversion-and-data-integrity),
[`#jobs-logs-and-cancellation`](dicom-ingest.md#jobs-logs-and-cancellation).

---

## 11. Recover historical BIDS or investigate integrity discrepancies

**Use this when:** a committed BIDS session has no ingest-job metadata, a job
is marked committed but its BIDS directory is missing, or a committed session's
source DICOMs cannot be found.

**Starting state:** one of three discrepancies — a BIDS-only historical session,
`committed_without_bids`, or a committed session without a DICOM source. None of
them is a normal upload.

**Role and safety:** RA or admin may inspect; **recovery is
administrator-only** and requires a typed `RECOVER` confirmation. Recovery
creates job metadata and staged copies; it does not modify BIDS, inbox folders
or archived DICOMs, and it does not bypass the derivative/HPC guards that still
apply to later uncommit or migration.

**Steps:**

1. Open **Review & Commit → 📚 Committed BIDS history** and filter by subject
   or session.

   ![BIDS-only session selector and the Preview recovery button](assets/dicom-ingest/24a-issue-recovery-session.png)

   *A BIDS-only session with no ingest job. Synthetic demo data.*

2. Click **Preview recovery** and read what the preview reports.

   ![Recovery preview metrics for NIfTI series and DICOM source](assets/dicom-ingest/24b-issue-recovery-sources.png)

   *NIfTI series count and DICOM source availability. Synthetic demo data.*

   ![Recovery preview metrics for derivative references and the active HPC reference](assets/dicom-ingest/24c-issue-recovery-guards.png)

   *Derivative and active-HPC references. Synthetic demo data.*

3. Type `RECOVER` and apply. The participant must be registered and the session
   must be configured for the project.

   ![Recovery warning, its caption and the RECOVER confirmation field](assets/dicom-ingest/24d-issue-recovery-confirm.png)

   *Typed RECOVER confirmation. Synthetic demo data.*

4. For a session without a DICOM source, read the **BIDS sessions without a
   DICOM source** panel to see which sessions are affected and why.

   ![BIDS sessions without a DICOM source expander with the left half of its table, showing Subject and Session](assets/dicom-ingest/28a-issue-bids-without-source-sessions.png)

   *Sessions whose source DICOMs were not found. Synthetic demo data.*

   ![Right half of the same table showing the Status column](assets/dicom-ingest/28b-issue-bids-without-source-status.png)

   *The status column of the same table. Synthetic demo data.*

5. Run **Rescan all checks** and confirm the discrepancy has left the
   dashboard.

**Decision branches:**

- **A job is marked committed but BIDS is missing** → inspect **Jobs &
  History** and the backup directory, then use **Remove & upload again** or
  recovery. Physical BIDS presence, not `job.status`, defines the Committed
  queue.
- **No DICOM source exists** → recovery is still possible, but identity
  verification is limited; record that limitation.
- **Derivatives or an active HPC workflow reference the session** → recovery
  may proceed, but the later uncommit/migration actions stay blocked until those
  references are cleared.
- **An ingest job already exists for the subject/session** → recovery is not
  needed and is refused.
- **The BIDS session changed after the preview** → preview again.

**Expected final state:** the historical session has a committed ingest job
with attempt metadata and is selectable in Review & Commit, or the discrepancy
is documented with the reason it cannot be repaired. BIDS content is unchanged.

**What not to do:**

- Do not treat a quarantine directory as a DICOM source; quarantine is a
  source-availability label only and never enables queueing or recovery.
- Do not delete a job record or a BIDS directory to make a discrepancy
  disappear.
- Do not expect recovery to bypass the derivative, HPC, backup or typed
  confirmation guards of the actions that follow it.
- Do not ask an RA to recover a session — recovery is administrator-only.

**Detailed reference:**
[`#recover-a-historical-committed-session`](dicom-ingest.md#recover-a-historical-committed-session),
[`#recovering-historical-committed-bids-sessions`](dicom-ingest.md#recovering-historical-committed-bids-sessions),
[`#committed-without-bids-or-bids-without-a-source`](dicom-ingest.md#committed-without-bids-or-bids-without-a-source).

---

## 12. Upload many sessions or import an already-staged inbox tree

**Use this when:** several sessions have to be queued at once, or a whole
`sub-*/ses-*` tree is already staged on disk and should be queued from the
command line instead of clicked through the UI.

**Starting state:** the participants are registered, the sessions are configured
for the project, and the scanner exports exist as a folder tree on disk. Nothing
is committed; queueing only creates pending jobs.

**Role and safety:** a project-authorized RA or admin in the app; the CLI import
additionally needs shell access to the project. Large-batch preflight is
**metadata-only**: it sends relative paths and file sizes, never DICOM pixel
data or chunks. Neither route writes to BIDS — every queued session lands in
**Review & Commit** as a pending job and must still pass the commit gates.
RAs only see their assigned project.

**Steps:**

1. Lay the tree out as `sub-<ID>/ses-<session>/…`. The web inbox flow treats one
   top-level item as one subject/session, so use the large batch uploader for a
   folder tree with several `sub-*/ses-*` children.
2. Open **Upload DICOM**, use **Open batch uploader** (or **Refresh batch upload
   link** if the link is missing or expired), and select or drag the folder.
   Preflight runs immediately and lists each subject/session with its file
   count, size and eligibility.

   ![Batch preflight rows blocked as already uploaded](assets/dicom-ingest/12-batch-preflight.png)

   *Preflight reasons are shown per group; the batch is blocked until every group passes. Synthetic demo data.*

3. Fix every blocked group — unregistered subject, undefined session, malformed
   `sub-*/ses-*` path, already uploaded, or a session marked not expected.
   **Start upload** stays disabled until every group shows ✅ Eligible.
4. Click **Start upload**. Each queued session becomes its own pending job; open
   **Review & Commit** and work through the pairs one by one
   ([workflow 1](#1-register-a-new-participant-and-upload-ses-01) or
   [workflow 2](#2-add-ses-02-for-an-existing-participant) for each).
5. For a tree that is already on disk, preview the CLI import first — it prints
   one line per session and why it would be skipped:
   `python script/import_inbox_batch.py --project longevity`.
6. Queue the eligible sessions:
   `python script/import_inbox_batch.py --project longevity --apply --max-workers 2`.
   `--max-workers` only controls how many conversions run at a time.
7. Review each imported job in **Review & Commit** exactly like a web upload.

**Decision branches:**

- A group is blocked as already uploaded → a committed BIDS session or an
  active/pending job exists; review it instead of creating a duplicate. Failed
  and cancelled attempts may be retried.
- A subject is not registered or a session is not configured → register or
  configure it first; the same checks run again during `/api/init`, so a change
  made after preflight cannot bypass them.
- A session is marked not expected → an administrator must restore it; the
  importer skips it.
- The DICOM `PatientID` disagrees with the folder subject → the importer
  refuses that session. `--include-identity-mismatch` queues it anyway, but the
  job still fails the DICOM check and commit stays blocked until an
  administrator or authorized identity reviewer (`identity_confirm`) override
  with a written non-PHI reason
  ([workflow 5](#5-resolve-a-participant-name-or-identity-conflict)).
- Only one session has to be uploaded → use the small upload in
  [workflow 1](#1-register-a-new-participant-and-upload-ses-01) or
  [workflow 2](#2-add-ses-02-for-an-existing-participant) instead.
- Re-running the importer → safe: it skips everything already queued or
  committed.

**Expected final state:** one pending job per queued session in **Review &
Commit**, nothing written to BIDS, the original inbox items untouched, and every
skipped session explained by the preview.

**What not to do:**

- Do not start a batch while any group is still blocked.
- Do not treat preflight as an upload: it transfers no DICOM pixel data and
  creates no job.
- Do not expect the importer to move inbox items or write BIDS.
- Do not use `--include-identity-mismatch` to bypass identity review.

**Detailed reference:**
[`#large-batch-preflight`](dicom-ingest.md#large-batch-preflight),
[`#bulk-inbox-import`](dicom-ingest.md#bulk-inbox-import),
[`#shared-inbox`](dicom-ingest.md#shared-inbox),
[`#bulk-import-of-an-already-staged-inbox`](dicom-ingest.md#bulk-import-of-an-already-staged-inbox).
