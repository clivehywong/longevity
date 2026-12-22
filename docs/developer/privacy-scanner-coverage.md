# Privacy scanner coverage

Developer reference for `script/privacy_scan.py` — the reusable privacy /
hygiene scanner used by the A2 source gate, the A3 user-facing-string gate and
the artifact gate.

This document describes **what the scanner detects**, **how the two narrow
exemption mechanisms work**, and **what evidence was collected**. It makes no
claim about ethics approval, data-transfer permission, or publishability.

---

## 1. Known real study subject ranges

The scanner's `real_subject_id` rule is driven by a **range table**, not by a
hand-maintained alternation of every three-digit label.

```python
REAL_SUBJECT_RANGES: tuple[tuple[int, int], ...] = (
    (1, 82),
    (101, 113),
)
```

| Cohort | Audited range | Source |
|---|---|---|
| Loneliness | subject numbers `001`–`040` | documented study range |
| Longevity | subject numbers `033`–`082` | documented study range |
| Longevity (extension) | subject numbers `101`–`113` | documented study range |

The **union** is `1..82` plus `101..113`.

Numbers **outside** every audited range are synthetic and are never flagged:

| Value | Reason |
|---|---|
| `000` | never a subject number |
| `083`–`100` | gap between the two audited ranges |
| `114`+ | past the longevity extension |
| `901`+ | established synthetic 9xx fixture range |

### Variable width and zero padding

The rule matches a candidate `sub-<digits>` label and then compares the
**numeric** value, so the padding width does not matter. Subject number 1 is
flagged whether it is written with one, two, three, four or ten digits of
zero padding, and subject number 101 likewise. A longer digit run is matched
**in full** — a label whose digits are `00123` is the candidate subject
number 123, which is outside every audited range, so it is not reported as a
real subject.

### Boundary policy

The trailing and leading boundaries are deliberate, and both differ from a
plain `\b`.

**Trailing — digit-only (`(?![0-9])`).** `_` is a *word* character, so a
plain `\b` would leave no boundary between a subject label and a BIDS entity
suffix, and a label such as subject 33 followed by `_ses-01` would be missed.
The digit-only boundary matches those forms. A longer digit run is still
matched in full, so the range table sees the complete number.

**Leading — not a plain `\b`.** A plain `\b` also refuses a label that
follows a *known Python string escape* in raw source text, because the
escape's last character is a letter. Two branches are therefore allowed:

| Preceding source text | Result | Why |
|---|---|---|
| not an identifier character | matched | the label stands alone |
| a known Python string escape (`\n`, `\t`, `\r`, or a three-digit octal escape) | matched | the label follows an escape inside a string literal |
| an identifier character (letter, digit, `_`) | **not** matched | the label is glued to an identifier, not a subject label |

Every branch of the leading alternation is a fixed-width look-behind, as
Python requires.

### API compatibility

`RULES["real_subject_id"]` was previously a `re.Pattern`. It is now a small
shim object (`_RealSubjectIdPattern`) that provides `search()`,
`finditer()`, `findall()` and `sub()` with the same call signature and the same
`match.group(0)` semantics, so existing consumers — notably
`script/scan_user_facing_strings.py`, which calls `pattern.search(text)` and
reads `match.group(0)` — continue to work unchanged.

The shim deliberately does **not** implement the whole `re.Pattern` API: the
`count`, `fullmatch`, `split`, `pattern` and flag attributes are not
supported, and `sub()` accepts only a plain replacement string (backreferences
are not expanded).

`is_real_subject_number(number)` is the single source of truth for the rule and
is unit-tested directly.

---

## 2. Narrow synthetic-literal exemption (CONTEXT_RULES only)

The two `CONTEXT_RULES` — `patient_name_literal` and `birth_date_literal` —
match on **shape**, so unmistakably synthetic fixture values trip them. A
general allowlist would weaken the detector, so the exemption is deliberately
narrow on every axis.

### 2.1 Scope

| Property | Value |
|---|---|
| Rules covered | `patient_name_literal`, `birth_date_literal` **only** |
| Rules **never** covered | `real_subject_id`, `patient_identifier`, `absolute_user_path`, `email_address`, `labelled_phone`, `real_credentials_path`, `real_data_reference`, `hardcoded_port`, `unverified_binary_or_data` |
| Matching | **exact** literal equality — no prefix, suffix, substring or case folding |
| Path condition | the scanned path must contain a `tests` **directory** component |

`is_test_path()` requires `tests` to be a whole path part, so `tests.py`,
`latest/case.py` and `mytests/case.py` do not qualify.

