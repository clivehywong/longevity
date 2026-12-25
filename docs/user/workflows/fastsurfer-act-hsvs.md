# FastSurfer ACT-HSVS workflow

Operator guide for the adaptive FastSurfer ACT-HSVS lane in the NeuConn app.

The lane is reached from the sidebar: **🔗 dMRI Analysis** → **🔧 Preprocessing**,
then one of the six pages below.

| Page | What it is for |
|---|---|
| FastSurfer Dashboard | Per-session completion, identity and approval status from a cached local scan |
| FastSurfer Upload & T1 Prep | Record input approvals, transfer approved T1w runs, run T1 preparation and verify its evidence |
| FastSurfer Processing | Record the image target, capability evidence and pool inventory, build the run record, submit approved actions |
| FastSurfer Monitoring | Read-only polling, reconciliation of unconfirmed submissions, new attempt registration |
| FastSurfer Download | Remote task QC and a hash-verified download of one completed attempt |
| FastSurfer Cleanup | Staging-only removal after a verified download |

The pages never connect to the cluster while they render. Every remote call
happens inside an explicit button, and a dry run / preview never opens a
connection at all.

---

## 1. BIDS immutability

The original BIDS tree — local and remote — is read-only for this whole lane.

* T1 preparation works in a **work copy** under
  `<work>/fastsurfer/t1prep/<inventory_hash>/`. The isolated **source** copy
  (`.../source_bids`) is disjoint from the preparation work copy
  (`.../bids`); the source copy is never the remote BIDS root.
* Downloads never write into the local BIDS tree. A local target that resolves
  inside BIDS is refused.
* Cleanup never removes BIDS, remote FastSurfer subject outputs or local
  verified downloads.

---

## 2. Identity evidence and the FastSurfer approval ledger

Two independent records must both be in order before any input may be prepared.

### 2.1 Ingest identity ledger

`identity_review.jsonl` is verified first. If the ledger does not verify, the
page fails closed: no approval, no transfer and no preparation is offered.

Each session then has a canonical identity evidence digest
(`identity_evidence_sha256`) derived from the current identity cases and the
latest ledger decisions. The digest changes whenever the relevant evidence or
decision changes, and it is unaffected by an unrelated append for another
subject.

### 2.2 FastSurfer approval ledger

The FastSurfer approval ledger is a **hash-chained, append-only** JSONL file in
the project's local audit directory. Every event carries a `prev_hash`, so any
tampering is detected and refuses everything.

Four approval kinds exist, all recorded with a fresh account check and a reason
of at least ten characters:

| Kind | What it binds |
|---|---|
| `geometry_input` | the exact current T1w runs (path, run id, SHA-256) and the approved averaging method |
| `identity_input` | the current identity evidence digest of an `approved` session |
| `single_run_exception` | the single run of a one-run session |
| `pilot_include` | an explicit, justified override of an overridable session |

Rules that matter:

* **Idempotency.** Recording an identical payload reuses the active approval
  and appends nothing.
* **Supersession.** A different payload appends a new event and supersedes the
  previous one. Preparation done under a superseded approval id is no longer
  current and needs re-preparation (or a revocation plus a new approval).
* **Staleness.** Currency is re-checked against the *current* runs and the
  *current* identity evidence digest. A changed run or a changed identity
  evidence makes the approval stale and refuses.
* **Revocation.** A revocation appends an event that deactivates the selected
  approval. An earlier still-unrevoked approval for the same kind and session
  becomes active again. Nothing is deleted: no file, no BIDS entry, no
  configuration.
* **Actor freshness.** The approver's account is re-resolved from the users
  file at the moment of the write. A deleted, disabled or demoted approver
  invalidates the approval.
* **`review_required`** is never approvable through `identity_input`; it needs
  an explicit `pilot_include` with a matching override reason code.
* **`rejected` and `unknown`** are never approvable and are never overridable
  by any approval kind.

### 2.3 Pilot include limits

A pilot include may only override an overridable session, and only with one of
the reviewed reason codes `review_required`, `single_session`, `excluded`. A
`rejected`, `unknown` or conflicting identity is refused outright. The recorded
pilot include applies only while its identity evidence digest still equals the
current one.

---

## 3. T1 preparation

### 3.1 Averaging

Multi-run sessions are averaged **unbiased**. The reference is the first run
(`runs[0]`, run index 0); every other run is aligned to it:

1. each non-reference run is aligned to the reference with
   `flirt -in <run> -ref <reference> -dof 6 -omat <matrix> -out <aligned>`;
2. the aligned runs are concatenated with `fslmerge -t` in the order **the
   aligned runs, followed by the reference run**;
