# Identity review architecture

## Scope

The current implementation is the P0/P1 case-review workflow. It does not perform
calibrated same-patient classification and does not quarantine committed data.

## Components

- `utils/identity_cases.py` derives one case per job from identity issues in the
  ingest summary, applies pending set-aside decisions, and enforces the commit
  gate.
- `utils/identity_timeline.py` parses DICOM acquisition times, computes per-series
  start/end and gaps, and resolves staged → archived → inbox sources.
- `utils/identity_ledger.py` implements the locked, append-only, hash-chained
  `identity_review.jsonl` decision ledger.
- `pages_ingest/06_verify_identity.py` provides the guided queue/case view and the
  advanced A/B comparator.

## Evidence binding

A case fingerprint covers the current series mapping actions/targets and identity
hashes, `data_checks.json`, `t1_identity.json`, `identity_comparison.json`, and
reference-session identity history. It is deliberately issue-independent so a
legitimately resolved issue can disappear without creating a false stale case.
Decisions are valid only for the same fingerprint. A stale Review & Commit payload
that re-includes an excluded series therefore re-opens/blocks the case instead of
bypassing it. Decision writes also revalidate the current case and match candidates
by SeriesInstanceUID; zero-match or stale exclusions are rejected without a ledger
entry.

Set-aside fingerprints are computed **after** the mapping exclusion and refreshed
DICOM checks. This is required for the RA flow to finish without an admin override.

## Gate

`commit_job()` calls `assert_identity_gate()` before staging any BIDS writes.
Single-job checks in Review & Commit scope `build_ingest_summary()` to the
target subject with `identity_only=True`. Open/escalated active cases and stale
evidence on active cases block commit; for vanished ledger-only cases,
`required_identity_cases()` limits stale-ledger blockers to `set_aside`
decisions whose evidence changed, so vanished `escalate` or `confirmed_same`
entries do not create invisible permanent commit blockers. Escalation is not a
resolution. Strong-conflict confirmation requires an administrator **or** a
valid, enabled `ra`/`analyst` account explicitly granted the `identity_confirm`
capability; the role alone is never sufficient, and the grant is re-checked
against the current account record. Admin overrides use a dedicated
identity-case reason (never a T1/data override reason) and are written to the
ledger **only after the BIDS commit succeeds**; failed attempts do not unlock
the job. Case IDs are recorded in the commit manifest.

Updating a stored identity key in Review & Commit rewrites `t1_identity.json`
(which is fingerprinted by `_job_evidence_sha()`) and clears the stored-key
mismatch code and cached summaries while preserving
`identity_duplicate_session` (`DEFAULT_DUPLICATE_THRESHOLD = 1.98`), so the RA
flow updates the stored key before deciding open cases in Verify Identity.
Non-admin accounts (even with `identity_confirm`) cannot update the stored
identity key when T1 detects a duplicate session, when T1 NMI fails or is
unavailable, or when DICOM `data_checks` failed; `_render_identity()` only
renders the key-update expander for `status in ("warn", "fail")`, so when T1 is
`unavailable` the key-update panel is not shown for anyone and administrators
use the commit-area T1-unavailable override instead. Overriding a failed or unavailable T1 check,
overriding a failed DICOM data check, and committing despite unresolved identity
cases remain administrator-only.

## Pending versus committed

Pending set-aside changes only `mapping.action` and the review reason, then
recomputes DICOM checks from staged headers. Committed sessions expose no
set-aside action. A future committed-data implementation must add proposal,
approval, backup/quarantine, derivative invalidation, and undo; it is intentionally
not hidden inside this workflow.

## Validation

```bash
python -m pytest tests/ingest -q -m "not slow"
python -m pytest \
  tests/e2e/test_ingest_e2e.py::test_identity_case_end_to_end -q
```

The E2E fixture uses synthetic DICOMs and covers initial blocked commit, case
queue, 32-second timeline, per-series set-aside, refreshed checks, and final RA
commit with the foreign DWI absent. Unit tests also cover stale re-inclusion,
admin override auditing, escalation, strong-conflict permissions, and torn ledger
reads.

## Deferred

- Modality-specific threshold calibration and false-accept/false-reject reporting
- Detached background registration for very slow comparisons
- Committed-data quarantine and derivative invalidation
- Known-alias workflows (must be revocable and never silently accepted)