**Any whole `tests` directory component counts, wherever it sits in the
path.** That deliberately includes the application's own test tree
(`neuconn_app/tests/`) as well as the top-level `tests/`: a directory named
`tests` is test scope wherever it appears. Because the check is on the
*path*, an absolute worktree path such as
`/srv/checkout/tests/ingest/case.py` is recognised too — the exemption does
not depend on the scan being rooted at the repository.

### 2.2 The allowlist

Exact synthetic patient-name literals (13):

```
ARCHIVED PATIENT
FOREIGN PERSON
NEW PERSON
OLD PERSON
OLD REUPLOAD
REFERENCE NAME
RECOVERED PATIENT
SYNTHPATIENT ALPHA
SYNTHPATIENT BETA
SYNTHPATIENT DELTA
SYNTHPATIENT GAMMA
TEST PATIENT
TEST PERSON
```

Exact synthetic birth-date literals (1):

```
19500101
```

The allowlist is asserted as an **exact closed set** in
`tests/test_privacy_scan.py`, so adding, removing or renaming a literal
fails that test and therefore has to come back for review.

**Rationale.** Every value above is a literal that exists in this repository's
own test tree today, is unmistakably a placeholder (it contains `SYNTH`,
`TEST`, `PATIENT`, `PERSON`, `REFERENCE`, `RECOVERED`, `FOREIGN`, `NEW`,
`OLD`, `ARCHIVED` or is the canonical mid-century test birth date), and is not
a plausible real patient name or real birth date. Nothing else is exempted.

### 2.3 Why this is not a legacy-violation suppression mechanism

The scanner's core design rule is unchanged: **pre-existing legacy violations
are not broadly allowed**. The scanner still reports every finding it sees, and
`--gate` still fails on any finding.

The exemption is different in kind:

* it is a **closed list of exact literals**, not a pattern, prefix or range;
* it applies **only inside test directories**, so production sources and
  documentation are never exempted;
* it applies **only to the two context rules**, so a real subject id, a
  patient identifier, a real absolute path, an e-mail address, a credential
  path, a real-data reference, a hardcoded port or an unverified binary is
  still flagged inside a test path;
* it does **not** cover a birth date in general — only the single literal
  `19500101` is exempted, and only in a test path.

Any new synthetic fixture value must be added to the list explicitly, which
means every addition is a reviewable, auditable decision.

### 2.4 Near-miss behaviour

Exact-match means near misses are still detected:

| Value in a `tests/` path | Detected? |
|---|---|
| `RECOVERED PATIENT` | no (allowlisted) |
| `RECOVERED PATIENT ONE` | **yes** |
| `OLD RECOVERED PATIENT` | **yes** |
| `RECOVERED PATIENTS` | **yes** |
| `MARIA GARCIA` | **yes** |
| `19500101` | no (allowlisted) |
| `19500102` | **yes** |

---

## 3. Source privacy gate coverage

The CI source gate (`.github/workflows/playwright.yml`, step *Source privacy
gate*) scans the active E2E lane, the A1 probe sources, the shared helpers and
the reviewed documentation.

### 3.1 `tests/ingest` is now gated

`tests/ingest` was previously **excluded** from the source gate because its 28
`patient_name_literal` / `birth_date_literal` findings are synthetic and the
scanner could not prove that. With the narrow exemption in place, the path is
added to the gate and scans clean.

`tests/ingest` is **not** added to the A3 static lane again — A4 already runs
`python -m pytest tests/ingest -q` as a separate step.

### 3.2 Current gate result

```
scanned 309 file(s); 0 finding(s)
```

The breakdown is **258 files from the explicit gate path list plus 51 files
from `tests/ingest`**, with **no overlap** (verified by resolving the path list
and partitioning it):

| Partition | Files |
|---|---|
| explicit gate path list | 258 |
| `tests/ingest` | 51 |
| **total** | **309** |

The path list carries **133 entries**; several entries name a directory and
several individual files are reached twice, so the resolved file count is
larger than the entry count.

### 3.3 Synthetic fixture migrations

Widening the real-subject detection surfaced synthetic IDs that had been
*inside* the audited range and were therefore previously invisible to the
scanner. Each was replaced with a unique 9xx ID, preserving the original
ordering and semantics. (Subject labels are written here as
`sub-<number>` so that this document does not itself introduce
`real_subject_id` findings.)

