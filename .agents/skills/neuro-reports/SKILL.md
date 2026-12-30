---
name: neuro-reports
description: Use when generating or validating multimodal HTML analysis reports (FC, EC, SC, cortical thickness, motor seed-voxel) for the walking-intervention study — figure conventions (nilearn glass brains, surface renders, connectome plots), self-contained Jinja2 HTML, Playwright validation at 1920x1080, claims-vs-numbers traceability, and EC non-causal labelling.
---

# Neuro Reports — Longevity Multimodal Analysis

## Deliverables

- `docs/reports/260815-multimodal/{fc,ec,sc,thickness,summary}.html` — self-contained (figures embedded or in `assets/`).
- Snapshots: `derivatives/analysis/260815-multimodal-intervention/<modality>/{features,stats,figures}/`.

## Hard rules

1. Every reported statistic must be traceable to a file under `stats/` (table + exact value). No hand-typed numbers.
2. EC report: ALL results labelled hypothesis-generating / non-causal (Granger/sDCM on TR=0.8s BOLD cannot support causal claims).
3. Reports state the cohort: n=54 two-timepoint subjects (29 Control / 25 Walking); 13 single-session subjects excluded from all analyses.
4. Exploratory results visually separated from confirmatory (6-ROI set) results; multiplicity method stated per section.
5. Figures: nilearn glass brains (volumetric), nilearn/matplotlib surface renders for thickness (fsaverage), connectome circle + heatmap for matrices, raincloud plots for ROI distributions, volcano/forest plots for effects. Minimum 150 dpi, consistent colormaps (effect sizes: `RdBu_r` with symmetric limits).

## Validation (`AGENTS.md §2`)

- `pytest-playwright`, headless Chromium, viewport `1920×1080` (no compromise).
- Screenshot every report section → `docs/test-results/report-<modality>-260815/images/`.
- If screenshot capture fails: STOP and report — no workarounds.
- Checks: zero broken images, all sections render, numbers in HTML == numbers in stats tables (spot-check assertions).

## Report builders

Under `script/report/` (Jinja2):
- `script/report/build_multimodal_report.py`
- `script/report/build_motor_seed_voxel_report.py`

Inputs: `stats/` tables + `figures/` dirs; never recompute stats inside the report builder.
