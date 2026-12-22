# TXN-RUN — crash-safe, truthful run and pTFCE lifecycle

**Status:** implemented on a detached worktree at the published HEAD
`cf7c9e5aedce138dd5354efccad9e6abadeea283`, revised for the deep-review
findings and the user-approved re-submission policy. **No real study data, no
real subject identifier, no HPC job, no real analysis, no real remote call, no
app restart, no commit and no push were involved.** Every remote interaction in
the tests is a synthetic in-memory fake connection.

| Artifact | Path |
|---|---|
| Fault instrument | `neuconn_app/utils/run_fault_injection.py` **(new)** |
| Run lifecycle | `neuconn_app/utils/group_voxel_run.py` |
| Pipeline terminal states | `neuconn_app/utils/group_voxel_pipeline.py` |
| pTFCE lifecycle | `neuconn_app/utils/group_ptfce_adapter.py` |
| Read-only read-back | `neuconn_app/utils/group_custom_run_results.py` |
| Pre-sbatch ledger | `neuconn_app/utils/pre_sbatch_ledger.py` **(new)** |
| Pre-sbatch sequence | `neuconn_app/utils/xcpd.py` |
| Tests | `tests/test_txn_run_lifecycle.py` **(new)**, `tests/test_txn_run_remote_side_effects.py` **(new)** |
| Crash drivers | `tests/txn_run_crash_driver.py` **(new)**, `tests/txn_run_remote_crash_driver.py` **(new)** |

---

## 1. The false-success that was closed

`write_run_outputs` used to write `status.json` with `status = "ok"` as soon as
the **model** outputs were complete — that is, *before* any inference step ran.
A process killed between the model write and the end of inference therefore left
a run whose own `status.json` claimed `ok`, and the best-effort annotation could
leave the same record behind when its own write failed.

