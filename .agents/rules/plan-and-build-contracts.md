---
trigger: model_decision
description: "Build contracts, lane selection (patch/feature/deep), escalation gates, and plan storage discipline. Apply when planning or implementing multi-file changes."
---

# Plan and Build Contracts

## Build Contract (Before Multi-File Edits)

State a compact build contract before making edits:
- objective
- likely files to change
- files NOT to touch unless approved
- expected checks
- acceptance criteria
- escalation triggers
- expected risk level

If an approved plan exists, derive the contract from it. All edits must trace back to the contract.

## Lanes

- **patch** — small, local fix, low architectural risk. Smallest correct diff; no opportunistic refactor, renames, or reformatting. Stop and escalate to `feature`/`deep` if scope expands.
- **feature** — clear feature work, known architecture, medium scope. New files and tests allowed. Validate, and review when multi-file, medium risk, or tests fail once.
- **deep** — high-risk, core architecture, data-sensitive, large refactor, or unclear interfaces. Stage the work; validate and review each stage; run `deep-auditor` when costly to get wrong or reviewers disagree. Ask the user before any large architectural deviation.

## Escalation Gates

- Escalate when tests fail repeatedly, hidden dependencies appear, refactors cross module boundaries, or security/privacy/data-integrity/reproducibility is impacted.
- Ask the user before irreversible architectural changes or costly deep-audit overrides.
- Never silently skip a requested deep audit — if blocked or unavailable, stop and ask the user.

## Plan Storage Discipline

- Never create or write to a root-level `plan/` directory (violates `AGENTS.md §1`).
- Keep plans inline, in Antigravity artifacts, or under an explicitly approved `docs/` location.
