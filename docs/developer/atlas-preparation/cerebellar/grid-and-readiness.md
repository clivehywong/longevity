# Grid verification, space identity and QSIRecon readiness

Follow-up metadata/validation pass, 2026-12-19. Downloads nothing, changes no
asset, reads no study data. Produced by
`script/atlas_preparation/cerebellar/verify_grids_and_readiness.py`; the machine-readable outputs are
`reference_grids.json`, `grid_verification.json`, `qsirecon_readiness.json` and
`surface_assets.json`.

## 0. How this pass is run

Nothing outside this worktree is implied. Both roots are explicit and have **no
defaults**:

```bash
python script/atlas_preparation/cerebellar/verify_grids_and_readiness.py \
    --live-root <live project checkout> \
    --templateflow-root <TemplateFlow cache>
```

Without them the pass still runs against the worktree pack, records
`live_root_used: null` / `templateflow_root_used: null`, marks the missing
references unavailable and cannot compute QSIRecon readiness.

Heavy passes are reserved with the documented two-step heavy helper form
(`node <heavy.cjs> wait <label>`, then `node <heavy.cjs> claim <ticket> -- <cmd>`),
not through a PATH shim.

## 1. The five spaces, kept apart

| space | what it is | grid (verified) |
|---|---|---|
| **MNI152NLin6AsymC** | Diedrichsen cerebellar-only **crop** of MNI152NLin6Asym | `153x103x84`, 1 mm, `diag(-1,1,1)` origin `(76,-108,-72)` |
| **MNI152NLin6Asym** | TemplateFlow **full-brain** template | 1 mm `182x218x182` (desc-brain variant used); 2 mm on the project grid |
| **MNI152NLin2009cSymC** | Diedrichsen cerebellar-only crop of the 2009c **symmetric** template | `153x100x79`, 1 mm, `diag(1,1,1)` origin `(-76,-103,-70)` |
| **MNI152NLin2009cAsym** | TemplateFlow **full-brain** 2009c **asymmetric** template | 1 mm `193x229x193`, origin `(-96,-132,-78)` |
| **SUIT** | Diedrichsen cerebellar-only template, **not** an MNI template | `141x95x87`, 1 mm, origin `(-70,-100,-75)` |

Verified relations:

* `MNI152NLin6AsymC` is a **voxel-aligned crop** of the TemplateFlow full-brain
  `MNI152NLin6Asym` 1 mm grid (integer voxel transform, crop inside the
  full-brain world box). Same world space, same anatomy, different voxel
  sampling - so a world-affine resample between them is exact.
* `MNI152NLin2009cSymC` could **not** be cross-checked: the TemplateFlow
  full-brain `MNI152NLin2009cSym` file in the local cache is a 0-byte placeholder.
  Treat that space as verified only against the upstream template itself.
* `MNI152NLin2009cAsym` is **not** the same template as `MNI152NLin2009cSymC`
  (symmetric vs asymmetric). Never map one onto the other with an affine resample.

## 2. Trusted references used (all read-only, none from this pack's atlases)

| reference | source |
|---|---|
| `tpl-MNI152NLin6AsymC`, `tpl-MNI152NLin2009cSymC`, `tpl-SUIT` | this pack (`templates/`) |
| TemplateFlow `MNI152NLin6Asym` 1 mm (desc-brain) + Schaefer atlas on the same grid | `~/.cache/templateflow` |
| TemplateFlow `MNI152NLin6Asym` 2 mm Schaefer atlas | `~/.cache/templateflow` |
| TemplateFlow `MNI152NLin2009cAsym` 1 mm HOCPA atlas, 2 mm brain mask | `~/.cache/templateflow` |
| QSIRecon `atlas-4S456Parcels`, `atlas-Buckner7Cereb`, `atlas-ZonesCereb` | project `derivatives/preprocessing/qsirecon/atlases/` |
| project `4S256Parcels`, `tpl-MNI152NLin6Asym_res-02`, `tpl-MNI152NLin2009cAsym_res-02`, FSL MNI152 2 mm mask, local Buckner conformed map | project `atlases/` |

Reference cross-checks (all pass):

* TemplateFlow `MNI152NLin6Asym` 1 mm desc-brain T1w and the 1 mm Schaefer atlas
  share one grid, so the desc-brain file may stand in for the plain T1w (which is
  a 0-byte placeholder locally).
* TemplateFlow `MNI152NLin2009cAsym` 1 mm and the project's QSIRecon 4S456 atlas
  are the **same grid**.
* TemplateFlow `MNI152NLin2009cAsym` 2 mm mask and the project's 2 mm template
  copy share one grid.
* TemplateFlow `MNI152NLin6Asym` 2 mm and the project 4S atlas share one grid.

## 3. Header facts that were verified, not assumed

For every NIfTI in the pack the qform code, sform code, affine, shape, zooms,
orientation and units were read and compared with the references.

