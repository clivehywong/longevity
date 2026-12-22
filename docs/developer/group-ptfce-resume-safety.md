# pTFCE resume safety — targeted refusal for the pre-fix `fwe_p2z` band

**Status:** targeted remediation of the Stage 4 residual. **No real study data,
no real subject identifier, no HPC job, no real analysis, no app restart, no
commit and no push were involved.**

| Artifact | Path |
|---|---|
| Resume-safety gate | `neuconn_app/utils/group_ptfce_adapter.py` (`resume_target_refusal`, `is_complete`, `_recorded_resume_target`) |
| Tests | `tests/test_group_ptfce_resume_safety.py` **(new)** |
| Historical Stage 4 document | `docs/developer/group-custom-voxel-stage4.md` — **deliberately not edited** |
| Historical Stage 4 evidence | `docs/developer/group-custom-voxel-stage4-evidence.json` — **deliberately not edited** |

---

## 1. The residual that was closed

`docs/developer/group-custom-voxel-stage4.md` §3 records the residual
consequence of *not* bumping `PTFCE_ADAPTER_VERSION` for the corrected
`fwe_p2z` no-solution guard:

> a pTFCE directory written by the old guard for a target in
> `(0.4060058497098381, 0.5]` still carries `group-ptfce-adapter/2` and can
> therefore still be resumed by `is_complete` when the input / model / cohort
> hashes match.

The old guard compared the FWER target against `0.5`. Every target in
`(exp(-2) * 3, 0.5]` was therefore accepted and silently solved to a threshold
collapsed onto the `Z = 2` search floor — a permissive threshold that is not a
solution at all. Such a directory is a **pre-fix** `group-ptfce-adapter/2`
record and, before this change, passed `is_complete` whenever the input, model
and cohort hashes matched.

**This document supersedes that residual paragraph.** The Stage 4 document and
its evidence file were left byte-identical on purpose; nothing in the historical
record was rewritten.

---

## 2. What was implemented

`PTFCE_ADAPTER_VERSION` is still `group-ptfce-adapter/2`. **No global version
invalidation was used.** Instead `is_complete` now refuses — **read-only**,
before anything is created, removed or rewritten — exactly one class of record:

> a `group-ptfce-adapter/2` record that every existing gate would resume, and
> whose **recorded** FWER target lies in the demonstrated unsafe band
> `(FWE_P2Z_MAX_TARGET, PRE_FIX_UNSAFE_TARGET_MAX]` = `(exp(-2) * 3, 0.5]`.

Semantics of the band, exactly as documented in Stage 4 §3:

* **strict** lower bound — a target exactly at `exp(-2) * 3` is solvable and is
  **not** in the band;
* **closed** upper bound — `0.5` itself was accepted by the old guard and **is**
  in the band;
* a target above `0.5` is **outside** the band: the old guard already refused
  it, so no pre-fix directory can carry one, and such a record is not refused
  here.

The recorded target is recomputed from the recorded `alpha` and `resel_count`
as `alpha / (resel_count * 0.11694)` — the *same* float64 operations in the
*same* order as `fwe_p2z` — so the band comparison is an exact float64
comparison and **no tolerance band is applied**.

### Why this cannot misclassify a current-version run

A run produced by the current code can never record a target in the band:
`fwe_p2z` refuses it before any output is written. The default alpha path is
additionally protected by the resel floor — at `MIN_RESEL_COUNT = 1.2` and
`alpha = 0.05` the target is already below the boundary — so exposure requires
a non-default alpha or a direct adapter call.

### Fail closed on an undecidable record

The **primary** fields are `metadata["alpha"]` and `metadata["resel_count"]`.
The target is treated as **undecidable** (and the resume is refused) when:

* `metadata["alpha"]` is missing, null, a string, a bool, non-finite, an
  integer too large for a float64 (which would otherwise make `float()` raise
  `OverflowError` — it is caught and turned into a bounded
  `PTFCEAdapterError` instead of leaking), or outside `(0, 1)`;
* `metadata["resel_count"]` is missing, null, a string, non-finite, an integer
  too large for a float64, or non-positive.