| File | Was | Now | Note |
|---|---|---|---|
| `tests/e2e/test_ingest_e2e.py` | subject number 1 | subject number 900 | primary fixture subject |
| `tests/e2e/test_ingest_e2e.py` | subject number 2 | subject number 906 | second fixture subject |
| `tests/e2e/test_ingest_e2e.py` | subject number 101 | subject number 907 | third fixture subject |
| `tests/e2e/test_ingest_e2e.py` | subject numbers 1–6 | subject numbers 900 and 914–918 | small-upload panel fixture |
| `tests/e2e/test_ingest_e2e.py` | DICOM `PatientID` `SYNTH001` / `SYNTH002` | `SYNTH900` / `SYNTH902` | the local series' `PatientID` digits must match the target subject number for the identity case to anchor |
| `tests/e2e/test_ingest_e2e.py` | bare `001` / `002` in pasted & CSV tables | `900` / `906` | the app normalises a bare id to a `sub-` label |
| `tests/e2e/test_identity_attempts.py` | subject number 1 | subject number 900 | |
| `tests/e2e/test_b4_ingest_help.py` | subject number 1 | subject number 908 | registered-participant placeholder |
| `tests/e2e/test_retired_native_routes.py` | subject number 1 | subject number 909 | registered-participant placeholder |
| `neuconn_app/pages_ingest/01_upload.py` | subject numbers 101 and 102 | subject numbers 961 and 962 | batch-upload example string |
| `neuconn_app/pages_ingest/02_review_commit.py` | subject number 13 | subject number 913 | migration placeholder |
| `neuconn_app/pages_ingest/02_review_commit.py` | subject number 33 in a BIDS filename placeholder | subject number 913 | target-filename placeholder (`<label>_ses-01_run-01_T1w`) |
| `script/generate_ui_page_inventory.py` | subject number 1 | subject number 961 | comment example |

Subject number 900 was chosen for the primary fixture subject because it must
sort **before** the already-synthetic subject number 902 that shares a review
queue with it in `test_recover_committed_bids_history`; the original subject
number 1 had the same relative ordering against subject number 902.

No application behaviour changed: only synthetic fixture labels and three
user-facing example strings moved to 9xx.

### 3.4 Migrations required by the PR-10 merge

The remediation candidate (`07ef251`) was authored against the **previous**
narrow subject rule, so merging it onto the widened scanner re-exposed labels
that had been invisible. Each was migrated to the 9xx synthetic range with no
behavioural change:

| File | Was | Now | Note |
|---|---|---|---|
| `docs/user/workflows/dicom-ingest.md` | subject number 101 in the BIDS filename examples | subject number 961 | illustrative target filenames |
| `docs/user/workflows/dicom-ingest.md` | subject numbers 12 and 13 in the `migrate_subject.py` CLI example | subject numbers 912 and 913 | illustrative `--from-sub` / `--to-sub` |
| `neuconn_app/static/ingest_guide.xml` | (generated) | (regenerated) | rebuilt from the document above |
| `neuconn_app/uploader_server.py` | subject number 2 in the batch-preflight message and its two comments | subject number 962 | user-facing example string; the manifest quotes this message |
| `docs/user/workflows/assets/dicom-ingest/capture-manifest.json` | subject number 2 in the quoted `UPL-009` symptom | subject number 962 | kept identical to the app message it quotes |
| `tests/test_group_custom_hpc.py`, `tests/test_group_custom_voxel_cli.py`, `tests/test_group_model_spec.py`, `tests/test_group_voxel_builder_ui.py`, `tests/test_group_voxel_pipeline.py`, `tests/test_group_voxel_run.py` | `f"sub-9{n:02d}"` | `f"sub-{900 + n:03d}"` | the raw source literal `sub-9` is subject number 9 at padding width 1; the generated labels are byte-identical |

`script/migrate_subject.py` still carries subject numbers 12 and 13 in its own
docstring and `--from-sub` / `--to-sub` help text. That file is **not** in the
source gate path list, so it is reported here rather than changed.

---

## 4. Evidence

All checks below were run in the implementation worktree on Python 3.13.9 with
the pinned CI dependency versions.

### 4.1 Focused scanner tests

```
tests/test_privacy_scan.py .............................................  [100%]
49 passed, 1 warning
```

(The single warning is pre-existing on the base commit: 26 passed, 1 warning.)

### 4.2 A3 static lane (exact CI list)

```
python -m pytest tests/test_ui_help_registries.py tests/test_privacy_scan.py \
  tests/test_scan_user_facing_strings.py tests/test_ui_page_inventory.py \
  tests/test_a4_static.py tests/test_b1_ingest_help.py \
  tests/test_b1_connectivity_qc_help.py tests/test_b1_fmri_hpc_help.py \
  tests/test_b1_settings_help.py tests/test_b1_connectivity_visualization_help.py \
  tests/test_b1_papaya_help.py tests/test_graph_integration.py \
  tests/test_group_matrix_results.py tests/test_group_matrix_submission.py \
  tests/test_nilearn_visualization_fallback.py -q
```

