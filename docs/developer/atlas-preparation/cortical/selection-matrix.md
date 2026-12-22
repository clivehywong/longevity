# Cortical atlas selection — comparison and recommendations

**Nothing here is activated.** This document exists so a later selection can be
made with the trade-offs and the costs visible. All numbers below are measured
from the staged pack or read from the live checkout; nothing is estimated.

---

## 1. Decision inputs already true in this project

Read-only observations from the live checkout (`$LIVE_CHECKOUT`, see the
environment block in `README.md` §0):

| Fact | Evidence |
|---|---|
| The connectivity pipeline consumes **XCP-D mean-timeseries TSVs**, not atlas volumes | `script/compute_network_connectivity_xcpd.py` uses `outputs.mean_timeseries` |
| XCP-D outputs here are **volumetric MNI res-2 only** — no `.dtseries.nii`, no `den-91k` | 0 `*.dtseries.nii` under `derivatives/preprocessing/xcpd` |
| fMRIPrep **does** produce fsLR spheres (`space-fsLR_desc-reg_sphere`, `desc-msmsulc`) | `derivatives/preprocessing/fmriprep/sub-*/anat/` |
| XCP-D mean timeseries already exist for several atlases | see the table below |
| Cohort / scan | 44 subjects (40 longitudinal, 2 sessions); 480 volumes, TR 0.8 s, 6.4 min |

Existing XCP-D mean-timeseries coverage (files per pipeline):

| Atlas | `fc` | `fc_gsr` | `ec` |
|---|---|---|---|
| `4S256Parcels` | 80 | 76 | 76 |
| `4S456Parcels` | 80 | 76 | 76 |
| `Glasser` | 80 | 76 | 76 |
| `Gordon` | 80 | 76 | 76 |
| `LongevitySchaefer200` | 54 | 54 | 57 |
| `Tian` | 128 | 124 | 127 |

**Consequence:** the fsLR32k and fsaverage assets staged in this pack are not
consumable by the current pipeline, which reads volumetric MNI BOLD. They are
staged for a possible future surface path and for provenance completeness. The
**MNI 2 mm volumes are the assets that matter today.**

---

## 2. Candidate comparison

| | `schaefer2018-200` | `schaefer2018-400` | `yan2023-homotopic-400` | `glasser-hcpmmp1-360` | `gordon-333` |
|---|---|---|---|---|---|
| Parcels | 200 | 400 | 400 | 360 | 333 |
| Edges (undirected) | 19,900 | 79,800 | 79,800 | 64,620 | 55,278 |
| Modality | rs-FC | rs-FC | rs-FC | multi-modal (myelin/T1/T2/FC) | rs-FC |
| Homotopic L/R pairs | no | no | **yes, verified** | not applicable | not applicable |
| Network labels released | Yeo 7, Yeo 17 (+ Kong 17 upstream) | Yeo 7, Yeo 17 (+ Kong 17 upstream) | Yeo 7, Yeo 17, Kong 17 | Yeo 7 / Mesulam / von Economo (via XCP-D, per Paquola 2019) | 12 communities (via XCP-D) |
| Official MNI volume | yes | yes | yes | via XCP-D redistribution | via XCP-D redistribution |
| Official fsLR32k dlabel | yes | yes | yes | redistribution only (see `blockers.md`) | redistribution only (see `blockers.md`) |
| fsaverage `.annot` | yes | yes | yes | yes (CANlab redistribution) | **no** |
| Timeseries already in the project | yes, inside `4S256Parcels` | yes, inside `4S456Parcels` | **no** | **yes** (80/76/76) | **yes** (80/76/76) |
| Licence clarity | MIT | MIT | MIT | XCP-D records atlas licence as "unknown" | XCP-D records atlas licence as "unknown" |

---

## 3. Verified relationships that change the cost of a choice

These are measured, not assumed.

1. **Schaefer-200 and Schaefer-400 are already inside the existing 4S timeseries.**
   * Geometry: the cortical label maps of
     `tpl-MNI152NLin6Asym_atlas-4S456Parcels_res-2_dseg.nii.gz` (labels 1–400)
     and `..._4S256Parcels_...` (labels 1–200) are **voxel-identical** to the
     pinned CBIG Schaefer-400 / Schaefer-200 7Networks volumes after the
     documented x-axis flip — **0 differing voxels out of 132,032** labelled
     voxels in both cases.
   * Names: the 4S TSV `label_7network` column matches the pinned CBIG
     7Networks names index-for-index (**0/400** and **0/200** mismatches), and
     `label_17network` matches the pinned CBIG 17Networks names via
     `index_17network` (**0/400** and **0/200** mismatches).
   * Column order: an existing XCP-D `4S456Parcels` mean-timeseries TSV has 456
     columns whose headers are the AtlasPack `name` values in index order, so
     columns 1–400 are the Schaefer-400 nodes.
   * **Caveat:** this is an observed agreement between these specific files at
     these specific pins. It is *not* a general statement that AtlasPack and
     CBIG are equivalent, and per-file column order should still be checked
     before any subsetting.