The **optional witnesses** are cross-checked **only when they are present**:

| witness | cross-checked against |
|---|---|
| `metadata["config"]["alpha"]` | `metadata["alpha"]` |
| `status["resel_count"]` | `metadata["resel_count"]` |
| `metadata["smoothest"]["VOLUME"] / ["RESELS"]` | `metadata["resel_count"]` |

An **absent** witness is tolerated and never makes a record undecidable, as
long as the primary `alpha` / `resel_count` fields are themselves consistent. A
**present** witness that contradicts a primary field *does* make the record
undecidable (fail closed) rather than silently preferring one payload. A
recorded smoothest pair that is present but not finite positive numbers is also
undecidable. **No writer behaviour changes**: this is a pure read, and every
record this adapter writes carries all three witnesses consistently, so a valid
record is never caught by the fail-closed branch.

Refusal messages embed only a bounded `repr` of a recorded value, so a
401-digit recorded number cannot blow up the message.

### What is *not* refused

* every record whose target is at or below the boundary, or above `0.5`;
* every record that is not a `group-ptfce-adapter/2` / pinned-version /
  `status == "ok"` record — those keep their previous `False` result;
* a directory that is incomplete, unparsable, **non-object** or hash-mismatched
  — those keep their previous `False` result and follow the pre-existing re-run
  path, where the corrected `fwe_p2z` guard applies to the recomputed run.

A **non-object JSON payload** in `status.json` or `metadata.json` (a list, a
bare string, a number or `null`) is treated exactly like unparsable JSON: the
directory is not a record, `is_complete` returns `False`, `resume_target_refusal`
returns `None` and the directory takes the ordinary re-run path **without
raising**. Only a refused *unsafe resume* raises, and that refusal stays
read-only.

The refusal is scoped to **resume**. `force=True` skips the resume check and
recomputes — but the recomputed run is itself refused by the corrected
`fwe_p2z` guard unless the FWER level or the mask changes, so forcing a re-run
does **not** by itself turn an unsolvable target into a valid threshold.

### Read-only guarantee

`is_complete` raises `PTFCEAdapterError` before `run_ptfce_one_sided` creates
the output directory, removes this adapter's own artifacts or writes any file.
Nothing is deleted and no metadata is rewritten. The reason **leads with the
only remedy that makes the target solvable** — use a smaller FWER level or a
larger mask so the target is at or below `exp(-2) * 3` — and then states that
`force=True` skips the resume check and recomputes but is itself refused by the
corrected `fwe_p2z` guard unless the FWER level or the mask changes.

### New public surface

| name | meaning |
|---|---|
| `PRE_FIX_UNSAFE_TARGET_MAX` | `0.5` — closed upper bound of the band |
| `resume_target_refusal(out_dir) -> str \| None` | read-only probe: why resuming is refused, or `None` |

`is_complete` keeps its signature and its `bool` contract; it now additionally
raises for the refused class.

---

## 3. Evidence

* All 1256 real historical Stage 4 `group-ptfce-adapter/2` pTFCE records under
  `/tmp/opencode/stage4` record `alpha = 0.05` and a **maximum** recorded target
  of `0.010981006318334015`, i.e. far below the boundary: **none** is refused by
  this gate, and none trips the fail-closed branch.
* The historical Stage 4 maps, evidence JSON and R script were hashed before
  and after this change and are **SHA-identical**.
* Focused tests: `tests/test_group_ptfce_resume_safety.py` (new) plus the
  Stage 4 focused suite — all green.
* Gates: `script/scan_user_facing_strings.py --gate`,
  `script/ui_help_registry.py --check`,
  `script/generate_ui_page_inventory.py --check` — all OK.

---

## 4. Residual risks

* A record whose safety fields are undecidable is refused even if it is in fact
  fine. No shipped writer produces such a record; `force=True` is the escape
  hatch — but note that forcing a re-run only helps when the FWER level or the
  mask also changes, otherwise the corrected `fwe_p2z` guard refuses the
  recomputed run too.