The read-only panel already reported that signature ("completion cannot be
confirmed"). It still does, unchanged in meaning and still read-only — but a run
in that state could still be **carried forward** as a finished result. This lane
closes that.

## 2. Explicit lifecycle

`status.json` carries an explicit lifecycle, declared by
`lifecycle_version = "group-voxel-run-lifecycle/1"`:

| lifecycle | meaning |
|---|---|
| `running` | model outputs being written, or inference has not recorded a terminal outcome |
| `success` | model outputs **and** inference metadata complete |
| `partial` | at least one contrast's inference completed, not all of them |
| `failed` | inference raised before any contrast's inference completed |
| `refused` | a guard refused the inference step (failure-fraction policy, or a pTFCE target / resel guard) |
| `summary_failed` | **every** contrast's inference completed, but the run's own completion record (`execution_summary.json`) could not be written |

`summary_failed` exists so that "the record could not be written after a fully
successful inference" is never confused with "inference failed". It keeps
`inference_status: "ok"` — truthful — while the lifecycle says the run is not a
confirmed completed result.

`write_run_outputs` writes `running` — never `ok` — and only
`group_voxel_pipeline._record_inference_status` turns it into a terminal state.
`lifecycle` is a **required** argument there: no default collapses a refusal, a
partial run and a completion-record failure into one token.

### Marker ordering, the read-only pre-flight and the replacement sweep

Before an `overwrite=True` replacement touches anything, a **read-only
pre-flight** (`_validate_replaceable_run`) checks exactly what the sweep would
later delete: only this module's own known top-level files and the two known
artifact directories, no symlink anywhere, and inside each artifact directory
only safe-named sub-directories holding only that tree's known files. A
refusal therefore happens **before** the `running` marker is written and before
anything is removed, so a valid completed run that carries an unrelated file
(`NOTES.txt`) or a symlink stays **byte-identical and status-identical**.

Only after that validation passes is the `running` marker written — and it is
written **before** `_replace_existing_run`, which keeps it. A crash during the
sweep therefore cannot leave the previous record's terminal claim next to
artifacts that have already been removed.

### The classifier and the resume gate

`group_voxel_run.classify_run_lifecycle(run_dir)` is a **pure read** returning
`lifecycle`, `complete`, `ambiguous_ok`, `missing_completion_records` and
`reasons`. `complete` is `True` only for a run whose own records confirm it.

`group_voxel_run.run_resume_refusal(run_dir)` returns `None` only for a
confirmed-complete run. **This is the single read-only gate**, and
`execute_plan` uses it (through `_refuse_an_unconfirmed_existing_run`) before
any input is loaded, so an ambiguous `ok` directory can never be resumed as a
completed run.

### Historical records are not rewritten

A record that does **not** declare `lifecycle_version` keeps the historical
evidence rule: `ok` **and** an `execution_summary.json` **and** a recorded
`inference_status` is a finished run. Its output tree is deliberately not
re-verified, because the layout predates this contract. A record that *does*
declare the lifecycle version is verified strictly.

`discover_custom_runs` also returns `lifecycle` and `completion_confirmed` per
run, so no consumer can mistake an unconfirmed run for a completed one.

### Read-back wording

The read-only panel gives each state its own wording: `success` says nothing,
`unknown` says nothing (no completion claim to doubt), the ambiguous legacy
`ok` keeps its "completion cannot be confirmed" warning, an `incomplete` record
that contradicts its own claim gets its own sentence, `summary_failed` gets its
own sentence, and `running` / `partial` / `failed` / `refused` keep "this run
did not complete".

## 3. pTFCE lifecycle

`group-ptfce-adapter/2` is **not** bumped. The lifecycle is additive:

* a `running` marker is written **before** any artifact of a previous record is
  removed;
* every exit path records a terminal lifecycle: `success` (`status: "ok"`, so
  the existing resume gate is untouched), `failed` for a tool or tool-output
  failure, and `refused` for a guard refusal;
* `PTFCERefusalError` is **public** (still a `PTFCEAdapterError`), so the
  pipeline can map a refusal to `LIFECYCLE_REFUSED` instead of `failed`;
* a `SIGKILL` leaves `running`, which `ptfce_lifecycle` reports as such;
* `run_ptfce_one_sided` refuses — read-only — to take a `running` directory
  over unless `force=True`;
* `is_complete` / `resume_target_refusal` additionally require a declared
  `lifecycle` to be `success`. A record with **no** `lifecycle` key is
  historical and resumes exactly as before, so the corrected `fwe_p2z`
  boundary guard and the pre-fix-band refusal are unchanged.

## 4. Fault injection — two independent opt-ins

A fault fires only when **both** hold:

1. `NEUCONN_TXN_RUN_FAULT` names the point; **and**
2. the process is inside an active pytest session (`PYTEST_CURRENT_TEST` is
   present and non-empty).

The second condition makes the instrument impossible to trigger from the shipped
application: a Streamlit app, a CLI run, a SLURM job or a cron job can never arm
a point whatever its environment contains. `armed_points()` returns an empty
mapping outside a test session, so an armed variable in production is inert
rather than dangerous. Modes: `raise`, `kill` (`SIGKILL`), `exit`
(`os._exit(70)`). An unknown mode raises, so a typo cannot silently disable a
fault.

Boundaries: `status.write.*`, `run.sweep.*`, `spec.write.*`, `model.write.*`,
`run.write.*`, `inference.write.*`, `inference.summary.write.*`,
`inference.status.write.*`, `ptfce.status.begin.*`, `ptfce.input.write.*`,
`ptfce.smoothest.*`, `ptfce.r.*`, `ptfce.metadata.write.*`,
`ptfce.status.write.*`, `xcpd.remote.mkdir.*`,
`xcpd.remote.upload.{sublist_upload,script_upload}.*`, `xcpd.remote.gate.*`,
`xcpd.remote.remove_description.*`, `xcpd.remote.sbatch.*`.

Hard-kill cases run in a **subprocess** and assert `returncode == -SIGKILL`; the
`exit` mode asserts `returncode == 70`. One boundary is deliberately past the
claim: `inference.status.write.after` fires *after* the terminal `success`
record, and a fault there leaves a genuinely complete run.

## 5. Pre-sbatch remote side effects

The sequence is now:

1. acquire a per-pipeline **non-blocking** liveness lock (`flock` on
   `.xcpd_<pipeline>.submission.lock` in the run root);
2. refuse if any unresolved ledger exists for this pipeline — the scan **fails
   closed**: a root that is not a directory or cannot be listed raises, and a
   ledger that cannot be read as a JSON object is reported as pending, never as
   clean;
3. write a local ledger **before** the first remote effect, and append to it
   before each subsequent one;
4. `mkdir -p <base>/logs`;
5. upload the sublist, then the script;
6. `reverify_execution_fd_gate`;
7. `rm -f <output>/dataset_description.json` — after the final gate and
   immediately before `sbatch`, because it cannot be restored;
8. `sbatch`.

### Per-effect outcomes

`created`, `reverted`, `replaced`, `removed`, `no_op`, `attempted_unknown`,
`probe_unknown`, `not_reverted`, `not_attempted`.

`created` / `replaced` / `no_op` are decided by one shared classifier
(`_effect_outcome`) from the pre-effect existence probe:

* **`log_dir`** — `mkdir -p` on a directory that **already existed changes
  nothing**, so it is `no_op`, **not** `replaced`;
* **the fixed-name uploads** — an existing file is **`replaced`**: recorded,
  **not** restored, and it does **not** block the next submission on its own
  (the user-approved re-submission policy). The message never claims the remote
  tree is as it was;
* **the stale `dataset_description.json`** — present → `removed`, absent →
  `no_op`.

* **`probe_unknown`** — the existence probe could not be trusted. It is
  **never** read as `created` and **never** as `no_op`, on the success path, on
  a failure path and on a kill path alike. Nothing is reverted and no undo is
  authorised; the next submission is blocked.
* **`attempted_unknown`** — the effect was **in flight** when the process died
  or raised, before its landing could be confirmed. It is **never** rolled back
  and **never** reported as clean; it blocks the next submission. **Only** the
  effect that was in flight at the failure carries this outcome: effects that
  landed earlier are `created` / `replaced` / `removed` / `no_op`.
* **`removed`** (stale `dataset_description.json`) remains a blocking residual.
* **`not_reverted`** — the undo command ran but reported a non-zero exit status
  or an error. `reverted` is only recorded on exit status `0`.

### Ledger outcomes

`submitted`, `clean`, `replaced`, `residual`. Only `residual` (and an
unresolved/unreadable ledger) blocks the next submission.

### What the refusal message lists

`_describe_unreverted` lists **every effect that was attempted and not
reverted** — not only `attempted_unknown`. `created`, `replaced`, `removed`,
`no_op`, `probe_unknown`, `not_reverted` and `attempted_unknown` all appear; only
`reverted` (undone with exit status 0) and an effect that was never attempted
are omitted. Whether an effect is listed is decided by its `attempted` flag, not
by the placeholder `outcome` written before its command ran, so a hard kill
between the command and its confirmation still lists the in-flight effect.

A pending refusal additionally prints the ledger's **recorded residual notes**
and, whenever `sbatch` was reached, an explicit warning that **a job may
exist** — naming the recorded job id when there is one — telling the operator to
check `squeue` / `sacct` before deleting the ledger or re-submitting, and
stating that deleting the ledger does **not** cancel a job.

`sbatch_attempted` is persisted **immediately before** `conn.execute(sbatch …)`,
so a hard kill inside that call still leaves a record that a job may exist.

### The pending scan fails closed

`pending_ledgers` walks the tree with an explicit `os.scandir` (imported at
module level so a test can replace it deterministically — a `chmod`-based
permission test is unreliable for a process running as root). A root that is
missing returns `[]` (provably empty); a root that is **not a directory**, that
**cannot be opened** (permission denied, I/O error, vanished mount) or whose
entries cannot be typed **raises** `PreSbatchLedgerError` rather than reporting
clean. A ledger file that cannot be read as a JSON object — or that is a symlink
— is returned as a **pending** entry with the synthetic outcome `unreadable`.

### The `sbatch` boundary

The state is classified from the output **and** the exit status
(`_classify_sbatch`):

| exit status | job id in output | state | effect |
|---|---|---|---|
| `0` | yes | `accepted` | submitted |
| `0` | no | `accepted_unknown_id` | a job WAS submitted, id UNKNOWN → residual, files kept, blocked |
| **positive non-zero** | **no** | `refused` | no job exists → created effects reverted |
| **positive non-zero** | **yes** | `unknown` | contradictory: a job may exist → residual, files kept, blocked |
| **negative / missing** | any | `unknown` | no status from the transport (Paramiko convention) → residual, files kept, blocked |

Only a **positive** non-zero exit status **with no job id** is treated as
"no job was submitted". A negative or missing status, and any output carrying a
valid job id, are **never** treated as a refusal: nothing is deleted and nothing
is reported as clean. A parsed job id is returned alongside an unknown state so
the residual can name it. A failure at the `xcpd.remote.sbatch.before` fault
point has not called `sbatch` at all, so it is a clean "no job was submitted".

The job id itself is accepted **only** from SLURM's explicit
`Submitted batch job <digits>` line; there is deliberately **no** trailing-token
and **no** trailing-digit fallback: a warning line, a banner, a duration or any
other numeric output must never be guessed into a job id.

### A ledger-write failure after an accepted job

`_resolve_submitted_safely` never loses an accepted job: it attempts a fallback
record carrying the job id, and if that also fails it raises a
`PreSbatchLedgerError` whose message contains the job id, an unambiguous
"a job WAS submitted" warning and the remote script / sublist paths, so an
operator can reconcile it. No silent loss.

### Concurrency

The non-blocking lock is held across the pending scan **and** the whole
pre-sbatch sequence, so two concurrent submissions for the same pipeline cannot
both pass the scan and clobber each other's remote files. A second submission
is refused immediately with an actionable message instead of queueing. The lock
is advisory and says nothing about remote state; reconciliation and the recorded
outcome are unaffected.

### Why this is a ledger and not a transaction

It records, reverts only what it provably created, and makes an interrupted
submission detectable and blocking. It does **not** make several remote
mutations atomic.

### TXN-CORE journal: evaluated, not used here

`neuconn_app/utils/txn_journal.py` was evaluated and deliberately **not** used:

* for the run and pTFCE directories, rollback means **deleting analysis
  outputs**, and the pre-image path is bounded by `MAX_PREIMAGE_BYTES` — a
  pTFCE directory's NIfTI outputs exceed it;
* for the remote pre-sbatch sequence, the journal's recovery **retires the
  record** once its local steps roll back, which would discard exactly the
  remote residual the ledger must keep.

## 6. Residual risks — stated exactly

* **No global atomicity.** Every individual write is atomic; no sequence of
  writes is.
* **No full TOCTOU elimination.** The check-to-launch window is narrowed to the
  last instant before `sbatch`; it is not closed.
* **Scheduler-side revocation is not implemented and is not claimed.** `sbatch`
  *submits*, and SLURM may start the job minutes or hours later, after a
  revocation or a configuration edit. Closing that needs scheduler-side
  cooperation — a job-side re-check in the generated SLURM script, or cancelling
  the job on revocation — which is **not** implemented. Deleting a ledger file
  does **not** cancel a job.
* **The remote atlas dataset rsync is pre-existing, idempotent, and outside this
  ledger.** `_sync_remote_xcpd_atlas_dataset` runs **before** the ledger is
  written and **before** the final FD-gate re-check, so a refusal after it can
  leave an already-synced (idempotent) remote atlas dataset that no ledger
  records. Re-running the submission re-syncs it; it is not reconciled here.
* **A refused attempt can leave an empty run artifact directory.** The
  directory is created before the pending scan can refuse. That is a local
  artifact, not a remote side effect, and the ledger does not reconcile it.
* **The shared remote log directory has an undo race.** `rmdir <base>/logs` is
  only issued when the directory did not exist before this submission, but the
  directory is **shared** across pipelines and other writers. Another writer can
  add a file between the probe and the undo; the undo's exit status is checked,
  so that becomes a `not_reverted` residual rather than a silent success, but the
  race itself is not closed.
* **Other `sbatch` submission paths are unreviewed.** This lane covers only
  `neuconn_app/utils/xcpd.py::start_remote_xcpd_run` (and, through it,
  `start_xcpd_parallel` / `start_xcpd_chain`). The following submit jobs and
  were **not** reviewed, instrumented or tested here, and make no claim to the
  lifecycle or ledger guarantees above:
  * `neuconn_app/utils/hpc.py` — `submit_job()` and the per-label submission
    path (fMRIPrep);
  * `script/hpc_submit_group_level.py` — the group-level submitter, including
    its own `_extract_job_id`;
  * `script/hpc_job_manager.py` — the job manager submitter;
  * `script/hpc_submit_subject_level.py` — the subject-level submitter.
  The group-level submitter's remote side effects are covered by
  `neuconn_app/utils/group_custom_hpc.py`, which is a separate lane and is not
  claimed here.
* **A `running` pTFCE directory does not say whether its owner is alive.** The
  marker is deliberately conservative: takeover requires `force=True`.
* **A hard kill inside the pre-sbatch sequence leaves remote effects whose
  landing is unknown.** The ledger records them as `attempted_unknown` and
  blocks until an operator reconciles and deletes it.
* **The removed `dataset_description.json` cannot be restored.** XCP-D
  recreates it on its next run.
* **The remote existence probe is a single `test -e`.** It is a point-in-time
  observation; a concurrent writer can still change the answer before the
  delete. The advisory submission lock does not close that remote race.
* **Environmental, unrelated to this lane:** `tests/test_seed_catalog.py`,
  `tests/test_xcpd_outputs.py`, `tests/test_compute_network_connectivity_xcpd.py`,
  `tests/test_connectivity_workflow.py` and one `tests/test_validation.py` case
  fail when the gitignored atlas packs / derivatives data are absent. Those
  failures are identical at the pristine HEAD.