```
644 passed, 1 skipped
```

Baseline was `621 passed, 1 skipped`; the 23 additional passes are the new
scanner tests.

### 4.3 A4 synthetic ingest lane

```
NEUCONN_TEST_REAL_DATA_ROOT="" python -m pytest tests/ingest -q
```

```
297 passed, 4 skipped
```

Unchanged from baseline. The 4 skips are the opt-in real-data tests.

### 4.4 Gates

| Gate | Result |
|---|---|
| Source privacy gate (133 path entries, 309 files) | `0 finding(s)`, exit 0 |
| A3 user-facing-string gate | `GATE OK: 0 finding(s), 0 exact privacy exception(s)` |
| A3 registry check | `REGISTRY CHECK OK` |
| A1 inventory check | `OK: canonical payload up to date` |
| Fail-closed on a missing explicit path | `SCAN FAILED (fail-closed)`, exit 2 |
| Artifact gate | no result directory present in this checkout, so the step is a no-op (`nothing_to_upload=true`) |

### 4.5 Active E2E lane (exact CI list)

```
python -m pytest tests/e2e tests/ui_inventory \
  --ignore=tests/e2e/test_submit_flow.py \
  --ignore=tests/e2e/test_group_stats.py \
  --ignore=tests/e2e/test_motor_seed_voxel_report.py \
  --ignore=tests/e2e/test_multimodal_report.py -q
```

```
123 passed, 2 skipped
```

Unchanged from baseline. The 2 skips are the named opt-in skips.

Four E2E sources changed (`test_ingest_e2e.py`, `test_identity_attempts.py`,
`test_b4_ingest_help.py`, `test_retired_native_routes.py`), so the affected
files were run on their own first (`12 passed` for the three smaller files,
`31 passed, 2 skipped` for `test_ingest_e2e.py`) before the full lane. All
browser runs were headless at the mandated 1920x1080 viewport; no screenshot
workaround was used. The failure screenshots pytest captured under
`docs/test-results/python-e2e-2026-12-08/images/` are **diagnostic
artifacts only** — they are not gating inputs, and they are not removed by
this change.

### 4.6 Full exported-tree scan

Full-tree scan of the worktree, excluding the gitignored `tmp/` session
artifacts:

| Rule | Base commit | After this change | Delta |
|---|---|---|---|
| `absolute_user_path` | 291 | 291 | 0 |
| `birth_date_literal` | 3 | 0 | −3 |
| `email_address` | 45 | 44 | −1 |
| `patient_identifier` | 0 | 0 | 0 |
| `patient_name_literal` | 28 | 1 | −27 |
| `real_credentials_path` | 2 | 1 | −1 |
| `real_data_reference` | 1 | 0 | −1 |
| `real_subject_id` | 385 | 589 | **+204** |
| `unverified_binary_or_data` | 4 | 4 | 0 |
| **Total** | **759** | **930** | **+171** |

(The same scan including the gitignored `tmp/` artifacts is 958 findings.)

The `−27` in `patient_name_literal`, `−3` in `birth_date_literal`, `−1` in
`email_address`, `−1` in `real_credentials_path` and `−1` in
`real_data_reference` are the `tests/ingest` findings moving under the narrow
test-only exemption, plus the scanner's own test file no longer embedding
complete offending literals.

The `+204` in `real_subject_id` is the widened detection, and it is
**intentional**: the base commit's rule only matched `sub-0NN` for NN in
`33..82`, so it detected neither the loneliness range nor the longevity
`101..113` range, nor any label with a different digit count. The increase
comes from three sources, all of which are **reported rather than
suppressed**:

1. the audited ranges `1..82` and `101..113` instead of `33..82` only;
2. **BIDS filename forms** — a label followed by `_ses-01` /
   `_ses-01_run-01_T1w` was previously invisible because `_` is a word
   character and left no `\b` boundary;
3. **raw escaped-string source** — a label following an escaped newline,
   tab or carriage return inside a Python string literal was previously
   invisible because the escape's last character is a letter.

The last two are boundary corrections, not new ranges: they make the rule see
the labels it was always supposed to see.

---

## 5. Residual findings

The full-tree counts above are **not** zero and are **not** intended to be.
They are pre-existing content outside the source gate, and the scanner's design
rule is to report them rather than suppress them.

Outside the source gate, the following still contain real-range subject
labels and are **not** remediated here — they are outside this change's scope
and several are legacy content on the remote base:

