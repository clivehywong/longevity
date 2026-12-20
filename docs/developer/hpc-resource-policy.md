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

### There is no FastSurfer workflow and no orchestrator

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
