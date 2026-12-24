# HPC resource policy, discovery and fallback

Status: developer reference for `neuconn_app/utils/hpc_resources.py`,
`script/hpc/run_batch.py` and the Settings **Resource Discovery and Planning**
section.

This document describes what the code actually does. It does **not** claim that
a full orchestrator or an automatic dependency DAG exists: the batch script
still writes individual SLURM scripts and submits them one at a time from its
own `--submit` path.

## 0. Scope: where the CPU fallback actually exists

The `auto` → CPU fallback described in this document exists in exactly two
places:

1. the **planner library** `neuconn_app/utils/hpc_resources.py`
   (`plan_workload` / `discover_partitions`), and
2. its **only generator consumer**, the *untracked legacy helper*
   `script/hpc/run_batch.py`.

Everything else is configuration editing or read-only discovery:

* **Settings does not invoke the planner.** The administrator section imports
  `discover_partitions` only; it never imports or calls `plan_workload`, never
  renders a SLURM string and never submits anything.
* **There is no active FastSurfer workflow in the app.** No page plans,
  generates, uploads, submits, monitors, downloads or retries a FastSurfer
  segmentation or surface job. The app's preprocessing pages cover fMRIPrep and
  XCP-D only.
* **There is no unified dependency DAG, health-state or per-stage retry
  orchestrator.** The manual retry/restart controls and the persisted
  `.neuconn/*.json` workflow state of the fMRIPrep and XCP-D pages are
  separate, pre-existing per-workflow features. They are not orchestrated
  together, they do not know about FastSurfer, and they do not re-plan a
  workload when a job fails.

Read the rest of this document as a description of a **library plus one legacy
generator**, not of a shipped end-to-end pipeline.

## 1. Where the pools come from

Every planning input comes from `hpc.resources` in the active project's
configuration:

```yaml
hpc:
  resources:
    allowed_partitions: []     # optional allowlist applied to both pools
    gpu_partitions: []         # ORDERED; order is preserved, not a SLURM priority
    cpu_partitions: []         # ORDERED
    modules:
      container: ""            # module loaded for the container runtime
      gpu: ""                  # extra module loaded only for a GPU plan
    workloads:
      <name>:
        device: gpu | cpu | auto
        allow_cpu_fallback: false
        max_concurrent: 2
        container_image_key: fastsurfer     # key under hpc.singularity_images
        device_flag_family: fastsurfer      # enables --device validation
        gpu: {cpus: 4, mem: "8G", time: "01:00:00"}
        cpu: {cpus: 8, mem: "16G", time: "05:00:00"}
```

`neuconn_app/config/default_config.yaml` ships **empty** pools and no workload.
An unconfigured project therefore fails to plan with an actionable message
instead of inventing a partition. Concrete pool names live only in a project's
own configuration file (for example `longevity_config.yaml`), which is the one
sanctioned place for cluster facts.

`neuconn_app/config.py` hydrates the *shape* of `hpc.resources` and
`fastsurfer` (`mode`, `allow_cpu_fallback`) but never defaults a partition, a
module or a path.

### Who actually reads `hpc.resources`

The block is consumed by a short, closed list. Nothing outside this list reads
it, and nothing outside this list plans a workload from it:

| Consumer | What it does with `hpc.resources` |
|---|---|
| `neuconn_app/config.py` | Hydrates the **shape** only: empty pools, empty `modules`, empty `workloads`. Never defaults a partition, module or path. |
| `neuconn_app/utils/hpc_resources.py` | The planner library: `plan_workload()` reads the pools, allowlist, modules and workload entries; `discover_partitions()` does not read the block at all. |
| `neuconn_app/pages_settings/settings_page.py` | Administrator section. Reads and edits `gpu_partitions`, `cpu_partitions` and `workloads.fastsurfer_seg.device` / `.allow_cpu_fallback`, and mirrors the last two into the declarative `fastsurfer.mode` / `fastsurfer.allow_cpu_fallback` keys. Calls `discover_partitions` only. It does **not** edit `allowed_partitions`, does **not** edit the `fastsurfer_surf` workload, and never calls `plan_workload`. |
| `script/hpc/run_batch.py` | **Untracked legacy generator.** The only caller of `plan_workload` in the repository. See section 5. |
| `tests/test_hpc_resources.py`, `tests/test_hpc_fastsurfer_scripts.py`, `tests/test_settings_resource_persistence.py` | Static/string tests over the library, the generator and the Settings section. |

`neuconn_app/utils/hpc.py` — the fMRIPrep and XCP-D submission path — does not
read `hpc.resources`; it uses `hpc.slurm` and its own explicit resource
arguments. No other page, utility or script reads the block.

## 2. Discovery

`discover_partitions(connection, timeout)` runs exactly one fixed read-only
command through an **already open** `HPCConnection`:

```
sinfo -h -o '%P|%a|%T|%D|%C|%G|%l'
```