3. the mean is taken with `fslmaths -Tmean <output> -odt float` (the output file comes before `-odt float`, as FSL expects).

A single-run session is copied instead, and only with a current
`single_run_exception` approval.

### 3.2 Lock lifecycle

The preparation script creates `<prep_root>/.prep.lock` with an atomic `mkdir`
before it does any work and removes it with a `trap` on exit. A leftover
`.prep.lock` blocks evidence collection and blocks a cleanup; only an
administrator may release it, with the exact owner token, an approval id and a
reason.

### 3.3 Two-phase submission

A preparation submission is planned and recorded **before** `sbatch` runs:

* a pre-`sbatch` failure voids the record and nothing is submitted;
* an `sbatch` outcome that cannot be confirmed leaves the record
  `uncertain` and raises a reconciliation requirement — **never resubmit**;
* a resubmission always needs a **new** `prep_attempt_id`;
* two concurrent active records for the same plan are refused.

Reconciliation reads `squeue` and a widened `sacct` window. Voiding a record as
`proven_absent` requires an administrator, an approval id and a confirmed
absence in the accounting records.

### 3.4 Evidence

Evidence is collected from the **fresh** remote state, never from a
self-claimed file alone:

* the job must be `COMPLETED` in `sacct` and absent from `squeue`;
* `.prep.lock` must be gone and `PREP_COMPLETE` must exist;
* `flirt_version.txt` supplies the tool version;
* fresh `sha256sum` over every source path and the output path must match the
  plan, and `output.sha256` must match the fresh output hash.

The verified result is stored in a local bundle per inventory hash. The
Processing page re-hashes every local source run when it loads that bundle.

---

## 4. Image target and capability gates

* The **image target** records the concrete remote SIF path and its SHA-256.
  A SIF hash equal to a registry index or manifest digest is refused.
* **Capability evidence** is separate: nothing is inferred from an image tag.
  A `2.6.1` / `cu126` target pin is **not** capability evidence.
* `recorded` evidence requires an administrator and a real smoke proof.
* `synthetic` evidence only allows a `plan` preview; real execution stays
  blocked and the page says so.

Real execution needs recorded evidence for `--device cuda` (with NV container
support) **and** for `--device cpu` (with surface support) against the pinned
image identity.

---

## 5. Adaptive pool rules

* The initial GPU pool is the L40 pool. The H20 pool is only usable after its
  **own** smoke evidence exists.
* Only **verified** pools may be used, and only with an explicit node model and
  an explicit `--gres` request. `sinfo` describes what a partition offers; it
  never decides what is requested.
* Concurrency is capped by `min(configured, QOS, account, group)`.
* No `--nodelist`, no job arrays, no automatic retry, and no fallback to a CPU
  partition after a GPU failure.

---

## 6. Run record, submission and reconciliation

* The run spec has a **fixed roster**. Adding a session later requires a new
  spec and a new run state; existing session roots never move.
* A submission is only ever attempted against an `intent="execute"` DAG, and
  only for an action the controller recommends for the very snapshot being
  submitted.
* Every submission is two-phase: the record is written before `sbatch`, the
  script is staged and hash-verified remotely, and only then is `sbatch` called.
* An unconfirmed `sbatch` leaves the record `planned` or `uncertain`. It is
  reconciled explicitly; a `proven_absent` void needs an administrator, an
  approval id and a reason.
* A retry always needs a **new attempt id** and a fresh approval reference.
  Nothing is retried automatically.
* While a staging cleanup is in progress for a run, no new submission starts.

---

## 7. QC rules

* `CortexVol` 200–650 mL and `MeanThickness` 1.5–3.5 mm are **operational
  review ranges**. They are not biological cutoffs and never trigger an
  automatic exclusion.
* A missing required file, a parse failure, a non-finite value or a missing
  unit is a QC **failure**.
* Stats parsing accepts both the legacy four-field line
  `# Measure <name>, <short>, <value>, <unit>` and the real FastSurfer 2.6.1
  five-field line `# Measure <name>, <short>, <description>, <value>, <unit>`.
  Fields are parsed from the right, so a description may contain commas; the
  name is strictly validated (hyphens are allowed, e.g. `BrainSegVol-to-eTIV`)
  and a malformed line, an empty short name, a non-numeric or non-finite value,
  or an empty unit is refused. Parsed measures are looked up by the **short**
  field (field 2), which real output uses for `MeanThickness` and `CortexVol`;
  the first name field is preserved as each entry's `name` attribute. Upstream
  numeric fields are expected to use `%g` / `%f` formatting without thousands
  separators.