* **No file in the pack declares MNI in its header.** Every `sform_code` is `0`
  (unknown) or `2` (aligned); none is `4` (`mni_152`). 26 files have
  `qform_code = 0` (no qform at all); the remaining 21 have `qform == sform`.
  The space identity therefore never comes from the NIfTI codes. For contrast,
  the TemplateFlow reference files used here do declare `qform_code = 4 /
  sform_code = 4` (`mni_152`).
* Storage orientation is mixed: 25 files are LAS, 22 are RAS, and several
  `space-SUIT` files are stored mirrored relative to `tpl-SUIT_T1w.nii`
  (atlas-to-template voxel transform `x -> 140 - x`). Same world space, mirrored
  storage - index-space resampling would flip the map left-right.
* `tpl-MNI152NLin6AsymC_desc-cereb_mask.nii` has the same shape and direction
  cosines as its own T1w but its origin differs by **-2 mm in x**. It must not be
  used as the reference mask without accounting for that offset.

## 4. Lattice is not space - the trap this pass was written for

Several official files that carry `space-MNI` are **not** on the
`tpl-MNI152NLin6AsymC` grid. They sit on the `141x95x87` **SUIT lattice** while
containing MNI152NLin6Asym-anatomy data:

| file | lattice | anatomy |
|---|---|---|
| `atl-MDTB10_space-MNI_dseg.nii` | identical to `tpl-SUIT` | MNI152NLin6Asym (verified) |
| `atl-Buckner7_space-MNI_dseg.nii` | identical to `tpl-SUIT` | MNI152NLin6Asym (verified) |
| `atl-Buckner17_space-MNI_dseg.nii` | identical to `tpl-SUIT` | unverifiable |
| `atl-Ji10_space-MNI_dseg.nii` | identical to `tpl-SUIT` | unverifiable |

The anatomy of the two verified cases was established against **independent
trusted renderings**, not against the filename:

* MDTB10 `space-MNI` resampled onto the project 4S256 / 4S456 / Longevity442
  grid matches the King 2019 labels already embedded there on **100 %** of 21 728
  overlapping voxels;
* Buckner7 `space-MNI` resampled onto the project's own 2 mm map matches on
  **99.09 %** of overlapping voxels.

For the same atlases, the `space-SUIT` files match those MNI renderings far worse
(84.6 % and 90.0 %), which shows the two space tokens really do describe different
data. Overlap statistics against the pack templates were tried as an
anatomy discriminator and are **inconclusive** (mean normalised intensity and
cerebellar-mask Dice both fail to separate known MNI from known SUIT files), so
they are deliberately not used to decide anatomy.

## 5. Four-way classification

| class | count | meaning |
|---|---|---|
| `validated_native` | 27 | header grid identical to the trusted reference grid of the declared space |
| `validated_transformed` | 2 | not on the declared-space grid, but the world-affine transform to an independent trusted rendering was verified |
| `requires_transform` | 13 | a documented world-affine (or nonlinear) transform is required before use on the target grid |
| `blocked` | 5 | the declared space or the file's meaning cannot be established |

`validated_transformed`: `king2019-mdtb10/atl-MDTB10_space-MNI_dseg.nii`,
`buckner2011-7net/atl-Buckner7_space-MNI_dseg.nii`.

### What `validated_transformed` means here (and what it does not)

In this pack `validated_transformed` means: **the volume is not on the
declared-space reference grid, but the world-affine transform to an independent
trusted rendering of the same atlas in that space was measured and agreed.** It
does **not** mean "resampled and validated onto a target grid", which is how the
cortical and subcortical packs use the same label. Do not carry that meaning
across packs.

### Per-volume `reference_independence`

Every volume now carries a `reference_independence` object with a `level`, the
`evidence` actually used, and a note:

| level | meaning |
|---|---|
| `independent_templateflow_crosscheck` | the lattice was matched to a reference that is itself cross-checked against TemplateFlow (only `tpl-MNI152NLin6AsymC`) |
| `independent_trusted_rendering` | the declared anatomy was confirmed against an independent rendering of the same atlas (the two `validated_transformed` volumes) |
| `upstream_template_only` | matched only against the upstream template shipped in the pack - **no independent verification** |
| `none` | blocked, or no reference matched |

**Do not overstate the symmetric and SUIT spaces.** `MNI152NLin2009cSymC` and
`SUIT` volumes are `upstream_template_only`:

* `MNI152NLin2009cSymC` - the full-brain TemplateFlow `MNI152NLin2009cSym`
  reference is unavailable (0-byte placeholder in the local cache), so the crop
  relationship could not be confirmed. These volumes are `validated_native`
  **relative to the upstream template only**.
* `SUIT` - there is no TemplateFlow counterpart at all; the lattice and the
  anatomy rest on the upstream SUIT template alone.

A `validated_native` classification for those two spaces therefore means "grid
identical to the upstream template", not "independently verified space".

`blocked`:

* `buckner2011-17net/atl-Buckner17_space-MNI_dseg.nii` - declared anatomy
  unverifiable; the only candidate independent rendering disagrees on 13.6 % of
  overlapping voxels and the masks differ by about 6 %.