* A hash-mismatched or incomplete unsafe record is **not** refused (it is not a
  resume) and follows the pre-existing re-run path, which removes this
  adapter's own artifacts before the corrected `fwe_p2z` guard refuses the
  recomputed target. This is the pre-existing `force` / re-run semantics, not a
  resume.
* `docs/developer/group-custom-voxel-stage4.md` §3 still describes the residual
  in the present tense. It was left untouched deliberately; adding a forward
  pointer to this document requires reviewer authorisation.

---

## 5. Regenerating the synthetic `fwe_p2z` / `fwe_z2p` R cross-check evidence

A permanent, **synthetic** cross-check of the corrected `fwe_p2z` / `fwe_z2p`
helpers against the pinned `pTFCE` package lives outside this document's scope
but is the evidence behind the boundary discussed above:

| artifact | path |
|---|---|
| driver | `script/ptfce_fwe_crosscheck.py` |
| R side | `script/ptfce_fwe_crosscheck.R` |
| focused tests | `tests/test_group_ptfce_fwe_crosscheck.py` |

It compares scalar cases only — no map, no mask, no subject data, no
inference, no `smoothest`, no `randomise` — and it makes **no global Python/R
parity claim**.

### Regenerating the evidence

```bash
# full run (starts the configured Rscript; writes cases / raw R numbers /
# provenance / deparsed function bodies / report into --out-dir)
python script/ptfce_fwe_crosscheck.py --out-dir <evidence-dir>

# Python side only (no R process is started)
python script/ptfce_fwe_crosscheck.py --out-dir <evidence-dir> --python-only
```

Tool paths are read from the project configuration
(`external_tools.ptfce_rscript` / `ptfce_r_library` / `ptfce_smoothest`);
nothing is defaulted and no path is hardcoded. The configured
`ptfce_smoothest` is recorded but never executed, because no map is involved.

### Opting in to the live R test

The R-executing test is **opt-in** and is **not** part of CI:

```bash
NEUCONN_PTFCE_R_CROSSCHECK=1 python -m pytest tests/test_group_ptfce_fwe_crosscheck.py -q
```

Without that variable the live test skips; every other test in the file runs
without R. The recorded-evidence test additionally needs the report written by
the run above (override its location with
`NEUCONN_PTFCE_R_CROSSCHECK_REPORT=<path>`), and skips when it is absent.
`.github/workflows/playwright.yml` was deliberately **not** changed, so CI
never starts an R process for this lane.

### Library-pin reproducibility

Before R starts, the driver **removes the inherited `R_LIBS` and `R_LIBS_SITE`**
and keeps only `R_LIBS_USER` set to the configured durable library. Both
variables are prepended to `.libPaths()` and could shadow the pin, so clearing
them is what makes the recorded numbers reproducible against the pinned
installation. The evidence has two halves:

* the driver records the library variables it actually handed to the child
  process (`R_LIBS` / `R_LIBS_SITE` must read `<absent>`, `R_LIBS_USER` must be
  the configured library) — this is what proves nothing was inherited;
* the R script records `find.package("pTFCE")`, the loaded namespace path, the
  actual `.libPaths()` and **its own** startup view of `R_LIBS` / `R_LIBS_SITE`
  / `R_LIBS_USER`. R repopulates `R_LIBS_SITE` from its Renviron defaults, so
  that view is provenance only and is deliberately not gated.

The driver gates on the child-environment record and on the resolved package
paths (pTFCE and its namespace must live under the configured durable library).

### Reading the recorded disagreement

The disagreements are deliberate and are only interpreted when the recorded
preconditions hold: the deparsed pinned `fwe.p2z` body contains
`if (p > 0.5)` and `while (u - l > 0.001)`, and R's own target is
bit-identical to Python's for every `p2z` case. Outside the solvable domain
(`target > exp(-2) * 3`) R answers — collapsing onto its `Z = 2` search floor
for a target in `(exp(-2) * 3, 0.5]`, or returning the threshold `0` above
`0.5` — while `fwe_p2z` refuses. Root comparisons use a `1e-3` tolerance
(the pinned bisection stops once its bracket is `0.001` wide, so its returned
`Z` is only guaranteed to lie within that final `<= 0.001`-wide bracket), never
`1e-6`.
