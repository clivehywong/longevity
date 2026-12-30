# Project Backlog

Migrated from OpenChamber Project Knowledge on **2026-12-30** as the authoritative
version-controlled backlog for Orca / Antigravity sessions.

- **Open items:** 18
- **Completed remediation trail:** 24
- **Safety rule:** Items marked `APPROVAL REQUIRED`, `REAL-EXECUTION/HPC APPROVAL REQUIRED`,
  or `CREDENTIAL-DELETION APPROVAL REQUIRED` each require explicit user authorization before execution.

## 1. Open Backlog Items (18)

### 1. KING-LICENCE — Resolve King 2019 redistribution licensing

APPROVAL/DECISION REQUIRED. Obtain authoritative resolution of upstream CC BY versus 4S/AtlasPack CC BY-ND terms and permitted modification/redistribution.

Acceptance: Approved written decision and matching metadata exist. Until then redistribution_claimed remains false and the 442 pack/derivatives remain local-only.

### 2. QSI-PIN — Establish version-pinned atlas compatibility and anatomy QC

OPEN / BLOCKED after reviewed read-only assessment. Pin blockers: HPC image identity (not inspected), owner decision on declared 1.2.0 versus actual 1.2.1.dev0 config drift, and one approved QSIRecon smoke run. Prepared TSV naming matches neither maintainer guidance nor proven AtlasPack input; add atlas-<id>_dseg.tsv or re-emit a proven layout before smoke. No prior run selected 442/Sym32.

Separate release gates: King licence, sidecar portability, 1.0.0-pack revalidation under 1.0.3, XCP-D execution and human anatomy. Exact-grid T1 underlay is a 0-byte placeholder; no substitution made.

Evidence: /tmp/opencode/longevity-qsi-pin-20261221/tmp/test-results/qsi-pin-20261221/SUMMARY.md and REVISIONS.md. Synthetic helper checks are not XCP-D execution. No HPC, analysis, pack edit or compatibility claim.

### 3. ATLAS-PACKS — Port prepared local atlas sidecars

APPROVAL REQUIRED to modify prepared packs. Apply only the portable sidecar rewrite after licensing and version decisions; sharing/commit requires separate approval.

Acceptance: Relocated prepared packs validate; NIfTI/H5 bytes and 442/32 parcel counts are unchanged; hashes are recomputed; execution_validated remains false until QSI-PILOT.

### 4. QSI-PILOT — Run scoped real QSIRecon/XCP-D pilot

REAL-EXECUTION/HPC APPROVAL REQUIRED. Run only the approved atlas/version/subject scope into new output roots.

Acceptance: Layout, TSV loading, exact node names, resampling and anatomical QC pass; validation names exact version and scope and does not generalize; existing outputs are not overwritten.

### 5. HPC-PILOT — Validate an approved supported HPC route

REAL-HPC APPROVAL REQUIRED for a named FastSurfer or standard connectivity scope; custom voxel remains disabled.

Acceptance: Scheduler placement, version/digest, resources, logs and QC are recorded; changed anatomy uses new fMRIPrep/XCP-D output/work roots; no unapproved route or custom inference runs.

### 6. ACCOUNT-ONBOARD — Complete initial-account onboarding

USER-OPERATIONAL. Securely deliver outstanding initial credentials and verify first sign-in and password change for each account.

Acceptance: Both steps succeed with correct role/project access; no secret appears in chat, logs, tickets or Git; builder does not read .neuconn/auth or operate the live account flow.

### 7. ACCOUNT-RETIRE — Retire verified initial-password files

CREDENTIAL-DELETION APPROVAL REQUIRED separately for each named file after ACCOUNT-ONBOARD.

Acceptance: Only the approved file is removed after successful password change; new-password authentication succeeds; users.yaml, uploader_secret and all other account files remain unchanged.

### 8. RES-UI-TESTS — Triage remaining legacy UI observations

Reproduce the fMRIPrep first-load warning and Browser Back behavior before proposing focused fixes. The three Python/Python3 assertions and coordinate-dtype assertion were fixed in PR #11; the 16 seed-catalog failures were made hermetic in PR #12.

Acceptance: Each remaining UI item is reproduced and dispositioned with evidence; no accepted failure is hidden or rewritten merely for greener totals. Commit requires separate approval.

### 9. RES-ORCHESTRATION — Implement optional HPC orchestration resources

Separately approved deep feature for dependency DAG, persistent health, per-stage retries and gate-aware run-from-scratch.

Acceptance: Synthetic scheduler/failure tests pass before any real submission; current designs are not described as already implemented.

### 10. RES-RESEARCH — Propose optional atlas and runtime research resources

Prepare hypothesis-led proposals for pack-backed validation, CIFTI/surface analytics, additional parcellations or portable pinned-R packaging.

Acceptance: Each option has separate scientific/licensing approval; packs remain out of CI, CIFTI/surface stays inactive by default and machine-local R paths are never called portable.

### 11. RES-IMPORT-LIMITS — Harden Settings Import resource and type limits

Follow-up to FIX-IMPORT: iterate structure children lazily, refuse empty/non-mapping uploads at load, validate list-shaped allowlisted leaves, add a pre-parse byte cap, clarify Reset wording, and strengthen behavior-level tests.

Acceptance: Adversarial inputs fail before expensive allocation/parsing; valid uploads and current conflict/Save semantics remain unchanged; focused unit/E2E and UI gates pass. Commit requires separate approval.

