# Cerebellar atlas preparation - documentation index

Prepared 2026-12-19 for the cerebellar selection pack in `atlases/cerebellum/`.
No commits, no study data, no analysis, no HPC, no configuration edits.

| document | content |
|---|---|
| `selection-pack.md` | what was prepared, functional vs anatomical, exact labels/spaces/formats, guidance, blocked items |
| `sources-and-licenses.md` | pinned source, per-atlas licence, licence conflicts and caveats |
| `grid-and-readiness.md` | header/grid verification against trusted references, the four-way classification, QSIRecon readiness, surface assets |
| `validation_summary.json` | machine-readable output of `validate_and_qc.py` |
| `reference_grids.json` | trusted reference grids and their cross-checks |
| `grid_verification.json` | per-volume header facts, lattice match, classification, limitations |
| `qsirecon_readiness.json` | target grid, version facts, per-volume readiness |
| `surface_assets.json` | SUIT flat-map mesh facts and the surface label files |
| `script/atlas_preparation/cerebellar/` | the three reproducible scripts used to build and verify the pack (permanent scripts, per AGENTS.md) |
| `tests/atlas_preparation/cerebellar/` | regression tests for space classification, config reading, no hardcoded live default, readiness and the documented statements |

## Direct answer: which of these are functional?

**Functional** (derived from task-evoked or resting-state fMRI):

* Nettekoven 2024 - Sym32, Asym32, Asym68 (task-based fusion of 7 datasets)
* King 2019 MDTB10 (multi-domain task battery)
* Buckner 2011 - 7 networks and 17 networks (resting-state)
* Ji 2019 / CAB-NP - 10 networks (resting-state)
* Xue 2021 (metadata only; resting-state individual parcellations)

**Anatomical** (not functional):

* Diedrichsen 2009 / 2011 - 28 cerebellar lobules + 6 deep nuclei, from manual
  identification on structural MRI

**Neither** (template, not a parcellation):

* the three Diedrichsen template spaces and the SUIT flat map

DiFuMo is functional but is **not** part of this pack; the reasons are in
`selection-pack.md`.