```
tests/README.md
tests/e2e/test_submit_flow.py               (retired lane; out of scope)
tests/test_compute_network_connectivity_xcpd.py
tests/test_compute_seed_connectivity_xcpd.py
tests/test_connectivity_viewer_helpers.py
tests/test_connectivity_workflow.py
tests/test_hpc_submit_wrappers.py
tests/test_integration.py
tests/test_lme_model.py
tests/test_ui_help_registries.py
tests/test_xcpd_outputs.py
```

`neuconn_app/tests/` also contains subject labels inside the audited range
(notably `test_group_stats_design.py`) and is outside the source gate.

### 5.1 Newly detected forms outside the gate

The boundary correction also surfaced labels that were previously invisible
**outside** the source gate. They fall into two groups, and neither is
suppressed:

**BIDS filename forms.** A label followed by a BIDS entity suffix
(`_ses-01`, `_ses-01_run-01_T1w`) was invisible to the old rule because `_`
is a word character and left no `\b` boundary. Examples now reported
include `docs/HPC_WORKFLOW.md`, `docs/NETWORK_CONNECTIVITY_ANALYSIS.md`,
`docs/user/workflows/dicom-ingest.md`,
`neuconn_app/IMAGE_CACHE_README.md`, `neuconn_app/IMPLEMENTATION_SUMMARY.md`,
`neuconn_app/utils/qc_database.py`, `neuconn_app/uploader_server.py`,
`script/HPC_SUBJECT_LEVEL_README.md`, `script/NAMING_FIX_SUMMARY.md`,
`script/QUICKSTART_HPC_SUBJECT_LEVEL.md`, `script/README_ATLASES.md`,
`script/migrate_subject.py`, `script/validate_bids_names.py`, the
`.github/extensions/` skill documents, and the archive delivery notes.

**Raw escaped-string source.** A label following an escaped newline, tab or
carriage return inside a Python string literal was invisible for the same
reason — the escape's last character is a letter. Examples now reported
include `tests/test_connectivity_workflow.py`, `tests/test_integration.py`,
`tests/test_lme_model.py` and `script/cleanup_restx.sh`.

After the correction, `real_subject_id` findings outside the source gate span
**107 files**. This is a larger number than the base commit reported, and
that is the intended outcome: the rule now sees the BIDS and escaped-string
labels it was always supposed to see. It is reported, not allowed — a reviewer
who wants these remediated should do so as a separate, explicit change rather
than by widening an allowlist.

**Known precision/recall limit.** The leading-boundary policy intentionally
rejects labels attached to identifier/tool prefixes, such as `c…sub-<NN>`,
`wc*csub-<NN>` and `retry_sub-<NN>`. A validator probe found 37 such
occurrences in the legacy `script/swap_sub*_to_run02*.m`,
`script/fix_sub*_segmentation.m`, `script/SUB*_FIX_SUCCESS.md` and
`docs/HPC_WORKFLOW.md` content. They are outside the gate and are not included
in the scanner-visible 589-label count above. Thus section 5 is not a claim
that no other subject reference exists; these known false negatives require a
separate explicit review rather than silently broadening the matcher.

### 5.2 Other residual findings

The remaining non-subject findings outside the gate are also unchanged in
kind: absolute user paths and e-mail addresses in `script/`, `docs/` and
`AGENTS.md`/`QUICK_START.md`, one credential-path mention in `QUICK_START.md`,
and one `patient_name_literal` in `neuconn_app/utils/metadata_index.py`
(a SQL schema column type, not a name).

All of these are **reported, not allowed**: a reviewer who wants them
remediated should do so as a separate, explicit change rather than by
widening an allowlist.

---

## 6. Design rules that did not change

* Text files are decoded with `errors="replace"` — never skipped.
* Imaging / DICOM / data files are **never assumed safe**; they are flagged
  for review unless their own headers verify them as synthetic.
* `--gate` fails on **any** finding, including warning severity.
* A missing explicit scan path **fails closed** with exit code 2.
* The scan is deterministic: findings are sorted by `(path, line, rule)`.
* The hardcoded-port rule remains AST-based and Python-only.
* `script/scan_user_facing_strings.py` continues to apply **no allowlist**;
  A3 owns the committed exception registry and ratchet.

---

## 7. What this document does not claim

* No ethics approval, data-transfer permission or publishability is claimed
  or implied.
* No human approval of the allowlist contents is asserted. The values were
  selected by inspecting the repository's own test tree; a reviewer may still
  remove or extend them.
* The residual findings in section 5 are reported, not resolved.