* Range and unit checks run **per stats file**, so an outlier in one file is
  never masked by a normal value for the same measure in another file. Each
  finding's message and details identify the source `file` (bare `stats_values`
  are range-checked as one supplied mapping).
* `act_hsvs_ready` requires **all** of: a final-stage (surface) task, a
  completed surface stage, the full default `HSVS_FINAL_FILES` set present, and
  a QC status that is **not** `fail` — a missing required file, a parse error, a
  non-finite (`nan` / `inf`) value or a missing or unexpected unit on a checked
  measure all make the status `fail` and therefore block `act_hsvs_ready`.
  Review-range findings (`CortexVol` / `MeanThickness`) do **not** block
  `act_hsvs_ready`. The required file set is never reduced.

### 7.1 Symlinked output files (FastSurfer 2.6.1)

Real FastSurfer **2.6.1** writes `stats/aseg+DKT.stats` as a **relative
symlink** to `aseg+DKT.VINN.stats` inside the subject root, so a required file
may legitimately be a link rather than a regular file. Remote QC therefore
lists regular files **and** symlinks, and a link counts as present only when it
resolves (`realpath`) to a **regular file strictly inside the canonical subject
root**:

| Link state | Result |
|---|---|
| resolves to a regular file inside the subject root | accepted; its stats are read from the validated canonical target |
| resolves outside the canonical subject root | **refused** (`qc_remote_symlink_escape`) — external content is never followed, read or counted |
| broken link (including a missing parent component), symlink loop, or a target that is not a regular file | not present, so a broken **required** link fails QC through the ordinary missing-file finding |

A symlinked **base** (for example `/home`) is still accepted, because
containment is checked against the canonical root. Hidden entries keep being
ignored.

---

## 8. Verified download

A download copies one completed task attempt to local storage:

1. every declared file is validated remotely: it must canonicalise to a
   **regular file inside the canonical remote root** — a valid internal link is
   accepted and its canonical target is what gets hashed, while a link that
   escapes the root, a broken link, a missing file or a non-regular file is
   refused **before** anything is hashed;
2. the remote SHA-256 map is read (provenance) and stays keyed by the
   **declared** file names;
3. the files are transferred with `rsync -R --copy-links`, so an approved
   internal symlink is **materialised** into a regular local file holding the
   referent's content — a local symlink is never accepted;
4. every local file is re-hashed and compared with the remote digest;
5. a `DOWNLOAD_VERIFIED.json` marker is written and bound to the spec, the
   session and the attempt.

A validate/transfer retarget race (the remote link changing between `realpath`
validation and `rsync --copy-links`) is theoretical only: local hash
verification refuses any mismatch and no `DOWNLOAD_VERIFIED.json` is written
in that case, while already-downloaded unverified files are preserved for
diagnosis.

The local BIDS tree is never a download target. The marker is what later
authorises a staging cleanup.

---

## 9. Staging-only cleanup

Only two remote shapes are ever removable:

* `<work>/fastsurfer/staging/<spec_hash>` — the run staging directory;
* one per-session preparation directory `.fastsurfer_t1_prep`.

Never removed: BIDS, remote FastSurfer subject outputs, local verified
downloads.

Gates before anything is removed:

* a hash-verified `DOWNLOAD_VERIFIED.json` for the exact session and attempt,
  cross-checked against the spec, the remote hash manifest and the local files;
* the session must be idle in the recorded state;
* the remote lock (`lock` / `.prep.lock`) is probed, and the removal itself
  re-tests the sentinel inside the same command;
* an administrator account, a cleanup approval id and a reason of at least ten
  characters — these are required for the **preview** as well as for the
  execution, so a preview never runs for a non-administrator;
* the exact typed token `CLEANUP <cleanup_id>`, with a **fresh** `cleanup_id`
  for every cleanup.

A T1 preparation cleanup means the T1 average must be prepared again before the
next run. If a controller died mid-cleanup, an administrator can clear the stuck
`cleaning` flag with `clear_stuck_cleaning_flag` (approval id and reason
required).

---

## 10. Gates still required before real HPC production

The lane is wired end to end, but real production runs still need:

1. a **read-only HPC verification approval** before any live cluster read;
2. a **separate `sbatch` approval** to pull or build the container image by
   digest;
3. a **2.6.1 capability smoke on the L40 pool** before the H20 pool is used;
4. **identity-cleared pilots** on approved candidates, written into new version
   roots;
5. a **QSIRecon 26.0.1 ACT-HSVS smoke** before any production wave.

Until those exist, every real submission stays refused by the capability gate,
and that is the intended behaviour.