* `ji2019-cabnp10/atl-Ji10_space-MNI_dseg.nii` - no independent trusted rendering
  exists in this environment.
* `buckner2011-7net/atl-Buckner7_desc_confid_space-MNI.nii` and
  `..._desc-confid_space-SUIT.nii` - byte-identical files, so at least one space
  token is wrong; the map type is also undeclared upstream.
* `buckner2011-17net/atl-Buckner17_desc-confid_space-MNI.nii` - anatomy
  unverifiable and map type undeclared.

## 6. QSIRecon readiness

**Target grid** (from the project's own QSIRecon atlas directory, verified equal
to the TemplateFlow `MNI152NLin2009cAsym` 1 mm grid):

* space `MNI152NLin2009cAsym`, resolution 1 mm
* shape `193 x 229 x 193`, affine `diag(1,1,1)` origin `(-96,-132,-78)`,
  orientation RAS
* the QSIRecon-provided `atlas-4S456Parcels` is `uint32` with
  `qform_code 0 / sform_code 2`; the project's own cerebellar atlases on the same
  grid (`atlas-Buckner7Cereb`, `atlas-ZonesCereb`) are `float64` with
  `qform_code 1 / sform_code 1`.

**Versions - declared and actual are kept in separate fields.**

`declared_versions` is parsed from `longevity_config.yaml` with
`yaml.safe_load` (`qsiprep.version`, `qsirecon.version`,
`hpc.singularity_images.qsiprep` / `.qsirecon`, `qsirecon.recon_spec`,
`qsirecon.atlases`). There are **no literal fallbacks**: a missing key is
reported in `missing_keys` instead of being filled in.

`actual_output_versions` is separate evidence read from
`derivatives/preprocessing/qsirecon/dataset_description.json` (`GeneratedBy`).

The two disagree, and the recorded values are whatever the files contain:

| evidence | qsiprep | qsirecon |
|---|---|---|
| declared (`longevity_config.yaml`) | see `declared_versions.qsiprep.version` | see `declared_versions.qsirecon.version` |
| actual output (`dataset_description.json`) | see `actual_output_versions.generated_by` | see `actual_output_versions.generated_by` |

The outputs on disk were generated by a newer QSIRecon than the configuration
declares. Any atlas prepared for QSIRecon should be checked against the version
actually used for the run, not against the config key.

Neither field is populated unless `--live-root` is given; without it the scripts
record `live_root_used: null` and the version fields report themselves as
unavailable.

**Readiness of this pack:**

* **No volume in this pack is QSIRecon-ready as-is.** None matches the target
  grid.
* `MNI152NLin6AsymC` / `MNI152NLin6Asym` volumes: world-affine resample onto the
  full-brain `MNI152NLin6Asym` grid, then the TemplateFlow nonlinear warp
  `tpl-MNI152NLin2009cAsym_from-MNI152NLin6Asym_mode-image_xfm.h5` with
  `antsApplyTransforms -n NearestNeighbor`. **An affine-only resample is a
  documented fallback, not an equivalent** - the project's own DiFuMo19 atlas was
  built with exactly that fallback and records it in its QC JSON.
* SUIT-space volumes: the upstream SUIT deformation field is required
  (`tpl-SUIT_from-MNI152NLin6AsymC_mode-image_xfm.nii`, deliberately not
  downloaded), then the nonlinear warp to 2009cAsym.
* `MNI152NLin2009cSymC` volumes: no direct upstream transform to
  `MNI152NLin2009cAsym` exists; a composed chain would be needed.

**Lowest-burden path, already available:** the QSIRecon
`atlas-4S456Parcels_space-MNI152NLin2009cAsym_res-01_dseg.nii.gz` already carries
the King 2019 MDTB cerebellar regions as labels **447-456**
(`Cerebellar_Region1..10`, `atlas_name = Cerebellum`). Resampling the official
MDTB10 `space-MNI` map onto that grid reproduces those labels only to **84.06 %**
(mask Dice 0.930) because the QSIRecon copy is in 2009cAsym anatomy - so do not
affine-resample the official map onto the QSIRecon grid and expect the same
result. Use the existing labels.

## 7. Surface assets - SUIT mesh, not MNI

`tpl-SUIT_flat.surf.gii` metadata: `Caret-Version 5.65`, `configuration_id FLAT`,
`coordframe_id CN`, `structure cerebellum`, `topo_file CUT.topo`;
**28 935 vertices / 56 588 triangles**.

Every `*_dseg.label.gii` in the pack has exactly **28 935** vertices, i.e. they
are all on the **SUIT cerebellar flat map** - an outer-hull display surface, not
an MNI cortical surface and not a complete unfolding.

Consequences recorded:

* the Diedrichsen anatomical surface file carries only labels 1-28; the six deep
  nuclei (29-34) are absent from the surface;
* `atl-NettekovenAsym68_dseg.label.gii` carries 63 distinct values against 68 in
  the volume;
* the Nettekoven surface files start at label 1 (no background value), the others
  start at 0.