Fields: partition (with the scheduler's default marker), availability, state,
node count, CPUs as `A/I/O/T`, GRES, and the partition time limit.

Rules:

* The module creates no transport of its own — no `subprocess`, no second SSH
  client. It only calls `connection.execute(...)`.
* Nothing runs on page render. The fMRIPrep and XCP-D **Fetch Partitions**
  controls and the Settings **Discover Partitions** button are the only callers,
  and each runs the query only when pressed.
* The default-partition `*` marker is stripped **from the partition field only**.
  The previous implementation piped the whole output through `tr -d '*'`, which
  silently corrupted every other field.
* Repeated rows for one partition are merged in first-seen order (the scheduler
  emits one row per node-state group); nodes and CPU counters are summed and
  states/GRES are unioned.
* Failures are actionable, never silent: a non-zero exit status, an empty
  answer, a malformed row, a malformed CPU field, a non-integer node count and a
  transport error each raise `ResourceDiscoveryError` naming the offending line
  or status.

### Capability is never inferred from a name

A partition is GPU-capable **only** when its own GRES field reports a GPU. A
partition whose name contains "gpu" but whose GRES is `(null)` is not
GPU-capable; a partition named "cpu" that reports a GPU GRES is.

### Discovery is not capacity proof

`sinfo` reports partition metadata. A successful discovery proves only that the
scheduler answered and that a partition exists with the reported availability,
state, node count, CPU counters, GRES and time limit. It does **not** prove:

* that any CPU or GPU is **free** — no planning decision gates on idle CPUs;
* that the configured **account** is valid or associated with the partition;
* that the **QOS**, GRES request, memory or concurrency limits would be
  accepted;
* that a submitted job would be **accepted at all**, or where it would be
  placed.

A plan that used an inventory always carries a note saying so, and the scheduler
decides placement. A discovery result is an eligibility filter, never a
guarantee.

### The requested wall time is not checked against the partition limit

`PartitionInfo.time_limit` is parsed and shown in the read-only table, but
`plan_workload` never compares it with the workload's requested `time`. The
requested value is copied into `#SBATCH --time=` unchanged. A request longer
than the partition limit is therefore rejected by the scheduler at submission
time, not by the planner, and no plan is refused for it.

## 3. Planning

`plan_workload(config, workload, inventory=None)` returns a frozen
`ResourcePlan` containing the ordered partitions, the deterministic
comma-separated `--partition` argument, CPUs/memory/time, max concurrency, the
SBATCH directives, the module loads, the container exec flags and the tool
flags.

* **Order and allowlist.** The configured pool order is preserved. A
  non-empty `allowed_partitions` filters both pools. When an inventory is
  supplied, only partitions that were reported **and** are usable (available and
  not wholly blocked) survive; a configured partition the discovery never
  reported is not eligible.
* **Multiple same-device partitions** are returned as one deterministic
  comma-separated list, e.g. `--partition=<first>,<second>`. The configured
  order is preserved so the emitted string is reproducible — it is **not** a
  SLURM placement priority. SLURM decides which of the listed partitions
  actually places the job, and may place it on any of them.
* **`device: gpu`** requires an eligible GPU partition and errors otherwise.
* **`device: cpu`** plans from the configured CPU pool (after the allowlist) and
  needs **no discovery at all**. `plan_workload(config, w, inventory=None)`
  returns a CPU plan whenever that pool is non-empty. An inventory, when one is
  passed, only *filters* the pool; it is never a precondition for an explicitly
  requested CPU plan.
* **`device: auto`** prefers GPU. It produces a CPU plan **only** as a
  *fallback*, and that fallback requires **both** `allow_cpu_fallback: true`
  **and** a **successful inventory passed explicitly** by the caller, proving
  that no configured GPU partition is usable.
* **Only the `auto` fallback depends on discovery.** With `inventory=None`,
  `auto` never degrades to CPU: it plans GPU or raises. A failed, unknown or
  absent discovery therefore cannot turn any plan into a CPU plan — but an
  explicit `device: cpu` workload does not need discovery in the first place.
* **There is no runtime GPU-failure → CPU rerun.** The device is chosen before
  submission and stays fixed.
* **The requested wall time is never compared with a partition limit** — see
  section 2. The planner copies the configured `time` into `--time=` and does
  not consult `PartitionInfo.time_limit`.

## 4. Device-specific execution options

| | GPU plan | CPU plan |
|---|---|---|
| `#SBATCH --gres=` | yes (`gpu:1` by default) | **never** |
| GPU module load | yes | **never** |
| Container exec flag | `--nv` | **never** |
| FastSurfer tool flag | none | `--device cpu` |

The `--device cpu` flag is validated against the pinned image tag without
running anything: `FASTSURFER_DEVICE_SUPPORT` maps known FastSurfer versions to
the `--device` values they accept, and the version is parsed from the configured
image file name.

**This check fails closed.** A CPU plan is produced only when the pinned image
tag was matched against a known `--device` value list *and* that list contains
`cpu`. This is the image-verification precondition for a CPU plan of the
`fastsurfer` device-flag family; it is independent of discovery, and it applies
to an explicit `device: cpu` workload exactly as it applies to an `auto`
fallback (section 3). Otherwise planning is refused with a `ResourcePlanError`
that names the image and the versions that are verified:

* a **known-unsupported** tag (matched, but `cpu` is not in its value list) is
  refused;
* an **unrecognised or unparseable** tag, and a **missing** image, are refused
  too — an unverified `--device cpu` is never emitted, so no script string can
  be generated from an unverified plan;
* the currently pinned `2.5.4` image supports `cpu` and still plans normally.

### An unknown version fails closed for **both** workloads

The check is per plan, and it applies to every CPU plan of the `fastsurfer`
device-flag family. In practice that means:

* **Surface** is CPU-only, so an unrecognised or missing image tag refuses the
  surface plan **always** — with or without an inventory — and therefore refuses
  the whole `plan_fastsurfer()` / `generate()` call.
* **Segmentation** is refused in the same way whenever it would need a CPU plan
  (an `auto` fallback, or `device: cpu`). A **GPU** segmentation plan emits no
  device flag at all, so it needs no verification; but because the generator
  always plans segmentation and surface together, an unverified tag still stops
  the run before any script string exists.

There is no partial success: either both FastSurfer plans are produced, or
nothing is.

### No image change, and no 2.6.1 support

`FASTSURFER_DEVICE_SUPPORT` contains exactly one entry, `2.5.4`. Nothing in this
document, and nothing in this change, pins a different image or adds a newer
FastSurfer version to that table. A newer release must **not** be assumed to
support `--device cpu`: until it is added to the table, planning a CPU FastSurfer
workload against it fails closed.

Upgrading the pinned image is a **separate, controlled change**. It would need
at least:

1. the new version added to `FASTSURFER_DEVICE_SUPPORT` **with** a test that
   proves the emitted `--device` values, and a decision about whether `cpu` is
   genuinely supported;
2. **new output and work roots** for any rerun — never replace anatomical
   inputs in place while dependent outputs are retained;
3. **triage of the existing 2.5.4 outputs** before anything is compared across
   versions: the surface products (a rare severe surface-collapse issue is
   documented for the 2.5.0–2.6.0 range) and the `VentricleChoroidVol` outputs
   (fixed in the newer release line). The project's own review of this is
   recorded in
   `docs/archive/delivery-notes/2026-12-18-neuconn-functional-imaging-handoff.md`.

None of that is done by this policy document, and none of it is implied by it.

There is no administrator override for this. `ResourcePlan.device_flag_verified`
is therefore `True` on every plan that is returned: a GPU plan emits no device
flag, and a CPU plan only exists when its flag was verified.

Refusing is deliberate. An unverified `--device cpu` would either fail inside the
container or, worse, silently run on a different device than the plan claims. A
refusal is cheap to fix — pin a verified image version or configure the workload
for a GPU device mode — and it happens before anything is written, uploaded or
submitted.

## 5. Generator wiring

`script/hpc/run_batch.py` keeps its existing split templates but no longer
hardcodes partitions, resources, modules or container flags. `plan_fastsurfer()`
plans the segmentation and surface workloads, and
`fastsurfer_seg_script()` / `fastsurfer_surf_script()` render strings from the
plan. Segmentation uses the configured GPU pool (a multi-partition list).
Because the project's `fastsurfer_seg` workload is configured as `device: auto`,
a CPU segmentation plan is only produced when a caller passes a **successful**
inventory explicitly — that is a property of the `auto` mode, not of the
planner: an explicitly configured `device: cpu` workload plans CPU with no
inventory at all (see section 3). Surface is configured as `device: cpu`, uses
the configured CPU pool, and still depends on the segmentation job.

`generate()` renders **every** script — fMRIPrep, FastSurfer segmentation,
FastSurfer surface and the three XCP-D variants — into memory and validates them
all before it creates the output directory or writes a single file. A refusal
(for example an unverified FastSurfer image tag) therefore leaves no new
fMRIPrep script and no partial output at all. Because both FastSurfer scripts
always come from the same plan and are written together, a new segmentation
script can never end up beside a surface script from an earlier run. Files left
by a previous successful run are not deleted; they are simply not modified by a
refused run.

### This generator is an untracked legacy helper

`script/hpc/run_batch.py` and `script/hpc/run_pilot.py` are **not tracked by
git** (`git ls-files script/hpc` is empty). They are session leftovers, not
shipped application code:

* `run_batch.py` still hardcodes a subject list, an output directory, an SSH
  invocation with a fixed port and user, an rsync invocation and a remote
  `chgrp`/`chmod` step. Only the partition/resource/module/flag part is
  config-driven.
* `run_pilot.py` still carries a combined legacy template with fixed partitions
  and resources. It was deliberately not modified and is stale with respect to
  this policy.

**Neither helper may be committed unchanged, and neither may be run unchanged.**
Running them as they stand would upload data, submit jobs and change remote
permissions using values that are not the project's configuration. They are
reference material for the planner wiring and for the string tests; a real
FastSurfer run needs a reviewed, config-driven replacement.

### Stale legacy text inside the helper docstrings

The helpers are untracked and are **not** edited by this documentation change, so
some of their own prose still contradicts this policy. Identify it as stale
legacy text rather than as policy:

* `script/hpc/run_batch.py`, module docstring: it describes the emitted
  `--partition` argument as a "multi-partition, **priority-ordered** list". That
  wording is stale. The planner preserves the configured order so the emitted
  string is reproducible; the order is **not** a SLURM placement priority (see
  sections 3 and "Known limitations").
* The same docstring says segmentation "only produces a CPU plan when a caller
  passes a successful read-only inventory explicitly". That is accurate **only**
  because the project's `fastsurfer_seg` workload is configured as
  `device: auto`; it is not a general planner rule, and it does not apply to an
  explicitly configured `device: cpu` workload.

`script/hpc/run_pilot.py` carries no such wording but is stale in other respects
(fixed partitions and resources). When either helper is eventually replaced, its
docstring should be rewritten from this document, not the other way round.

### The current helpers are cross-sectional

Both generated FastSurfer scripts loop over sessions and run one
**cross-sectional** invocation per session (`--sid <subject>_<session>` with
`--seg_only` or `--surf_only`). Nothing in `run_batch.py`, in the planner, or
anywhere else in the repository emits a longitudinal (`-long`) FastSurfer
invocation.

The `fastsurfer.longitudinal: "auto"` key in a project configuration is
**declarative only**. `neuconn_app/config.py` hydrates `fastsurfer.mode` and
`fastsurfer.allow_cpu_fallback` and nothing else; `plan_workload` reads
`hpc.resources.workloads.*` and never reads `fastsurfer.longitudinal`. Setting
it changes no plan, no script and no behaviour. Do not read it as evidence that
a longitudinal structural pipeline exists.

## 6. Settings

The **Resource Discovery and Planning** section is administrator-only
(`is_admin(current_user())`, checked before anything is queried). It offers an
explicit **Discover Partitions** button (canonical help
`side_effect.query_remote_partitions`), a read-only cached table of the last
successful result, ordered FastSurfer GPU/CPU selectors, a device-mode selector
and an `allow_cpu_fallback` checkbox. Applying the form edits only the
configuration held in the session; **Save Configuration** persists it.

Settings resolves its file from `st.session_state.active_project_obj.config_path`
— the runtime project registry file the app actually loads — rather than a
disconnected per-user override. There is exactly one write target.

### Settings does not invoke the planner

The section imports `discover_partitions` and nothing else from
`utils.hpc_resources`. It never imports or calls `plan_workload`, never renders
a SLURM string, never uploads and never submits. Concretely:

* the device-mode and `allow_cpu_fallback` controls edit
  `hpc.resources.workloads.fastsurfer_seg` (and mirror the same two values into
  the declarative `fastsurfer.mode` / `fastsurfer.allow_cpu_fallback` keys);
* the selectors edit `gpu_partitions` and `cpu_partitions`;
* `allowed_partitions` and the `fastsurfer_surf` workload are **not** edited by
  this section;
* the fail-closed pinned-image check therefore has nothing to surface here: an
  administrator cannot use Settings to enable an unverified `--device cpu` run,
  because Settings never produces a plan in the first place.

Changing these controls changes what a **future** planner call would do. It
changes nothing that is running, and it does not create a FastSurfer job.

### There is no FastSurfer workflow in the app, and no orchestrator

* No app page plans, generates, uploads, submits, monitors, downloads or
  retries a FastSurfer segmentation or surface job. The preprocessing pages
  cover fMRIPrep and XCP-D.
* There is no unified dependency DAG, no persistent health state, no per-stage
  automatic retry and no gate-aware "run from scratch" action. Those are
  designs, not implementations.
* The retry/restart controls and the persisted `.neuconn/*.json` state of the
  fMRIPrep and XCP-D pages are separate, pre-existing per-workflow features.
  They are manual, they are not orchestrated together, and they know nothing
  about FastSurfer or about `hpc.resources`.
* A **separate, later** adaptive FastSurfer backend exists as a library (see
  section 7): it is not wired into any page, it has no UI, and it has never run
  a real container or a real SLURM job. Everything in sections 0-6 above
  describes the planner library and the legacy generator, which are unchanged.

### How Save Configuration writes

**Save Configuration** does not call the generic `utils.config.save_config`
writer. It runs `settings_page._save_configuration`, which computes an
allowlisted diff and hands it to the conflict-safe writers
`utils.config.patch_config` / `utils.config.replace_config`. The legacy
`save_config()` path without `expected_sha256` writes unlocked and is deprecated;
no Settings path uses it.

**1. Allowlisted diff, never the hydrated document.** The page loads the active
file once per path with `utils.config.load_config_document` and keeps four
session values: the raw mapping, its SHA-256, the hydrated baseline and the
hydrated editing copy. `utils.settings_config.compute_settings_updates(baseline,
current, explicit_updates)` then returns updates **only** for paths in
`SETTINGS_EDITABLE_PATHS` (plus the dynamic `group_analysis.qc_profiles`
subtree). Everything else is never materialised into the project file:

* derived `paths.*` values and the facade's hydration results;
* XCP-D and software defaults that exist only because of the facade — only the
  allowlisted `xcpd.<pipeline>.<key>` leaves for `fc`, `fc_gsr` and `ec` can be
  written, and any other XCP-D key is never persisted;
* generated Singularity bind mounts — `software.singularity_bind_mounts` is in
  `SETTINGS_EXPLICIT_ONLY_PATHS`, so it is written only from an explicit widget
  edit, with `strip_generated_bind_mounts` removing the entries the facade
  regenerates on load;
* keys the project file carries for other subsystems.

Updates are applied with `apply_config_updates` to the **raw** document read
inside the lock (the normal patch path), so raw templates (`${var}`, `~`) and
unrelated keys are preserved. Lists and scalars replace the addressed leaf
wholesale, and the `DELETE` sentinel removes a key without creating intermediate
mappings for an absent path.

**2. Expected SHA-256 and one bounded lock.** Both writers route through
`_conflict_safe_write`, which takes one bounded `utils.paths.file_lock` on the
`<name>.lock` sibling (`SETTINGS_LOCK_TIMEOUT`, 10 s) and, **inside** that lock,
re-reads the file, compares its SHA-256 with the hash loaded into the session and
raises `ConfigConflictError` on a mismatch. A stale hash therefore writes
nothing and creates no backup; the page flags the conflict, keeps the edits in
the session and offers an explicit **Reload from disk and discard my unsaved
edits** control. The candidate is hydrated and validated in memory
(`hydrate_config`) before anything is written, so a candidate that does not
validate leaves the target untouched. A lock that cannot be taken within the
bounded wait raises `TimeoutError` and is reported as a save error.

**3. No-op writes nothing.** When no allowlisted value changed and no imported
document is pending, the page reports that nothing was written and creates no
backup, and returns without touching the file. The writer repeats the guard: a
candidate equal to the document on disk is returned as a reloaded document
without a write or a backup.

**4. One backup, one atomic replace, mode preserved.** `_write_raw_document`
serialises the candidate with `yaml.dump(..., default_flow_style=False,
sort_keys=False)`, refuses a symlink or non-regular target, copies the existing
file to a single timestamped `<name>.<YYYYmmdd-HHMMSS-ffffff>.bak` sibling,
remembers the target's permission bits, and replaces the file through
`utils.paths.atomic_write_text` (same-directory temp file, `fsync`, `os.replace`,
mode reapplied; a new file gets the umask-derived mode). A failed backup,
serialisation, validation or replacement leaves the previous file intact and
leaves no temporary file behind.

**5. Comments are normalised away.** The file is re-serialised from the in-memory
mapping, so formatting is normalised and comments in the previous file are not
preserved. No extra dependency was added to keep them; the previous content —
comments included — is recoverable from the `.bak` sibling created by the same
save.

**6. The active configuration is reloaded from the writer's own document.** The
document returned by `patch_config` / `replace_config` was re-read **inside the
same lock**, so the new session baseline cannot race a concurrent writer. On
success the page replaces the raw mapping, hash, path and hydrated baseline with
that document and sets `st.session_state.config` to its hydrated view, so the
application session configuration is the file that was just written. An imported
document is the one exception in *what* is written: it becomes the new baseline,
the widget edits made after the import are applied to it, and it is written once
through `replace_config` under the same hash and lock.

### Known limitations

* **The configured order is not a placement priority.** `plan_workload` preserves
  the order of `gpu_partitions` / `cpu_partitions` and emits the eligible entries
  as one comma-separated `--partition` list. There is no per-run reordering and
  no scoring, and SLURM — not this list order — decides which of the listed
  partitions actually places the job. This is a property of the emitted
  `--partition` argument and holds regardless of what any page caption or helper
  docstring calls the order; text that describes the list order as a placement
  priority is inaccurate and belongs to its owner to correct (the Settings page
  for UI copy, the legacy helper's owner for its docstring). This document
  deliberately does not restate what those texts currently say.
* **Discovery proves eligibility only.** A successful `sinfo` query does not
  prove free capacity, a valid account, an accepted QOS/GRES request, or that a
  submitted job would be accepted at all.
* **The requested wall time is never checked against a partition limit.** The
  configured `time` is copied into `--time=`; `PartitionInfo.time_limit` is
  parsed and displayed but never compared. An over-long request is rejected by
  the scheduler at submission, not by the planner.
* **The allowlist filters silently at plan time.** A pool entry that is not in a
  non-empty `allowed_partitions` is dropped from the plan without an error. The
  Settings section displays the allowlist in force and names any selected pool
  entry that would be ignored, but the planner itself does not warn.
* **Discovery eligibility is all-or-nothing per partition.** A partition is
  either eligible or dropped; a partially blocked partition is kept if at least
  one reported state is not blocked. Idle CPUs are never used as a signal.
* The multiselect option order is the configured order followed by the remaining
  discovered partitions sorted by name; the selection order therefore follows
  the order shown and cannot express an arbitrary priority.
* `allowed_partitions` and the `fastsurfer_surf` workload are not edited by the
  Settings section.
* The batch CLI has no discovery flag; an inventory must be passed to
  `generate(inventory=...)` explicitly. With the default `None`, the `auto`
  segmentation workload plans GPU (or refuses) and the explicitly configured
  `device: cpu` surface workload still plans from the configured CPU pool — only
  the `auto` CPU fallback needs a successful inventory.
* `FASTSURFER_DEVICE_SUPPORT` is a small hand-maintained table. A newly pinned
  FastSurfer version must be added to it before a CPU plan can be produced; until
  then planning fails closed rather than guessing. The table currently holds
  `2.5.4` only; no other version is supported, and adding one is a separate,
  controlled change (see section 4).
* `fastsurfer.longitudinal` is declarative only; nothing reads it, and the
  current helpers are cross-sectional.

## 7. The adaptive FastSurfer workflow and `hpc.fastsurfer`

Sections 0-6 describe the **planner library** (`hpc_resources.py`) and its one
untracked legacy generator. A separate, later backend implements an adaptive
FastSurfer workflow as a library:

| Module | Role |
|---|---|
| `neuconn_app/utils/fastsurfer_spec.py` | pure run specification, validation and hashing (stage 1) |
| `neuconn_app/utils/fastsurfer_slurm.py` | stage DAG, manifests and SLURM script rendering (stage 1) |
| `neuconn_app/utils/fastsurfer_scheduler.py` | pure submission controller over scheduler snapshots (stage 1) |
| `neuconn_app/utils/fastsurfer_state.py` | atomic, compare-and-swap run state (stage 1) |
| `neuconn_app/utils/fastsurfer_refusals.py` | stage-2 refusal value objects and code registries |
| `neuconn_app/utils/fastsurfer_workflow.py` | cohort roster, image pin, run-spec wrapper (facade over the modules below) |
| `neuconn_app/utils/fastsurfer_t1.py` | T1 run enumeration, work-copy preparation plan, evidence verification |
| `neuconn_app/utils/fastsurfer_qc.py` | segmentation / surface QC verdict |
| `neuconn_app/utils/fastsurfer_hpc_adapter.py` | injected-connection adapter: discovery, snapshot, remote locks, two-phase submit, reconciliation |
| `neuconn_app/utils/fastsurfer_transfer.py` | download verification and staging cleanup |

There is **no UI**, no page calls these modules, and nothing here has ever run a
real container or a real SLURM job. The adapter never opens a transport: it
calls an injected connection object that follows the real
`HPCConnection.execute(command, timeout=...) -> (stdout, stderr, exit_code)`
surface. The real `HPCConnection` has **no rsync method**, so a download
requires an injected `download_runner(local_dest, remote_specs)`;
`fastsurfer_transfer.make_rsync_download_runner()` builds one that shells out
to `rsync` with a list argv (never `shell=True`) and imports `subprocess`
inside the factory only.

A hung `sbatch` cannot be detected by this adapter: `HPCConnection.execute`
waits for the remote exit status, so a command that never returns simply blocks
until the transport gives up. An unconfirmed submission is therefore recorded
as `uncertain` and reconciled by an operator through `squeue` / `sacct`; it is
never marked failed, never voided and never resubmitted.

### Which configuration the adaptive workflow reads

The adaptive workflow reads `hpc.resources`, `hpc.remote_paths`,
`hpc.singularity_images`, `hpc.slurm.account` / `.file_group` / `.umask`, and
the new **non-duplicate** `hpc.fastsurfer` block:

```yaml
hpc:
  fastsurfer:
    entrypoint: "run_fastsurfer.sh"
    seg_extra_args: []
    surf_extra_args: []
    image:
      reference: "docker://deepmi/fastsurfer:cu126-v2.6.1"
      image_version: "2.6.1"
      registry_index_digest: "sha256:d0a8afc6..."
      manifest_digest: "sha256:00c6f6e1..."
      manifest_platform: "linux/amd64"
    t1_tool:
      method: "fsl_flirt_fslmerge_mean"
      module: "fsl/6.0.7"
      fsm_version_note: "verified module name from HPC skill"
```

`hpc.fastsurfer` deliberately carries **no** `cpus`, `mem`, `time`,
`max_concurrent`, pool or module value. Stage resources, pools and environment
modules come from `hpc.resources`; remote paths come from `hpc.remote_paths`;
the container comes from `hpc.singularity_images`. Duplicating any of them here
would create two sources of truth.

### What is *not* read by the adaptive workflow

* the legacy top-level `fastsurfer` block (`mode`, `allow_cpu_fallback`) — it
  belongs to the planner library and to Settings;
* the legacy `hpc.slurm.fastsurfer_partition` / `fastsurfer_cpus` /
  `fastsurfer_memory` / `fastsurfer_time` keys;
* the global `hpc.slurm.max_concurrent_jobs`.

Those keys keep their existing meaning for the planner library and the legacy
generator, and they are unchanged by the adaptive workflow. The legacy pinned
image path (`hpc.singularity_images.fastsurfer`, still `2.5.4`) is also
unchanged, so nothing that reads it changes behaviour.

### The three different digests

`hpc.fastsurfer.image` records **target pin metadata only**:

| Value | What it identifies |
|---|---|
| `registry_index_digest` | the multi-architecture registry index of the tag |
| `manifest_digest` (`linux/amd64`) | the platform image manifest that actually runs |
| *(not configured)* SIF SHA-256 | the local Singularity file that will be executed |

The SIF path and the SIF hash are **explicit caller input**; they are never
derived from a registry digest, and a SIF hash equal to either configured
digest is refused. None of these digests is capability evidence: capability
evidence is supplied separately as recorded `ImageCapabilityEvidence` objects,
and synthetic evidence is refused for real execution.

### The within-session T1 preparation

`hpc.fastsurfer.t1_tool` names the approved method
(`fsl_flirt_fslmerge_mean`) and the environment module. The **actual tool
version is never configured**: it is recorded from `flirt -version` in the
preparation evidence, and an evidence document without it fails. Multi-run
sessions align every non-reference run to run 0 with `flirt -dof 6` into a
named matrix, merge the aligned runs followed by the reference with
`fslmerge -t` and average with `fslmaths -Tmean`; the reference run is never
transformed. A single-run session is a byte copy with a SHA-256 equality check
and needs an explicitly approved exception. Nothing in the Python layer
executes any of this: it renders script strings and verifies evidence against
real file hashes.


### The original BIDS tree is read-only

The within-session T1 average is **never** written into the original BIDS tree.
Every preparation plan targets an isolated, per-inventory work copy:

```
<hpc.remote_paths.work>/fastsurfer/t1prep/<CohortInventory.inventory_hash>/bids
    sub-<id>/ses-<id>/anat/.fastsurfer_t1_prep/
        <sub>_<ses>_T1w_avg.nii.gz
```

* sources are **read** from `hpc.remote_paths.bids`;
* the spec's `hpc.remote_paths.bids` is projected to the work-copy root, so
  every T1 path the renderer emits resolves inside the work copy;
* the work copy is keyed by `inventory_hash` (not by `spec_hash`, because the
  spec itself embeds the preparation BIDS root);
* the rendered script re-checks the guard at run time with `realpath -m`: the
  work prefix (`<work_root>/fastsurfer`) and the read-only source BIDS prefix
  are themselves canonicalised with `realpath -m` before comparison, so a
  symlinked home base works while any target resolving outside the canonical
  work prefix or inside the canonical source BIDS root is refused;
* `sources.sha256` lists `<sha>  <full original remote source path>` and the
  script runs `sha256sum -c "$SOURCES_FILE"` **before** `flirt`, so a truncated
  or corrupt upload fails before any registration;
* `fslmaths "$MERGED" -Tmean "$OUT" -odt float` places `-odt float` **after** the output file (FSL's documented usage) and forces a float output, and the
  provenance document records the source root, the work-copy root, the method,
  the tool module, the input hashes and the output hash.

### Remote locks and pre-sbatch recovery

The remote run lock (`mkdir`, atomic) is acquired **before** any local state is
written, and its owner document (owner token, hostname, pid, timestamp,
submission key) is written and hash-verified before the operation continues. A
held lock reads the owner metadata, refuses with it, and writes **no** local
planned record.

The script is rendered **before** the lock and before any state is written, so
a render refusal leaves no planned record at all. A failure that provably
happened **after** `begin_submission` but **before** `sbatch` -- the plan
timestamp write, the staging directory creation, the script write, the remote
SHA-256 verification, or the atomic rename -- voids the planned record through
`reconcile_unconfirmed(..., proven_absent, ...)` so the same operator may retry
with a **new attempt id**. An unconfirmed `sbatch` leaves the record
`uncertain`.

`release_stale_remote_lock()` releases a lock left by a dead controller for an
exactly matching owner token plus an approval id; with an owner document it
removes the owner file and then `rmdir`, and with **no** owner document it
attempts `rmdir` only (safe, because `rmdir` refuses a non-empty directory).
Every exit code is checked and a failed removal is reported as "lock still
present" -- never as a silent success -- and `rm -rf` is never used on a lock
directory. The controller's own lock release checks both the owner-file `rm`
and the `rmdir` exit codes and appends a structured warning
(`lock_still_present: true`) to the returned diagnostics and command evidence
when the lock remains; it never reports the lock as released while it is still
present.

### Reconciliation window

Reconciliation by job name uses `sacct -X -S <window start> --name=<name>`.
The window start comes from the local plan record (ISO `YYYY-MM-DDTHH:MM:SS`)
**widened backwards by 24 hours by default** (`window_margin_hours`) so a
controller/cluster clock skew can never hide a job that was submitted just
before the recorded plan timestamp; the original plan timestamp and the widened
`sacct_starttime` / `window` are both returned. The documented fallback when no
plan timestamp exists is `1970-01-01T00:00:00`, which is never widened further.
A query that exits non-zero is a command failure and is never read as "no job
exists". A known job id is still queried with `-j`.

### Download provenance and staging cleanup

Declared download file names are relative POSIX names only. The adapter hashes
the files **on the remote side** (`sha256sum` inside the validated remote stage
output root), writes `remote-sha256.json` next to the downloads, verifies every
local file against that **remote** map, and records the remote manifest hash,
both maps and a timestamp in `DOWNLOAD_VERIFIED.json`. Caller-supplied hashes
are never trusted, and a corrupt `remote-sha256.json` is a structured refusal
rather than a raw parse error.

`download_and_verify(connection, request, runner=None)` and
`cleanup_staging(connection, request)` take a `DownloadRequest` /
`CleanupRequest`; the cleanup request names the session and the run state, and
cleanup refuses while that session still has an active or non-terminal record.
The run state itself is **required**: omitting it or passing `None` is refused,
never treated as idle, so cleanup never proceeds with an unknown session state.

**How a `submitted` record is resolved.** Stage 1 keeps
`SubmissionRecord.phase == "submitted"` **forever**:
`fastsurfer_state.apply_decision()` merges scheduler observations into
`state.tasks` and never changes a submission phase. A `submitted` record is
therefore resolved through the matching `(task_key, attempt_id)` observation in
`state.tasks`, not through the phase alone:

| submission phase | matching task observation | treated as |
|---|---|---|
| `planned` / `uncertain` | any (even `completed`) | **active** |
| `submitted` | none | **active** (never idle) |
| `submitted` | `pending` / `running` / `unknown` | **active** |
| `submitted` | `completed` / `failed` / `cancelled` | inactive |
| `voided` | any | inactive |

`ACTIVE_SUBMISSION_PHASES` is still exported unchanged for compatibility; the
`submitted` entry in it means "a submitted record that has not been observed
terminal yet". An unobserved submission is never treated as idle, and a
`planned` or `uncertain` record blocks even when the task says `completed`.

A missing `runner` is refused **before** the connection is touched at all, so
not even a stage-manifest read happens; `dry_run=True` needs no runner and makes
zero remote calls.

The injected runner is `download_runner(local_dest, remote_root,
relative_names)`. `make_rsync_download_runner()` sources every file as
`<user>@<host>:<root>/./<relative_name>` with `-R`, so a nested path such as
`mri/aseg.mgz` lands at `<local_dest>/mri/aseg.mgz` instead of being flattened,
and it passes `-e "ssh -p <port> -o BatchMode=yes"` with the port taken from
`connection.config.port` (default 22, validated to 1..65535).

Stage logs land in the **sibling** directory `<local_root>/stage_logs`, never
mixed into the subject-file relative paths, and are recorded in their own
`stage_logs` map of the marker. A declared name equal to `DOWNLOAD_VERIFIED.json`
or `remote-sha256.json` is refused (`adapter_declared_file_invalid`), so a subject
file can never shadow a verification marker. A pre-existing
`<local_root>/stage_logs` that is a symlink, is not a directory, contains an entry
the current remote listing does not name (`adapter_download_log_stale`), or holds
a symlinked target log path is refused: a verified marker must never sit next to
unreferenced artefacts, so the operator must use a clean per-task `local_root`.

`cleanup_staging` removes only a directory under
`<work_root>/fastsurfer/staging` or `<work_root>/fastsurfer/t1prep`. It never
removes the output root, a shared `subjects` root or an attempt result
directory; it resolves **both** the target and its staging prefix with
`realpath`, so a symlinked base (for example `/home`) is accepted while a
symlinked component that escapes the prefix is refused; and it removes the
target only after the marker, the remote map, the local files and the session
state all still verify. The legacy `cleanup_work` wrapper refuses an output-root
target outright.

### Atomic lock-probe + removal

The execute path first probes the remote active-lock sentinel with the
diagnostic `test ! -e <quoted path>` -- `<target>/lock` for the shared run
staging directory, and `<target>/.prep.lock` for a T1 preparation directory,
where the T1 prep runner (stage 2b) holds `.prep.lock` while its prep job is
active. A non-zero probe (lock present or absence unverifiable, including
transport or permission failure) refuses with `adapter_cleanup_lock_present` and
removes nothing.

The removal itself is then a **single compound remote command**:

```
test ! -e <quoted sentinel> && rm -rf -- <quoted normalised target>
```

The sentinel test and the removal are evaluated by **one** remote shell
invocation, so a lock acquired between the separate diagnostic probe and the
removal can never be removed: the compound command fails as a whole and cleanup
refuses with `adapter_cleanup_command_failed` (exit code plus a stdout/stderr
tail), the local `CLEANED` marker is never written, and no separate `rm -rf` is
ever run. `CleanupResult.command` is the full executed command string; a dry run
builds exactly the same string and makes zero remote calls. The remaining
contract is the lock itself: `submit_action` creates `<spec_hash>/lock` with
`mkdir`, and the UI must offer cleanup only for an idle run and disable new
submissions while cleanup is offered (UI gate in stage 2b).

### Controller ordering with `apply_decision` and `submit_action`

Stage 1's `apply_decision` records **every** action in `decision.actions` as
`planned` via `begin_submission`, whereas stage 2a's `submit_action` refuses
any task that already has a submission record (including a `planned` one) and
performs its own two-phase `begin_submission` -> `sbatch` -> `mark_submitted`.
A `planned` record created for an action that was never submitted blocks both
`submit_action` and cleanup until reconciliation voids it (`proven_absent` plus
an explicit approval id) and a **new** attempt id is approved.

Callers using `submit_action` therefore must never pass unexecuted actions to
`apply_decision`. Merge poll observations only with an observation-only
decision (`actions=()`, for example `dataclasses.replace(decision, actions=())`),
and submit approved actions individually through `submit_action`.

### QC ranges and required files

`CortexVol` 200-650 mL and `MeanThickness` 1.5-3.5 mm are **project
operational review ranges**, not biological cut-offs: a value outside them is a
review flag and never an automatic exclusion. A missing required file, a parse
failure, a non-finite value and a **missing unit** are failures.
`act_hsvs_ready` always requires the full default `HSVS_FINAL_FILES` set; a
caller may add files but a shrunk set is refused. The default file names come
from the FastSurfer 2.6.1 "Output Files" documentation; a local 2.6.1 subject
directory was **not** available to cross-check them.

### Stage 2b-i service layer contracts

Four pure-Python service modules sit between the stage-1 / stage-2a libraries and
the (not yet written) pages. None of them imports `streamlit`, `paramiko` or
`utils.hpc` at module import time, and none opens a transport: a connection
object is only ever received as an argument.

| Module | Role |
|---|---|
| `neuconn_app/utils/fastsurfer_approvals.py` | append-only approval ledger and currency verification |
| `neuconn_app/utils/fastsurfer_cohort_view.py` | read-only local identity / exclusion / participants view |
| `neuconn_app/utils/fastsurfer_t1_runner.py` | T1 source upload, preparation script, two-phase preparation state |
| `neuconn_app/utils/fastsurfer_run_service.py` | project stores, run directories, poll / submit / reconcile / download / cleanup |

**One refusal type.** `fastsurfer_approvals.ServiceRefusal(RuntimeError)` carries
`.code`, `.details` and an optional `.refusals` tuple. The other three modules
import it. A public entry point wraps malformed caller input in a
`ServiceRefusal` and lets an upstream `SpecRefused` / `AdapterRefusal` /
`WorkflowRefusal` pass through unchanged; a raw `AttributeError`, `TypeError` or
`KeyError` never escapes a public boundary.

**Approval ledger.** `fastsurfer_approvals.jsonl` lives in `project.audit_dir`,
is written under an exclusive `utils.paths.file_lock`, is appended with
`flush` + `os.fsync` and is `0o600`. Every event carries `prev_hash` and an
`event_hash` over the canonical JSON of the event minus `event_hash`
(`json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`,
the `identity_ledger.py` pattern). `read_events` **fails closed**: a blank line,
a non-JSON line (including a torn final line), a non-object line, a broken
`prev_hash` link, a wrong schema version, an unknown kind and an `event_hash`
mismatch all raise `approval_ledger_corrupt`. Nothing is repaired, truncated or
skipped. `verify_ledger` returns `False` instead of raising.

Kinds are `geometry_input`, `identity_input`, `single_run_exception` and
`pilot_include`; a revocation is a separate `revocation` event whose
`payload["target_approval_id"]` names the approval it revokes (that field is the
**only** place the target id is recorded). The actor of every recorded approval
is resolved **fresh** through `utils.auth.current_account`; a session-supplied
role string is never trusted.

**Currency.** `require_current_input_approvals` verifies the ledger first, then
requires a current `geometry_input` whose `payload["runs"]` equals the canonical
(current path, run id, hash) list of the current runs -- both sides sorted by
`relative_path`, so reordering can neither cause a false mismatch nor hide a
change -- and whose `payload["method"]` is exactly
`fastsurfer_t1.T1_PREP_METHOD` (`"fsl_flirt_fslmerge_mean"`, the averaging tool
method; the stage-1 `APPROVED_AVERAGING_METHOD` value is the `T1Input` field and
is deliberately not what a geometry approval records). Identity currency binds
the current `identity_evidence_sha256`: an approval recorded against different
evidence is stale. A `pilot_include` supplies identity only when
`allow_pilot_identity=True` and only while its own recorded
`identity_evidence_sha256` still matches. `rejected` and `unknown` are never
approvable and never overridable. When `auth` is supplied, the recorded approver
is re-resolved: a disabled, demoted or de-assigned approver invalidates the
approval (`approval_actor_invalidated`).

**Cohort view is read-only.** `build_identity_cases(project)` with no summary
calls `build_ingest_summary`, which writes the DICOM PatientName caches and the
protocol-check caches, so `fastsurfer_cohort_view` instead builds a read-only
summary (`identity_only=True` with an explicitly supplied identity context,
which skips every cache write and every protocol check) and passes it to
`build_identity_cases(project, summary=...)`. Those imports are function-local,
so importing the module loads no UI and no process spawner. An `approved`
identity record always carries `flags=()` -- stage 2a downgrades an approved
record that still carries flags -- and human text goes into `note`. The local
exclusion reader emits a label only when `bids_excluded` names it and the BIDS
tree does not, so a stale `bids_excluded` entry left behind after data was moved
back never silently drops live data.

**`.prep.lock` lifecycle.** The rendered preparation script acquires
`<prep_root>/.prep.lock` with `mkdir` (a pre-existing lock makes the script exit
**before** the trap is installed, so a lock this job does not own is never
removed), then installs an `EXIT` trap that removes only its own `owner.json`
with `rm -f --` and the directory with `rmdir --`. No `rm -rf` is ever emitted by
this module. `release_stale_prep_lock` is administrator-only, requires an
approval id, a reason of at least ten characters and an exact `owner_token`
match, and reports `t1_prep_lock_still_present` when `rmdir` fails.

**`actions.jsonl`.** Every run directory carries a hash-chained
`actions.jsonl` (`poll`, `submit`, `submit_uncertain`, `submit_refused`,
`reconcile`, `new_attempt`, `download`, `cleanup`, `release_lock`). A corrupt
chain refuses the whole run (`run_audit_corrupt`); nothing is skipped.

**Image target, capability evidence and pool inventory.** `image_target.json`,
`capability_evidence.json` and `pool_inventory.json` live under
`<project.root>/.neuconn/fastsurfer/` with append-only `*_history.jsonl`
siblings. A `recorded` capability record requires an administrator; a `synthetic`
one may be recorded by an analyst and still blocks `intent="execute"`. The store
refuses a duplicate `(image_version, image_sha256, device)`, a record for another
image version, another image SHA or another SIF than the recorded target, and
`load_capability_evidence` raises on a corrupt store instead of returning an
empty set. `caps_limit_snapshot` reads only the five configured cap fields, so a
caller may pass a full `LimitSnapshot.to_dict()` without tripping the
double-external refusal of `build_scheduler_snapshot`.

**Controller ordering.** `poll_run` merges observations with an
observation-only decision (`actions=()`) and therefore never creates a `planned`
submission; the recommended actions are returned for the caller to approve.
`submit_approved_action` always builds an `intent="execute"` DAG -- even for a dry
run, so synthetic evidence refuses before the connection is touched -- and
submits only the action `plan_submissions` recommended **verbatim**; a mutated
partition, pool, GRES or attempt is refused with `action_not_ready` and zero
`sbatch`. A poll that raises writes nothing locally. Cleanup and submission are
serialised by a local `cleanup.lock` plus a `cleaning` flag in `run_meta.json`:
`submit_approved_action` refuses while a cleanup is in progress.

### Stage 2b-i review fixes

**Remote SLURM log directories are created before `sbatch`.** SLURM opens the
`--output` and `--error` files *before* it runs the batch script, so a missing
directory fails the job only after `sbatch` has already accepted it -- and an
accepted job that cannot start is exactly the state the two-phase protocol
cannot classify. `fastsurfer_hpc_adapter.submit_action` therefore creates
`task.log_dir` (the parent directory of the rendered `--output` / `--error`
paths) with `mkdir -p` inside its existing **pre-sbatch** block: after the
`planned` record is persisted and the staged script's remote SHA-256 is
verified, and before `sbatch`. A failure there voids the planned record and
releases the remote lock exactly like a staging failure, so the operator may
retry with a **new attempt id**. `fastsurfer_t1_runner.submit_t1_prep` does the
same for `<plan.prep_root>/logs`. `dry_run=True` returns before any of this and
creates nothing.

**Idempotent identical approvals.** When `approve_geometry_input`,
`approve_identity_input`, `approve_pilot_include` or
`approve_single_run_exception` is called with a canonical payload **identical**
to the current latest *active* (non-revoked) approval for the same
`(kind, subject, session)`, the ledger returns the existing event and appends
nothing. The fresh actor resolution, the reason check and every payload
validation still run first, so an unauthorised caller or a reason shorter than
ten characters is refused even on a duplicate. The active-payload comparison
and the append happen inside **one** exclusive ledger-lock acquisition, so
concurrent identical calls produce exactly one event. A *different* payload
always appends and therefore supersedes; a revoked approval never counts as
active, so re-approving after a revocation appends a fresh event. Because
`current_approval` returns the latest **non-revoked** event, revoking a
superseding approval naturally restores the earlier still-active approval --
and with it the currency of a T1 input that was prepared under that earlier
approval id.

**Cleanup preview / execute parity.** `preview_cleanup` now enforces every
local pre-condition of `execute_cleanup` with the same code: a fresh
administrator account, a non-empty `approval_id`, a reason of at least ten
characters, the exact typed token `CLEANUP <cleanup_id>`, an absent local
cleanup marker, and -- through `cleanup_staging(dry_run=True)` -- the token,
marker, session-idle and state-binding gates. A preview still takes **no**
connection (it calls `cleanup_staging(None, request)`) and writes nothing. Only
the remote-only checks (`realpath`, the remote lock probe, the removal itself)
and the `cleaning` serialisation flag are exclusive to the execution path. Every
cleanup needs a **fresh** `cleanup_id`: a local marker file is never
overwritten.

**Stuck `cleaning` flag.** If a controller dies between setting the flag and
clearing it, the run can no longer submit or clean up.
`clear_stuck_cleaning_flag(project, spec_hash, *, reason, approval_id, auth,
username)` is administrator-only, takes the same local `cleanup.lock` (so it
serialises with a live cleanup and then observes an already-cleared flag as an
idempotent no-op with no audit event), and otherwise CAS-clears the flag and
appends a `clear_cleaning_flag` event to `actions.jsonl`.

**Upload preflight cap.** `upload_t1_sources` takes `max_file_bytes`
(default 512 MiB) and runs *every* local check -- containment under the local
BIDS root, existence, a non-empty size, the cap and a fresh SHA-256 equal to the
approved hash -- for *every* item **before** the connection is touched, so a
too-large or tampered file in the last item cannot leave a partially uploaded
batch behind. An oversized file is refused with `t1_source_too_large` and zero
connection calls.

**`bids_excluded` T1 rules.** Besides the directory rules, an
`exclusion_manifest.json` entry naming an `anat` `*_T1w.nii` / `*_T1w.nii.gz`
file that is no longer in the BIDS tree while the session directory still is now
emits a `sub-X/ses-Y` session exclusion, so a session whose T1w run was moved
out is refused as `cohort_subject_excluded` instead of being included and
failing later with `t1_runs_absent`. A fieldmap or functional exclusion never
excludes a T1 session, and a single-file manifest entry never emits a
whole-subject exclusion. `bids_excluded_session_labels(project, config)` maps
each excluded label to `bids_excluded_subject_dir`,
`bids_excluded_session_dir` or `bids_excluded_t1_manifest`, so the UI can show
*Excluded* where `CohortEntry` only carries `cohort_session_absent`. A manifest
that cannot be parsed fails closed with `cohort_exclusion_manifest_invalid`.
Excluding the session when even one of several T1w runs was moved out is
deliberate: averaging only the remaining runs would silently drop the excluded
run and could reclassify a two-run session as single-run. Proceeding requires an
explicit pilot include plus a single-run exception if one run remains.
