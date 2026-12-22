# User Workflows

Choose the workflow page that matches your task.

## Pages

- [`functional-preprocessing-workflows.md`](functional-preprocessing-workflows.md) — **start here for fMRI preprocessing**: task-based workflows for fMRIPrep, the FD gate, XCP-D and post-XCP-D QC
- [`functional-preprocessing.md`](functional-preprocessing.md) — detailed illustrated reference: the normal preprocessing path, every user-actionable issue, and the technical reference
- [`functional-analysis-workflows.md`](functional-analysis-workflows.md) — **start here for fMRI analysis**: task-based workflows for coverage, seed and network connectivity, group statistics and the research-only custom voxel model
- [`functional-analysis.md`](functional-analysis.md) — detailed illustrated reference: the normal analysis path, every user-actionable issue, and the technical reference
- [`dicom-ingest-workflows.md`](dicom-ingest-workflows.md) — **start here for DICOM ingest**: task-based workflows for the jobs you actually have to do
- [`dicom-ingest.md`](dicom-ingest.md) — detailed illustrated reference: normal ingest path, every user-actionable issue, and the technical reference
- [`analyst-data-analysis.md`](analyst-data-analysis.md) — **start here for data analysis**: end-to-end guide for the analyst role, from sign-in to reporting
- [`bids-validation-and-qc.md`](bids-validation-and-qc.md)
- [`fmriprep-hpc-workflow.md`](fmriprep-hpc-workflow.md)
- [`connectivity-analysis.md`](connectivity-analysis.md)
- [`neuconn-app.md`](neuconn-app.md)

## Typical order

1. Validate BIDS naming and generate QA material.
2. Run or inspect preprocessing — see
   [`functional-preprocessing-workflows.md`](functional-preprocessing-workflows.md).
3. Run connectivity workflows — see
   [`functional-analysis-workflows.md`](functional-analysis-workflows.md).
4. Use NeuConn for QC review and configuration-driven operations.

## Generated standalone guides

All three task guides are also published as self-contained, read-only artifacts
served by the app at `/app/static/`:

| Guide | Artifact | In-app route |
|---|---|---|
| DICOM ingest | `neuconn_app/static/ingest_guide.xml` | Data Ingest → Ingest Guide |
| Functional preprocessing | `neuconn_app/static/functional_preprocessing_guide.xml` | fMRI Analysis → Preprocessing → 📖 Preprocessing Guide |
| Functional analysis | `neuconn_app/static/functional_analysis_guide.xml` | fMRI Analysis → Subject-Level → 📖 Functional Analysis Guide |

They are generated from the Markdown above by
`script/build_ingest_guide_html.py` (default key `ingest`, otherwise
`--guide <key>`); never edit an artifact by hand. Each launcher requires the
normal app login; the standalone static documents are served without
authentication and therefore contain only synthetic documentation.
