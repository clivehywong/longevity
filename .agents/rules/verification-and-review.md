---
trigger: model_decision
description: "Verification, testing, code review, and dirty-tree safety standards for NeuConn and Longevity scripts/tests. Apply when reviewing changes, writing tests, validating builds, or running pytest."
---

# Verification, Review, and Safety Standards

## Verification Technique (All Review Depths)

- Execute artifacts (shell scripts, embedded Python, JSON manifests) with stub binaries instead of relying on string-only assertions.
- Prefer real local tools (`rsync`, `bash`, parsers) for offline-capable contracts.
- Acceptance paths must consume real persisted state from real producer transitions, not synthesized terminal fixtures.
- Check producer→consumer contracts across modules (shared path prefixes, manifests, state records, locks).
- Probe fail-open guards on empty/`None`/empty-list inputs, missing spec/state binding, non-zero query exits, stale attempts, and missing lock owners.

## Shared-Worktree Concurrency Guard

- Only one validator executes full `pytest` suites on a shared worktree (pass `-p no:cacheprovider`).
- Reviewers perform read-only analysis and small isolated probes in scratch directories; never run full test suites concurrently.
- Do not edit files in a worktree while a validator is executing tests on it.

## Anti-Self-Approval

- Tests, CI artifacts, and deterministic checks are authoritative.
- A model review or audit is supporting evidence only — never proof of correctness or substitute for passing checks.

## Dirty-Tree Safety

- Never run `git reset`, `git clean`, wholesale staging (`git add -A` / `git add .`), or delete/overwrite unrelated dirty or untracked files.
- Inspect `git status` and target diffs before editing.

## Privacy Hygiene

- Never introduce real study subject identifiers (ranges `001..082` or `101..113` with the `sub-` prefix), real user home paths, email addresses, credentials, or hardcoded ports `8500`/`8501` in tests, docs, or fixtures.
- Verify new or edited test/doc/harness files with `python3 script/privacy_scan.py --gate --paths <paths>`.