### 12. RES-HPC-INTEGRATION-PATHS — Retire integration-driver path defaults

Move script/integration_hpc_submit_all_levels.sh legacy env-default roots to reviewed config/explicit inputs, add the script to privacy coverage, and assert wrapper/app placeholder tables remain equal.

Acceptance: Missing roots fail before writes/connections/submission; valid legacy behavior and explicit root overrides remain; privacy and synthetic wrapper tests pass. No real HPC; commit requires separate approval.

### 13. RES-ATLAS-TRANSFORM-VALIDATION — Close unused-transform validation edges

Refuse unused same-space transforms/acknowledgements or narrow the CLI contract, and refuse affine components lacking TransformParameters instead of skipping them.

Acceptance: Synthetic no-output regressions cover both paths; valid H5/NIfTI behavior and transform math remain unchanged; documentation matches end-to-end behavior. Prepared packs remain untouched; commit requires separate approval.

### 14. RES-ATLAS-RELOCATION — Complete pack-wide relocation hardening

Extend local-path guards to atlas_description.json, reject empty-authority URIs, validate CLI URIs before resampling, refine free-text path detection, and document dataset-root relocation. Correct any test-count/probe evidence drift.

Acceptance: Synthetic hostile descriptions/URIs fail before expensive work; relocated dataset roots validate after input removal; docs match actual guards. Prepared packs remain untouched; commit requires separate approval.

### 15. RES-TXN-AUDIT-HARDENING — Refine transaction audit provenance

Bind recovery event names to the recoverer, refine near-duplicate problem text and planned-after wording, and review lockless uncommit pre-image snapshot timing.

Acceptance: Synthetic recovery records cannot choose misleading event labels; audit lineage and warnings remain truthful; valid recovery and full fault matrix pass. No active state; commit requires separate approval.

### 16. RES-SBATCH-HARDENING — Refine sbatch residual reporting

Address nonblocking audit notes: signal-status classification, unknown-probe/no-op notes, attempted-write ordering and probe assertions.

Acceptance: Signal-killed sbatch clients cannot be reported as refused without unknown-outcome handling; notes match probes; tests inspect on-disk ledger effects. No real jobs; commit requires separate approval.

### 17. RES-SEED-PROBE-DIR — Repair SeedCatalog probe discovery branch

Replace or remove the dead XcpdDiscovery.find_timeseries_dir call, pass the correct bids root and narrow swallowed exceptions while preserving synthetic and real-data discovery behavior.

Acceptance: Probe resolution works for single/multi-subject layouts and missing outputs; existing hermetic and opt-in real-data tests pass with no broad exception suppression. Commit requires separate approval.

### 18. QSI-26.0.1 — Evaluate QSIRecon 26.0.1 for ACT-HSVS and Longevity atlas

Before production connectomes, pin and verify QSIRecon 26.0.1 image digest and compatibility with QSIPrep 1.1.1, SS3T ACT-hsvs and LongevitySchaefer400TianCer. Build/install only through separately approved HPC jobs. Test resolved FS/HSVS paths, registration Dice/transforms, 5TT sums, MIF/NIfTI grid equality and atlas TSV/node naming.

Acceptance: Version/digest and raw smoke evidence recorded; no issue #399 grid mismatch; no production connectome claim before passing. Every build and smoke run requires separate HPC/real-execution approval.

## 2. Completed Remediation Trail (24)

| Status | ID / Title |
|---|---|
| Done | SNAP-00 — Preserve deferred guide work |
| Done | LANE-01 — Establish clean no-guide validation lane |
| Done | LEGACY-VIEWER — Confirm completed visualization remediation |
| Done | EVD-00 — Reconcile closeout evidence and stale visualization todo |
| Done | REL-00 — Inventory King-derived redistribution scope |
| Done | REL-01 — Publish no-guide branch and obtain exact-SHA CI |
| Done | EVD-02 — Publish durable validation and CI closeout |
| Done | FIX-CI-INGEST — Stabilize historical-BIDS ingest E2E |
| Done | FIX-EC — Correct XCP-D EC bandpass presentation |
| Done | FIX-IMPORT — Harden Settings Import staging |
| Done | FIX-APPROVAL — Make approval-state read-back truthful |
| Done | FIX-HPC-PATHS — Remove legacy group-submit project path defaults |
| Done | FIX-MASK — Enforce whole-brain mask policy in read-back |
| Done | ATLAS-GUARDS — Close atlas metadata and manager guards |
| Done | ATLAS-SIDECAR — Generate relocation-safe atlas sidecars |
| Done | TXN-CORE — Add journalled mutation recovery |
| Done | PTFCE-RESUME — Invalidate unsafe pre-fix pTFCE resumes |
| Done | PTFCE-R — Record corrected-boundary pinned-R cross-check |
| Done | TXN-RUN — Make run and pTFCE status crash-safe |
| Done | CAL-VOXEL — Perform real-cohort-like custom-voxel calibration |
| Done | GUIDE-01 — Re-derive deferred guide family on current UI |
| Done | LIVE-01 — Integrate approved reviewed SHA into live checkout |
| Done | FAST-REVIEW — Decide FastSurfer version, stream and HPC scope |
| Done | HPC-WORKFLOW — Build adaptive config-driven FastSurfer workflow |