2. **`LongevitySchaefer200` is mislabelled as `MNI152NLin2009cAsym`.** Its
   volume is affine- and voxel-identical to the official CBIG Schaefer-200
   `FSLMNI152_2mm` file, on the **91×109×91** grid. The project's
   `MNI152NLin2009cAsym` res-02 template is **97×115×97**. The BIDS `tpl-`
   entity therefore does not match the data. Its own sidecar says it came from
   `atlases/schaefer200_7net.nii`. Whether the existing
   `LongevitySchaefer200` timeseries are affected should be verified before
   they are reused; nothing was changed here.
   **Space status: `requires_transform`.** It is quarantined in the prepared
   metadata, and a byte-exact prepared copy is staged under
   `atlases/cortical/_quarantine/longevity-schaefer200/` with a name derived
   from the measured geometry (`MNI152NLin6Asym` res-02). No resampling is
   needed — only the declaration is wrong. The live source was not touched.
   See `space-validation.md` for the four independent lines of proof.
3. **Homotopy is verified only for Yan2023.** Mean Dice for
   L*k* vs R*k*+200 on the symmetric fsLR32k mesh: **0.836** (min 0.486,
   max 0.944), identical across all three released network orders. The Schaefer
   control is 0.037–0.126.

---

## 4. Recommendations

### If the goal is continuity with the published work
**`schaefer2018-400`, 7Networks.** It is the cortex already used in the
LongevitySchaefer400TianCer 442 atlas, so results stay comparable. Cheapest
path: the parcels are already present in the existing `4S456Parcels`
timeseries, so no new preprocessing is required if the subsetting in §3.1 is
verified.

### If the goal is a smaller, better-powered node set
**`schaefer2018-200`, 7Networks.** 19,900 edges instead of 79,800, which matters
for a 2×2 mixed design on 40 longitudinal subjects. Also already present inside
`4S256Parcels`. Use 17Networks only if the finer network labels are needed for
interpretation — the parcels are identical either way.

### If the goal is lateralisation or homotopic analyses
**`yan2023-homotopic-400`.** This is the only candidate with verified
left/right parcel correspondence, and it is the one genuinely new capability in
this pack. Cost: no timeseries exist yet, so a new XCP-D run is required. Pick
`yeo17` if the finer network labels are wanted; `kong17` is also released and
staged.

### If the goal is multi-modal grounding or cross-modal robustness
**`glasser-hcpmmp1-360`.** The project already uses Glasser motor ROIs for a
subdivided-FC robustness check, and full-cohort timeseries already exist
(80/76/76). Two caveats: the atlas licence is recorded as "unknown" by XCP-D,
and the native fsLR32k artifact is login-blocked (see `blockers.md`).

### If the goal is an independent functional replication
**`gordon-333`.** Different parcel boundaries from Schaefer, full-cohort
timeseries already exist, 55,278 edges. Caveats: no fsaverage annotation
upstream, and the staged fsLR32k file is a cortex-only XCP-D redistribution
whose parcel index convention differs from the BALSA artifact.

### Not recommended as a *cortical* choice
`4S456Parcels` / `4S256Parcels` as a whole are whole-brain atlases
(cortex + CIT168 + HCP thalamus + King-10); the subcortical lane covers that
question. DiFuMo is probabilistic and whole-brain, and is already the project's
workhorse. CAB-NP, Brainnetome, Kong MS-HBM and Yeo 2011 are covered in
`non-core-comparison.md`.

---

## 5. What a selection would actually cost

Recorded so the choice is not made blind. **None of this was done.**

| Path | Work required |
|---|---|
| Schaefer-200 / Schaefer-400 from existing 4S timeseries | Verify per-file column order, then subset columns. No HPC, no new preprocessing. Needs a reviewed script change. |
| Glasser / Gordon | Timeseries already exist. Selecting them means pointing the connectivity scripts at the existing `atlas-Glasser` / `atlas-Gordon` outputs — a configuration change plus a full re-run of the connectivity and group-statistics stages. |
| Yan2023 homotopic 400 | New XCP-D run on the HPC with the staged MNI volume added as a BIDS-Atlas dataset, then the full connectivity + group-statistics chain. |
| Any surface (fsLR32k / fsaverage) use | New pipeline capability: the project currently has no CIFTI path. Out of scope for an atlas choice. |

Also note: `atlases/` is git-ignored, so promoting a chosen atlas into a tracked
location is a separate, reviewed step.

---

## 6. Open questions for the user

1. Is the intended analysis volumetric-only, or is a surface/CIFTI path being
   considered? (This determines whether the fsLR32k and fsaverage assets staged
   here are useful at all.)
2. Is homotopic correspondence a requirement, or only a nice-to-have?
3. Is 400-node granularity still wanted given 79,800 edges on 40 longitudinal
   subjects, or should 200 be preferred for power?
4. Which network labelling should be canonical for reporting — Yeo 7, Yeo 17,
   or Kong 17? All three are official for Schaefer and Yan, and they cover
   identical parcels.
5. Should the `LongevitySchaefer200` template-name discrepancy (§3.2) be fixed
   before anything else is selected?
