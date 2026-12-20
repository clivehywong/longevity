# Cortical atlas pack - validation report

- pack root (run record, resolved at run time): `/tmp/opencode/longevity-neuconn-remediation/atlases/cortical`
- pack size: 45,538,202 bytes (43.4 MiB) across 135 files
- atlases validated: 5
- checks: 204 (fail 0, warn 2)
- QC overlays rendered: True

## NIfTI space status

Template assignment is measured against trusted reference images; paths and BIDS entities are declarations only.

| Atlas | File | Status | Measured template | Direction | Header | Declared | Reason |
|---|---|---|---|---|---|---|---|
| `schaefer2018-200` | `Schaefer2018_200Parcels_7Networks_order_FSLMNI152_2mm.nii.gz` | **validated_native** | MNI152NLin6Asym | LAS | ok | MNI152NLin6Asym | measured grid matches a trusted reference and the declaration agrees |
| `schaefer2018-200` | `Schaefer2018_200Parcels_17Networks_order_FSLMNI152_2mm.nii.gz` | **validated_native** | MNI152NLin6Asym | LAS | ok | MNI152NLin6Asym | measured grid matches a trusted reference and the declaration agrees |
| `schaefer2018-200` | `Schaefer2018_200Parcels_7Networks_order_FSLMNI152_2mm.nii.gz` | **validated_native** | MNI152NLin6Asym | LAS | ok | MNI152NLin6Asym | measured grid matches a trusted reference and the declaration agrees |
| `schaefer2018-200` | `Schaefer2018_200Parcels_7Networks_MNI152NLin6Asym_2mm.nii.gz` | **validated_transformed** | MNI152NLin6Asym | RAS | ok | MNI152NLin6Asym | proven derivation from Schaefer2018_200Parcels_7Networks_order_FSLMNI152_2mm.nii.gz: x-axis storage flip (LAS -> RAS), voxel-exact |
| `schaefer2018-400` | `Schaefer2018_400Parcels_7Networks_order_FSLMNI152_2mm.nii.gz` | **validated_native** | MNI152NLin6Asym | LAS | ok | MNI152NLin6Asym | measured grid matches a trusted reference and the declaration agrees |
| `schaefer2018-400` | `Schaefer2018_400Parcels_17Networks_order_FSLMNI152_2mm.nii.gz` | **validated_native** | MNI152NLin6Asym | LAS | ok | MNI152NLin6Asym | measured grid matches a trusted reference and the declaration agrees |
| `schaefer2018-400` | `Schaefer2018_400Parcels_7Networks_order_FSLMNI152_2mm.nii.gz` | **validated_native** | MNI152NLin6Asym | LAS | ok | MNI152NLin6Asym | measured grid matches a trusted reference and the declaration agrees |
| `schaefer2018-400` | `Schaefer2018_400Parcels_7Networks_MNI152NLin6Asym_2mm.nii.gz` | **validated_transformed** | MNI152NLin6Asym | RAS | ok | MNI152NLin6Asym | proven derivation from Schaefer2018_400Parcels_7Networks_order_FSLMNI152_2mm.nii.gz: x-axis storage flip (LAS -> RAS), voxel-exact |
| `yan2023-homotopic-400` | `yeo7_400Parcels_Yeo2011_7Networks_FSLMNI152_2mm.nii.gz` | **validated_native** | MNI152NLin6Asym | LAS | ok | MNI152NLin6Asym | measured grid matches a trusted reference and the declaration agrees |
| `yan2023-homotopic-400` | `yeo17_400Parcels_Yeo2011_17Networks_FSLMNI152_2mm.nii.gz` | **validated_native** | MNI152NLin6Asym | LAS | ok | MNI152NLin6Asym | measured grid matches a trusted reference and the declaration agrees |
| `yan2023-homotopic-400` | `kong17_400Parcels_Kong2022_17Networks_FSLMNI152_2mm.nii.gz` | **validated_native** | MNI152NLin6Asym | LAS | ok | MNI152NLin6Asym | measured grid matches a trusted reference and the declaration agrees |
| `glasser-hcpmmp1-360` | `tpl-MNI152NLin6Asym_atlas-Glasser_res-2_dseg.nii.gz` | **validated_native** | MNI152NLin6Asym | RAS | ok | MNI152NLin6Asym | measured grid matches a trusted reference and the declaration agrees |
| `glasser-hcpmmp1-360` | `Glasser360_MNI152NLin6Asym_2mm.nii.gz` | **validated_transformed** | MNI152NLin6Asym | RAS | ok | MNI152NLin6Asym | proven derivation from tpl-MNI152NLin6Asym_atlas-Glasser_res-2_dseg.nii.gz: identity (squeeze + int16 cast), voxel-exact |
| `gordon-333` | `tpl-MNI152NLin6Asym_atlas-Gordon_res-2_dseg.nii.gz` | **validated_native** | MNI152NLin6Asym | RAS | ok | MNI152NLin6Asym | measured grid matches a trusted reference and the declaration agrees |
| `gordon-333` | `Gordon333_MNI152NLin6Asym_2mm.nii.gz` | **validated_transformed** | MNI152NLin6Asym | RAS | ok | MNI152NLin6Asym | proven derivation from tpl-MNI152NLin6Asym_atlas-Gordon_res-2_dseg.nii.gz: identity (squeeze + int16 cast), voxel-exact |

## Quarantine

- `longevity-schaefer200`: live source declares `MNI152NLin2009cAsym`; measured `MNI152NLin6Asym` (LAS). Against the original declaration: **requires_transform**. Under the prepared name: **validated_native**. Live source `$LIVE_CHECKOUT/atlases/xcpd_project_atlases/tpl-MNI152NLin2009cAsym/tpl-MNI152NLin2009cAsym_atlas-LongevitySchaefer200_res-02_dseg.nii.gz` unmodified; prepared `_quarantine/longevity-schaefer200/longevitySchaefer200_measured-MNI152NLin6Asym_res-02_dseg.nii.gz`

## Per-atlas summary

| Atlas | Files | Formats |
|---|---|---|
| `schaefer2018-200` | 24 | cifti-dlabel, cifti-dscalar, freesurfer-annot, nifti, text |
| `schaefer2018-400` | 26 | cifti-dlabel, cifti-dscalar, freesurfer-annot, nifti, text |
| `yan2023-homotopic-400` | 27 | cifti-dlabel, cifti-dscalar, freesurfer-annot, nifti, text |
| `glasser-hcpmmp1-360` | 10 | cifti-dlabel, freesurfer-annot, nifti, text |
| `gordon-333` | 8 | cifti-dlabel, nifti, text |

## Checks

| Atlas | Check | Status | Detail |
|---|---|---|---|
| `_shared` | reference_integrity[templateflow-MNI152NLin6Asym-res02] | pass | _shared/references/tpl-MNI152NLin6Asym_res-02_T1w.nii.gz sha256 matches the registry (md5 matches the TemplateFlow S3 ETag recorded at download time) |
| `_shared` | reference_integrity[templateflow-MNI152NLin2009cAsym-res02] | pass | _shared/references/tpl-MNI152NLin2009cAsym_res-02_T1w.nii.gz sha256 matches the registry (md5 matches the TemplateFlow S3 ETag recorded at download time) |
| `_shared` | reference_integrity[fsl-MNI152-2mm-brain-mask-dil] | pass | _shared/MNI152_T1_2mm_brain_mask_dil.nii.gz sha256 matches the registry (sha256 identical to $FSLDIR/data/standard/MNI152_T1_2mm_brain_mask_dil.nii.gz) |
| `_shared` | reference_world_grid_agreement | pass | TemplateFlow NLin6Asym res-02 (RAS) and the FSL MNI152 2 mm reference (LAS) share one world grid; the comparison is direction-agnostic |
| `_shared` | reference_discrimination | pass | the NLin6Asym and NLin2009cAsym res-02 references are distinguishable by shape and world bounding box |
| `schaefer2018-200` | nifti_integer_labels[7Networks:mni_2mm] | pass | Schaefer2018_200Parcels_7Networks_order_FSLMNI152_2mm.nii.gz labels are integer valued |
| `schaefer2018-200` | nifti_label_set[7Networks:mni_2mm] | pass | Schaefer2018_200Parcels_7Networks_order_FSLMNI152_2mm.nii.gz contains exactly labels 0..200 |
| `schaefer2018-200` | space_status[7Networks:mni_2mm] | pass | Schaefer2018_200Parcels_7Networks_order_FSLMNI152_2mm.nii.gz: validated_native, measured template MNI152NLin6Asym, direction LAS (radiological (LAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'axis0_flip', 'fsl-MNI152-2mm-brain-mask-dil': 'identical'}, header ok |
| `schaefer2018-200` | cifti_axis[7Networks:dlabel] | pass | Schaefer2018_200Parcels_7Networks_order.dlabel.nii axis 0 is LabelAxis with 201 entries |
| `schaefer2018-200` | cifti_mesh[7Networks:dlabel] | pass | Schaefer2018_200Parcels_7Networks_order.dlabel.nii uses fsLR32k meshes (32492 vertices per hemisphere) |
| `schaefer2018-200` | cifti_label_table[7Networks:dlabel] | pass | Schaefer2018_200Parcels_7Networks_order.dlabel.nii label table covers exactly 0..200 |
| `schaefer2018-200` | surface_mesh_density[7Networks:dlabel] | pass | Schaefer2018_200Parcels_7Networks_order.dlabel.nii: mesh fsLR (fs_LR), density 32k |
| `schaefer2018-200` | dscalar_axis[7Networks:dscalar] | pass | Schaefer2018_200Parcels_7Networks_order.dscalar.nii axis 1 is BrainModelAxis with 64984 rows |
| `schaefer2018-200` | surface_mesh_density[7Networks:dscalar] | pass | Schaefer2018_200Parcels_7Networks_order.dscalar.nii: mesh fsLR (fs_LR), density 32k |
| `schaefer2018-200` | annot_vertices[7Networks:lh] | pass | lh.Schaefer2018_200Parcels_7Networks_order.annot matches the fsaverage vertex count (163842) |
| `schaefer2018-200` | surface_mesh_density[7Networks:annot_lh] | pass | lh.Schaefer2018_200Parcels_7Networks_order.annot: mesh fsaverage, density 164k |
| `schaefer2018-200` | annot_vertices[7Networks:rh] | pass | rh.Schaefer2018_200Parcels_7Networks_order.annot matches the fsaverage vertex count (163842) |
| `schaefer2018-200` | surface_mesh_density[7Networks:annot_rh] | pass | rh.Schaefer2018_200Parcels_7Networks_order.annot: mesh fsaverage, density 164k |
| `schaefer2018-200` | lut_rows[7Networks] | pass | Schaefer2018_200Parcels_7Networks_order_freeview_lut.txt has 200 rows |
| `schaefer2018-200` | lut_vs_dlabel_names[7Networks] | pass | all 200 LUT names match the CIFTI label table |
| `schaefer2018-200` | lut_vs_annot[7Networks:lh] | pass | all 100 LH names present in lh.Schaefer2018_200Parcels_7Networks_order.annot |
| `schaefer2018-200` | lut_vs_annot[7Networks:rh] | pass | all 100 RH names present in rh.Schaefer2018_200Parcels_7Networks_order.annot |
| `schaefer2018-200` | glossary_join[7Networks] | pass | all 200 parcel names join to the official Yeo2011 glossary |
| `schaefer2018-200` | nifti_integer_labels[17Networks:mni_2mm] | pass | Schaefer2018_200Parcels_17Networks_order_FSLMNI152_2mm.nii.gz labels are integer valued |
| `schaefer2018-200` | nifti_label_set[17Networks:mni_2mm] | pass | Schaefer2018_200Parcels_17Networks_order_FSLMNI152_2mm.nii.gz contains exactly labels 0..200 |
| `schaefer2018-200` | space_status[17Networks:mni_2mm] | pass | Schaefer2018_200Parcels_17Networks_order_FSLMNI152_2mm.nii.gz: validated_native, measured template MNI152NLin6Asym, direction LAS (radiological (LAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'axis0_flip', 'fsl-MNI152-2mm-brain-mask-dil': 'identical'}, header ok |
| `schaefer2018-200` | cifti_axis[17Networks:dlabel] | pass | Schaefer2018_200Parcels_17Networks_order.dlabel.nii axis 0 is LabelAxis with 201 entries |
| `schaefer2018-200` | cifti_mesh[17Networks:dlabel] | pass | Schaefer2018_200Parcels_17Networks_order.dlabel.nii uses fsLR32k meshes (32492 vertices per hemisphere) |
| `schaefer2018-200` | cifti_label_table[17Networks:dlabel] | pass | Schaefer2018_200Parcels_17Networks_order.dlabel.nii label table covers exactly 0..200 |
| `schaefer2018-200` | surface_mesh_density[17Networks:dlabel] | pass | Schaefer2018_200Parcels_17Networks_order.dlabel.nii: mesh fsLR (fs_LR), density 32k |
| `schaefer2018-200` | dscalar_axis[17Networks:dscalar] | pass | Schaefer2018_200Parcels_17Networks_order.dscalar.nii axis 1 is BrainModelAxis with 64984 rows |
| `schaefer2018-200` | surface_mesh_density[17Networks:dscalar] | pass | Schaefer2018_200Parcels_17Networks_order.dscalar.nii: mesh fsLR (fs_LR), density 32k |
| `schaefer2018-200` | annot_vertices[17Networks:lh] | pass | lh.Schaefer2018_200Parcels_17Networks_order.annot matches the fsaverage vertex count (163842) |
| `schaefer2018-200` | surface_mesh_density[17Networks:annot_lh] | pass | lh.Schaefer2018_200Parcels_17Networks_order.annot: mesh fsaverage, density 164k |
| `schaefer2018-200` | annot_vertices[17Networks:rh] | pass | rh.Schaefer2018_200Parcels_17Networks_order.annot matches the fsaverage vertex count (163842) |
| `schaefer2018-200` | surface_mesh_density[17Networks:annot_rh] | pass | rh.Schaefer2018_200Parcels_17Networks_order.annot: mesh fsaverage, density 164k |
| `schaefer2018-200` | lut_rows[17Networks] | pass | Schaefer2018_200Parcels_17Networks_order_freeview_lut.txt has 200 rows |
| `schaefer2018-200` | lut_vs_dlabel_names[17Networks] | pass | all 200 LUT names match the CIFTI label table |
| `schaefer2018-200` | lut_vs_annot[17Networks:lh] | pass | all 100 LH names present in lh.Schaefer2018_200Parcels_17Networks_order.annot |
| `schaefer2018-200` | lut_vs_annot[17Networks:rh] | pass | all 100 RH names present in rh.Schaefer2018_200Parcels_17Networks_order.annot |
| `schaefer2018-200` | glossary_join[17Networks] | pass | all 200 parcel names join to the official Yeo2011 glossary |
| `schaefer2018-200` | space_status[reused:official_copy] | pass | Schaefer2018_200Parcels_7Networks_order_FSLMNI152_2mm.nii.gz: validated_native, measured template MNI152NLin6Asym, direction LAS (radiological (LAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'axis0_flip', 'fsl-MNI152-2mm-brain-mask-dil': 'identical'}, header ok |
| `schaefer2018-200` | space_status[reused:project_2mm] | pass | Schaefer2018_200Parcels_7Networks_MNI152NLin6Asym_2mm.nii.gz: validated_transformed, measured template MNI152NLin6Asym, direction RAS (neurological (RAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'identical', 'fsl-MNI152-2mm-brain-mask-dil': 'axis0_flip'}, header ok |
| `schaefer2018-200` | derivative_transform[Schaefer2018_200Parcels_7Networks_MNI152NLin6Asym_2mm.nii.gz] | pass | Schaefer2018_200Parcels_7Networks_MNI152NLin6Asym_2mm.nii.gz is the exact x-axis flip of Schaefer2018_200Parcels_7Networks_order_FSLMNI152_2mm.nii.gz |
| `schaefer2018-200` | variant_parcel_geometry[7Networks] | pass | 7Networks and 17Networks cover identical vertex sets; they differ only in parcel naming / ordering, as documented by the upstream release |
| `schaefer2018-200` | homotopic_control[7Networks] | pass | mean Dice 0.037 for L1..L100 <-> R101..R200; this parcellation is not released as homotopic, so a low value is expected and is recorded as a control |
| `schaefer2018-200` | homotopic_control[17Networks] | pass | mean Dice 0.059 for L1..L100 <-> R101..R200; this parcellation is not released as homotopic, so a low value is expected and is recorded as a control |
| `schaefer2018-400` | nifti_integer_labels[7Networks:mni_2mm] | pass | Schaefer2018_400Parcels_7Networks_order_FSLMNI152_2mm.nii.gz labels are integer valued |
| `schaefer2018-400` | nifti_label_set[7Networks:mni_2mm] | pass | Schaefer2018_400Parcels_7Networks_order_FSLMNI152_2mm.nii.gz contains exactly labels 0..400 |
| `schaefer2018-400` | space_status[7Networks:mni_2mm] | pass | Schaefer2018_400Parcels_7Networks_order_FSLMNI152_2mm.nii.gz: validated_native, measured template MNI152NLin6Asym, direction LAS (radiological (LAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'axis0_flip', 'fsl-MNI152-2mm-brain-mask-dil': 'identical'}, header ok |
| `schaefer2018-400` | cifti_axis[7Networks:dlabel] | pass | Schaefer2018_400Parcels_7Networks_order.dlabel.nii axis 0 is LabelAxis with 401 entries |
| `schaefer2018-400` | cifti_mesh[7Networks:dlabel] | pass | Schaefer2018_400Parcels_7Networks_order.dlabel.nii uses fsLR32k meshes (32492 vertices per hemisphere) |
| `schaefer2018-400` | cifti_label_table[7Networks:dlabel] | pass | Schaefer2018_400Parcels_7Networks_order.dlabel.nii label table covers exactly 0..400 |
| `schaefer2018-400` | surface_mesh_density[7Networks:dlabel] | pass | Schaefer2018_400Parcels_7Networks_order.dlabel.nii: mesh fsLR (fs_LR), density 32k |
| `schaefer2018-400` | dscalar_axis[7Networks:dscalar] | pass | Schaefer2018_400Parcels_7Networks_order.dscalar.nii axis 1 is BrainModelAxis with 64984 rows |
| `schaefer2018-400` | surface_mesh_density[7Networks:dscalar] | pass | Schaefer2018_400Parcels_7Networks_order.dscalar.nii: mesh fsLR (fs_LR), density 32k |
| `schaefer2018-400` | annot_vertices[7Networks:lh] | pass | lh.Schaefer2018_400Parcels_7Networks_order.annot matches the fsaverage vertex count (163842) |
| `schaefer2018-400` | surface_mesh_density[7Networks:annot_lh] | pass | lh.Schaefer2018_400Parcels_7Networks_order.annot: mesh fsaverage, density 164k |
| `schaefer2018-400` | annot_vertices[7Networks:rh] | pass | rh.Schaefer2018_400Parcels_7Networks_order.annot matches the fsaverage vertex count (163842) |
| `schaefer2018-400` | surface_mesh_density[7Networks:annot_rh] | pass | rh.Schaefer2018_400Parcels_7Networks_order.annot: mesh fsaverage, density 164k |
| `schaefer2018-400` | lut_rows[7Networks] | pass | Schaefer2018_400Parcels_7Networks_order_freeview_lut.txt has 400 rows |
| `schaefer2018-400` | lut_vs_dlabel_names[7Networks] | pass | all 400 LUT names match the CIFTI label table |
| `schaefer2018-400` | lut_vs_annot[7Networks:lh] | pass | all 200 LH names present in lh.Schaefer2018_400Parcels_7Networks_order.annot |
| `schaefer2018-400` | lut_vs_annot[7Networks:rh] | pass | all 200 RH names present in rh.Schaefer2018_400Parcels_7Networks_order.annot |
| `schaefer2018-400` | glossary_join[7Networks] | pass | all 400 parcel names join to the official Yeo2011 glossary |
| `schaefer2018-400` | nifti_integer_labels[17Networks:mni_2mm] | pass | Schaefer2018_400Parcels_17Networks_order_FSLMNI152_2mm.nii.gz labels are integer valued |
| `schaefer2018-400` | nifti_label_set[17Networks:mni_2mm] | pass | Schaefer2018_400Parcels_17Networks_order_FSLMNI152_2mm.nii.gz contains exactly labels 0..400 |
| `schaefer2018-400` | space_status[17Networks:mni_2mm] | pass | Schaefer2018_400Parcels_17Networks_order_FSLMNI152_2mm.nii.gz: validated_native, measured template MNI152NLin6Asym, direction LAS (radiological (LAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'axis0_flip', 'fsl-MNI152-2mm-brain-mask-dil': 'identical'}, header ok |
| `schaefer2018-400` | cifti_axis[17Networks:dlabel] | pass | Schaefer2018_400Parcels_17Networks_order.dlabel.nii axis 0 is LabelAxis with 401 entries |
| `schaefer2018-400` | cifti_mesh[17Networks:dlabel] | pass | Schaefer2018_400Parcels_17Networks_order.dlabel.nii uses fsLR32k meshes (32492 vertices per hemisphere) |
| `schaefer2018-400` | cifti_label_table[17Networks:dlabel] | pass | Schaefer2018_400Parcels_17Networks_order.dlabel.nii label table covers exactly 0..400 |
| `schaefer2018-400` | surface_mesh_density[17Networks:dlabel] | pass | Schaefer2018_400Parcels_17Networks_order.dlabel.nii: mesh fsLR (fs_LR), density 32k |
| `schaefer2018-400` | dscalar_axis[17Networks:dscalar] | pass | Schaefer2018_400Parcels_17Networks_order.dscalar.nii axis 1 is BrainModelAxis with 64984 rows |
| `schaefer2018-400` | surface_mesh_density[17Networks:dscalar] | pass | Schaefer2018_400Parcels_17Networks_order.dscalar.nii: mesh fsLR (fs_LR), density 32k |
| `schaefer2018-400` | annot_vertices[17Networks:lh] | pass | lh.Schaefer2018_400Parcels_17Networks_order.annot matches the fsaverage vertex count (163842) |
| `schaefer2018-400` | surface_mesh_density[17Networks:annot_lh] | pass | lh.Schaefer2018_400Parcels_17Networks_order.annot: mesh fsaverage, density 164k |
| `schaefer2018-400` | annot_vertices[17Networks:rh] | pass | rh.Schaefer2018_400Parcels_17Networks_order.annot matches the fsaverage vertex count (163842) |
| `schaefer2018-400` | surface_mesh_density[17Networks:annot_rh] | pass | rh.Schaefer2018_400Parcels_17Networks_order.annot: mesh fsaverage, density 164k |
| `schaefer2018-400` | lut_rows[17Networks] | pass | Schaefer2018_400Parcels_17Networks_order_freeview_lut.txt has 400 rows |
| `schaefer2018-400` | lut_vs_dlabel_names[17Networks] | pass | all 400 LUT names match the CIFTI label table |
| `schaefer2018-400` | lut_vs_annot[17Networks:lh] | pass | all 200 LH names present in lh.Schaefer2018_400Parcels_17Networks_order.annot |
| `schaefer2018-400` | lut_vs_annot[17Networks:rh] | pass | all 200 RH names present in rh.Schaefer2018_400Parcels_17Networks_order.annot |
| `schaefer2018-400` | glossary_join[17Networks] | pass | all 400 parcel names join to the official Yeo2011 glossary |
| `schaefer2018-400` | space_status[reused:official_copy] | pass | Schaefer2018_400Parcels_7Networks_order_FSLMNI152_2mm.nii.gz: validated_native, measured template MNI152NLin6Asym, direction LAS (radiological (LAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'axis0_flip', 'fsl-MNI152-2mm-brain-mask-dil': 'identical'}, header ok |
| `schaefer2018-400` | space_status[reused:project_2mm] | pass | Schaefer2018_400Parcels_7Networks_MNI152NLin6Asym_2mm.nii.gz: validated_transformed, measured template MNI152NLin6Asym, direction RAS (neurological (RAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'identical', 'fsl-MNI152-2mm-brain-mask-dil': 'axis0_flip'}, header ok |
| `schaefer2018-400` | derivative_transform[Schaefer2018_400Parcels_7Networks_MNI152NLin6Asym_2mm.nii.gz] | pass | Schaefer2018_400Parcels_7Networks_MNI152NLin6Asym_2mm.nii.gz is the exact x-axis flip of Schaefer2018_400Parcels_7Networks_order_FSLMNI152_2mm.nii.gz |
| `schaefer2018-400` | surface_mesh_density[reused:lh.Schaefer2018_400Parcels_7Networks_order.annot] | pass | lh.Schaefer2018_400Parcels_7Networks_order.annot: mesh fsaverage, density 164k |
| `schaefer2018-400` | surface_mesh_density[reused:rh.Schaefer2018_400Parcels_7Networks_order.annot] | pass | rh.Schaefer2018_400Parcels_7Networks_order.annot: mesh fsaverage, density 164k |
| `schaefer2018-400` | variant_parcel_geometry[7Networks] | pass | 7Networks and 17Networks cover identical vertex sets; they differ only in parcel naming / ordering, as documented by the upstream release |
| `schaefer2018-400` | homotopic_control[7Networks] | pass | mean Dice 0.085 for L1..L200 <-> R201..R400; this parcellation is not released as homotopic, so a low value is expected and is recorded as a control |
| `schaefer2018-400` | homotopic_control[17Networks] | pass | mean Dice 0.126 for L1..L200 <-> R201..R400; this parcellation is not released as homotopic, so a low value is expected and is recorded as a control |
| `yan2023-homotopic-400` | nifti_integer_labels[yeo7:mni_2mm] | pass | yeo7_400Parcels_Yeo2011_7Networks_FSLMNI152_2mm.nii.gz labels are integer valued |
| `yan2023-homotopic-400` | nifti_label_set[yeo7:mni_2mm] | pass | yeo7_400Parcels_Yeo2011_7Networks_FSLMNI152_2mm.nii.gz contains exactly labels 0..400 |
| `yan2023-homotopic-400` | space_status[yeo7:mni_2mm] | pass | yeo7_400Parcels_Yeo2011_7Networks_FSLMNI152_2mm.nii.gz: validated_native, measured template MNI152NLin6Asym, direction LAS (radiological (LAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'axis0_flip', 'fsl-MNI152-2mm-brain-mask-dil': 'identical'}, header ok |
| `yan2023-homotopic-400` | cifti_axis[yeo7:dlabel] | pass | yeo7_400Parcels_Yeo2011_7Networks.dlabel.nii axis 0 is LabelAxis with 401 entries |
| `yan2023-homotopic-400` | cifti_mesh[yeo7:dlabel] | pass | yeo7_400Parcels_Yeo2011_7Networks.dlabel.nii uses fsLR32k meshes (32492 vertices per hemisphere) |
| `yan2023-homotopic-400` | cifti_label_table[yeo7:dlabel] | pass | yeo7_400Parcels_Yeo2011_7Networks.dlabel.nii label table covers exactly 0..400 |
| `yan2023-homotopic-400` | surface_mesh_density[yeo7:dlabel] | pass | yeo7_400Parcels_Yeo2011_7Networks.dlabel.nii: mesh fsLR (fs_LR), density 32k |
| `yan2023-homotopic-400` | dscalar_axis[yeo7:dscalar] | pass | yeo7_400Parcels_Yeo2011_7Networks.dscalar.nii axis 1 is BrainModelAxis with 64984 rows |
| `yan2023-homotopic-400` | surface_mesh_density[yeo7:dscalar] | pass | yeo7_400Parcels_Yeo2011_7Networks.dscalar.nii: mesh fsLR (fs_LR), density 32k |
| `yan2023-homotopic-400` | annot_vertices[yeo7:lh] | pass | yeo7_lh.400Parcels_Yeo2011_7Networks.annot matches the fsaverage vertex count (163842) |
| `yan2023-homotopic-400` | surface_mesh_density[yeo7:annot_lh] | pass | yeo7_lh.400Parcels_Yeo2011_7Networks.annot: mesh fsaverage, density 164k |
| `yan2023-homotopic-400` | annot_vertices[yeo7:rh] | pass | yeo7_rh.400Parcels_Yeo2011_7Networks.annot matches the fsaverage vertex count (163842) |
| `yan2023-homotopic-400` | surface_mesh_density[yeo7:annot_rh] | pass | yeo7_rh.400Parcels_Yeo2011_7Networks.annot: mesh fsaverage, density 164k |
| `yan2023-homotopic-400` | lut_rows[yeo7] | pass | yeo7_400Parcels_Yeo2011_7Networks_freeview_lut.txt has 400 rows |
| `yan2023-homotopic-400` | lut_vs_dlabel_names[yeo7] | pass | all 400 LUT names match the CIFTI label table |
| `yan2023-homotopic-400` | lut_vs_annot[yeo7:lh] | pass | all 200 LH names present in yeo7_lh.400Parcels_Yeo2011_7Networks.annot |
| `yan2023-homotopic-400` | lut_vs_annot[yeo7:rh] | pass | all 200 RH names present in yeo7_rh.400Parcels_Yeo2011_7Networks.annot |
| `yan2023-homotopic-400` | glossary_join[yeo7] | warn | 270/400 parcel names do not join to the official Yeo2011 glossary; network tokens are recorded verbatim and no mapping is inferred |
| `yan2023-homotopic-400` | nifti_integer_labels[yeo17:mni_2mm] | pass | yeo17_400Parcels_Yeo2011_17Networks_FSLMNI152_2mm.nii.gz labels are integer valued |
| `yan2023-homotopic-400` | nifti_label_set[yeo17:mni_2mm] | pass | yeo17_400Parcels_Yeo2011_17Networks_FSLMNI152_2mm.nii.gz contains exactly labels 0..400 |
| `yan2023-homotopic-400` | space_status[yeo17:mni_2mm] | pass | yeo17_400Parcels_Yeo2011_17Networks_FSLMNI152_2mm.nii.gz: validated_native, measured template MNI152NLin6Asym, direction LAS (radiological (LAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'axis0_flip', 'fsl-MNI152-2mm-brain-mask-dil': 'identical'}, header ok |
| `yan2023-homotopic-400` | cifti_axis[yeo17:dlabel] | pass | yeo17_400Parcels_Yeo2011_17Networks.dlabel.nii axis 0 is LabelAxis with 401 entries |
| `yan2023-homotopic-400` | cifti_mesh[yeo17:dlabel] | pass | yeo17_400Parcels_Yeo2011_17Networks.dlabel.nii uses fsLR32k meshes (32492 vertices per hemisphere) |
| `yan2023-homotopic-400` | cifti_label_table[yeo17:dlabel] | pass | yeo17_400Parcels_Yeo2011_17Networks.dlabel.nii label table covers exactly 0..400 |
| `yan2023-homotopic-400` | surface_mesh_density[yeo17:dlabel] | pass | yeo17_400Parcels_Yeo2011_17Networks.dlabel.nii: mesh fsLR (fs_LR), density 32k |
| `yan2023-homotopic-400` | dscalar_axis[yeo17:dscalar] | pass | yeo17_400Parcels_Yeo2011_17Networks.dscalar.nii axis 1 is BrainModelAxis with 64984 rows |
| `yan2023-homotopic-400` | surface_mesh_density[yeo17:dscalar] | pass | yeo17_400Parcels_Yeo2011_17Networks.dscalar.nii: mesh fsLR (fs_LR), density 32k |
| `yan2023-homotopic-400` | annot_vertices[yeo17:lh] | pass | yeo17_lh.400Parcels_Yeo2011_17Networks.annot matches the fsaverage vertex count (163842) |
| `yan2023-homotopic-400` | surface_mesh_density[yeo17:annot_lh] | pass | yeo17_lh.400Parcels_Yeo2011_17Networks.annot: mesh fsaverage, density 164k |
| `yan2023-homotopic-400` | annot_vertices[yeo17:rh] | pass | yeo17_rh.400Parcels_Yeo2011_17Networks.annot matches the fsaverage vertex count (163842) |
| `yan2023-homotopic-400` | surface_mesh_density[yeo17:annot_rh] | pass | yeo17_rh.400Parcels_Yeo2011_17Networks.annot: mesh fsaverage, density 164k |
| `yan2023-homotopic-400` | lut_rows[yeo17] | pass | yeo17_400Parcels_Yeo2011_17Networks_freeview_lut.txt has 400 rows |
| `yan2023-homotopic-400` | lut_vs_dlabel_names[yeo17] | pass | all 400 LUT names match the CIFTI label table |
| `yan2023-homotopic-400` | lut_vs_annot[yeo17:lh] | pass | all 200 LH names present in yeo17_lh.400Parcels_Yeo2011_17Networks.annot |
| `yan2023-homotopic-400` | lut_vs_annot[yeo17:rh] | pass | all 200 RH names present in yeo17_rh.400Parcels_Yeo2011_17Networks.annot |
| `yan2023-homotopic-400` | glossary_join[yeo17] | warn | 153/400 parcel names do not join to the official Yeo2011 glossary; network tokens are recorded verbatim and no mapping is inferred |
| `yan2023-homotopic-400` | nifti_integer_labels[kong17:mni_2mm] | pass | kong17_400Parcels_Kong2022_17Networks_FSLMNI152_2mm.nii.gz labels are integer valued |
| `yan2023-homotopic-400` | nifti_label_set[kong17:mni_2mm] | pass | kong17_400Parcels_Kong2022_17Networks_FSLMNI152_2mm.nii.gz contains exactly labels 0..400 |
| `yan2023-homotopic-400` | space_status[kong17:mni_2mm] | pass | kong17_400Parcels_Kong2022_17Networks_FSLMNI152_2mm.nii.gz: validated_native, measured template MNI152NLin6Asym, direction LAS (radiological (LAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'axis0_flip', 'fsl-MNI152-2mm-brain-mask-dil': 'identical'}, header ok |
| `yan2023-homotopic-400` | cifti_axis[kong17:dlabel] | pass | kong17_400Parcels_Kong2022_17Networks.dlabel.nii axis 0 is LabelAxis with 401 entries |
| `yan2023-homotopic-400` | cifti_mesh[kong17:dlabel] | pass | kong17_400Parcels_Kong2022_17Networks.dlabel.nii uses fsLR32k meshes (32492 vertices per hemisphere) |
| `yan2023-homotopic-400` | cifti_label_table[kong17:dlabel] | pass | kong17_400Parcels_Kong2022_17Networks.dlabel.nii label table covers exactly 0..400 |
| `yan2023-homotopic-400` | surface_mesh_density[kong17:dlabel] | pass | kong17_400Parcels_Kong2022_17Networks.dlabel.nii: mesh fsLR (fs_LR), density 32k |
| `yan2023-homotopic-400` | dscalar_axis[kong17:dscalar] | pass | kong17_400Parcels_Kong2022_17Networks.dscalar.nii axis 1 is BrainModelAxis with 64984 rows |
| `yan2023-homotopic-400` | surface_mesh_density[kong17:dscalar] | pass | kong17_400Parcels_Kong2022_17Networks.dscalar.nii: mesh fsLR (fs_LR), density 32k |
| `yan2023-homotopic-400` | annot_vertices[kong17:lh] | pass | kong17_lh.400Parcels_Kong2022_17Networks.annot matches the fsaverage vertex count (163842) |
| `yan2023-homotopic-400` | surface_mesh_density[kong17:annot_lh] | pass | kong17_lh.400Parcels_Kong2022_17Networks.annot: mesh fsaverage, density 164k |
| `yan2023-homotopic-400` | annot_vertices[kong17:rh] | pass | kong17_rh.400Parcels_Kong2022_17Networks.annot matches the fsaverage vertex count (163842) |
| `yan2023-homotopic-400` | surface_mesh_density[kong17:annot_rh] | pass | kong17_rh.400Parcels_Kong2022_17Networks.annot: mesh fsaverage, density 164k |
| `yan2023-homotopic-400` | lut_rows[kong17] | pass | kong17_400Parcels_Kong2022_17Networks_freeview_lut.txt has 400 rows |
| `yan2023-homotopic-400` | lut_vs_dlabel_names[kong17] | pass | all 400 LUT names match the CIFTI label table |
| `yan2023-homotopic-400` | lut_vs_annot[kong17:lh] | pass | all 200 LH names present in kong17_lh.400Parcels_Kong2022_17Networks.annot |
| `yan2023-homotopic-400` | lut_vs_annot[kong17:rh] | pass | all 200 RH names present in kong17_rh.400Parcels_Kong2022_17Networks.annot |
| `yan2023-homotopic-400` | glossary_join[kong17] | pass | no official Yeo2011 glossary applies to this variant; network tokens are recorded verbatim only |
| `yan2023-homotopic-400` | variant_parcel_geometry[yeo17] | pass | yeo17 and kong17 cover identical vertex sets; they differ only in parcel naming / ordering, as documented by the upstream release |
| `yan2023-homotopic-400` | variant_parcel_geometry[yeo7] | pass | yeo7 and kong17 cover identical vertex sets; they differ only in parcel naming / ordering, as documented by the upstream release |
| `yan2023-homotopic-400` | homotopic_correspondence[yeo7] | pass | mean Dice 0.836 for L1..L200 <-> R201..R400 (fsLR32k symmetric vertex correspondence) |
| `yan2023-homotopic-400` | homotopic_correspondence[yeo17] | pass | mean Dice 0.836 for L1..L200 <-> R201..R400 (fsLR32k symmetric vertex correspondence) |
| `yan2023-homotopic-400` | homotopic_correspondence[kong17] | pass | mean Dice 0.836 for L1..L200 <-> R201..R400 (fsLR32k symmetric vertex correspondence) |
| `glasser-hcpmmp1-360` | cifti_axis[fslr32k_dlabel] | pass | tpl-fsLR_atlas-Glasser_den-32k_dseg.dlabel.nii axis 0 is LabelAxis with 361 entries |
| `glasser-hcpmmp1-360` | cifti_mesh[fslr32k_dlabel] | pass | tpl-fsLR_atlas-Glasser_den-32k_dseg.dlabel.nii uses fsLR32k meshes (32492 vertices per hemisphere) |
| `glasser-hcpmmp1-360` | cifti_label_table[fslr32k_dlabel] | pass | tpl-fsLR_atlas-Glasser_den-32k_dseg.dlabel.nii label table covers exactly 0..360 |
| `glasser-hcpmmp1-360` | surface_mesh_density[fslr32k_dlabel] | pass | tpl-fsLR_atlas-Glasser_den-32k_dseg.dlabel.nii: mesh fsLR (fs_LR), density 32k |
| `glasser-hcpmmp1-360` | nifti_integer_labels[mni_dseg] | pass | tpl-MNI152NLin6Asym_atlas-Glasser_res-2_dseg.nii.gz labels are integer valued |
| `glasser-hcpmmp1-360` | nifti_label_set[mni_dseg] | pass | tpl-MNI152NLin6Asym_atlas-Glasser_res-2_dseg.nii.gz contains exactly labels 0..360 |
| `glasser-hcpmmp1-360` | space_status[mni_dseg] | pass | tpl-MNI152NLin6Asym_atlas-Glasser_res-2_dseg.nii.gz: validated_native, measured template MNI152NLin6Asym, direction RAS (neurological (RAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'identical', 'fsl-MNI152-2mm-brain-mask-dil': 'axis0_flip'}, header ok |
| `glasser-hcpmmp1-360` | nifti_integer_labels[project_2mm] | pass | Glasser360_MNI152NLin6Asym_2mm.nii.gz labels are integer valued |
| `glasser-hcpmmp1-360` | nifti_label_set[project_2mm] | pass | Glasser360_MNI152NLin6Asym_2mm.nii.gz contains exactly labels 0..360 |
| `glasser-hcpmmp1-360` | space_status[project_2mm] | pass | Glasser360_MNI152NLin6Asym_2mm.nii.gz: validated_transformed, measured template MNI152NLin6Asym, direction RAS (neurological (RAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'identical', 'fsl-MNI152-2mm-brain-mask-dil': 'axis0_flip'}, header ok |
| `glasser-hcpmmp1-360` | project_derivative_identity | pass | the project *_MNI152NLin6Asym_2mm derivative is voxel-wise identical to the XCP-D res-2 dseg source |
| `glasser-hcpmmp1-360` | surface_mesh_density[reused:lh.HCPMMP1.annot] | pass | lh.HCPMMP1.annot: mesh fsaverage, density 164k |
| `glasser-hcpmmp1-360` | surface_mesh_density[reused:rh.HCPMMP1.annot] | pass | rh.HCPMMP1.annot: mesh fsaverage, density 164k |
| `glasser-hcpmmp1-360` | tsv_rows | pass | atlas-Glasser_dseg.tsv has 360 rows |
| `glasser-hcpmmp1-360` | tsv_vs_dlabel_names | pass | the TSV cifti_label column matches the CIFTI label table |
| `glasser-hcpmmp1-360` | cifti_axis[balsa_native_fslr32k] | pass | Q1-Q6_RelatedParcellation210.CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii axis 0 is LabelAxis with 361 entries |
| `glasser-hcpmmp1-360` | cifti_mesh[balsa_native_fslr32k] | pass | Q1-Q6_RelatedParcellation210.CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii uses fsLR32k meshes (32492 vertices per hemisphere) |
| `glasser-hcpmmp1-360` | surface_mesh_density[balsa_native_fslr32k] | pass | Q1-Q6_RelatedParcellation210.CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii: mesh fsLR (fs_LR), density 32k |
| `glasser-hcpmmp1-360` | balsa_native_rows | pass | Q1-Q6_RelatedParcellation210.CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii has the expected 59412 rows |
| `glasser-hcpmmp1-360` | balsa_native_label_table | pass | Q1-Q6_RelatedParcellation210.CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii label table has the expected 361 entries |
| `glasser-hcpmmp1-360` | balsa_native_labels_used | pass | Q1-Q6_RelatedParcellation210.CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii uses labels 1..360 |
| `glasser-hcpmmp1-360` | balsa_native_table_name | pass | Q1-Q6_RelatedParcellation210.CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii label table is named '#1 dilated' |
| `glasser-hcpmmp1-360` | balsa_native_cortex_rows | pass | Q1-Q6_RelatedParcellation210.CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii cortex rows are 29696 L + 29716 R |
| `glasser-hcpmmp1-360` | balsa_native_vs_xcpd | pass | native BALSA and XCP-D are NOT the same parcellation (naming: XCP-D CIFTI label table): 10 names only in native, 10 only in XCP-D, 0/350 common names with identical vertex sets (Dice mean 0.8868) |
| `glasser-hcpmmp1-360` | balsa_index_map | pass | no index mapping is asserted: the native and XCP-D Glasser files are different parcellation variants |
| `gordon-333` | cifti_axis[fslr32k_dlabel] | pass | tpl-fsLR_atlas-Gordon_den-32k_dseg.dlabel.nii axis 0 is LabelAxis with 334 entries |
| `gordon-333` | cifti_mesh[fslr32k_dlabel] | pass | tpl-fsLR_atlas-Gordon_den-32k_dseg.dlabel.nii uses fsLR32k meshes (32492 vertices per hemisphere) |
| `gordon-333` | cifti_label_table[fslr32k_dlabel] | pass | tpl-fsLR_atlas-Gordon_den-32k_dseg.dlabel.nii label table covers exactly 0..333 |
| `gordon-333` | surface_mesh_density[fslr32k_dlabel] | pass | tpl-fsLR_atlas-Gordon_den-32k_dseg.dlabel.nii: mesh fsLR (fs_LR), density 32k |
| `gordon-333` | nifti_integer_labels[mni_dseg] | pass | tpl-MNI152NLin6Asym_atlas-Gordon_res-2_dseg.nii.gz labels are integer valued |
| `gordon-333` | nifti_label_set[mni_dseg] | pass | tpl-MNI152NLin6Asym_atlas-Gordon_res-2_dseg.nii.gz contains exactly labels 0..333 |
| `gordon-333` | space_status[mni_dseg] | pass | tpl-MNI152NLin6Asym_atlas-Gordon_res-2_dseg.nii.gz: validated_native, measured template MNI152NLin6Asym, direction RAS (neurological (RAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'identical', 'fsl-MNI152-2mm-brain-mask-dil': 'axis0_flip'}, header ok |
| `gordon-333` | nifti_integer_labels[project_2mm] | pass | Gordon333_MNI152NLin6Asym_2mm.nii.gz labels are integer valued |
| `gordon-333` | nifti_label_set[project_2mm] | pass | Gordon333_MNI152NLin6Asym_2mm.nii.gz contains exactly labels 0..333 |
| `gordon-333` | space_status[project_2mm] | pass | Gordon333_MNI152NLin6Asym_2mm.nii.gz: validated_transformed, measured template MNI152NLin6Asym, direction RAS (neurological (RAS)), affine {'templateflow-MNI152NLin6Asym-res02': 'identical', 'fsl-MNI152-2mm-brain-mask-dil': 'axis0_flip'}, header ok |
| `gordon-333` | project_derivative_identity | pass | the project *_MNI152NLin6Asym_2mm derivative is voxel-wise identical to the XCP-D res-2 dseg source |
| `gordon-333` | tsv_rows | pass | atlas-Gordon_dseg.tsv has 333 rows |
| `gordon-333` | tsv_vs_dlabel_names | pass | the TSV cifti_label column matches the CIFTI label table |
| `gordon-333` | cifti_axis[balsa_native_fslr32k] | pass | Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii axis 0 is LabelAxis with 353 entries |
| `gordon-333` | cifti_mesh[balsa_native_fslr32k] | pass | Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii uses fsLR32k meshes (32492 vertices per hemisphere) |
| `gordon-333` | surface_mesh_density[balsa_native_fslr32k] | pass | Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii: mesh fsLR (fs_LR), density 32k |
| `gordon-333` | balsa_native_rows | pass | Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii has the expected 91282 rows |
| `gordon-333` | balsa_native_label_table | pass | Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii label table has the expected 353 entries |
| `gordon-333` | balsa_native_labels_used | pass | Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii uses labels 0..352 |
| `gordon-333` | balsa_native_table_name | pass | Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii label table is named '333Cort+SubCort' |
| `gordon-333` | balsa_native_cortex_rows | pass | Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii cortex rows are 29696 L + 29716 R |
| `gordon-333` | balsa_native_vs_xcpd | pass | native BALSA and XCP-D describe the same 333 cortical parcels (naming: XCP-D atlas TSV `label` column): identical vertex sets for every name |
| `gordon-333` | balsa_index_map | pass | verified XCP-D index -> BALSA key map written (333 entries) |
| `schaefer2018-200` | orientation_relationship | pass | the official CBIG FSLMNI152 volume (LAS storage) and the project MNI152NLin6Asym derivative (RAS storage) hold the same world-space parcellation: the arrays are identical after an x-axis flip, so a naive array comparison fails |
| `schaefer2018-400` | orientation_relationship | pass | the official CBIG FSLMNI152 volume (LAS storage) and the project MNI152NLin6Asym derivative (RAS storage) hold the same world-space parcellation: the arrays are identical after an x-axis flip, so a naive array comparison fails |
| `_quarantine` | quarantine_status[longevity-schaefer200] | pass | against the original declaration (MNI152NLin2009cAsym): requires_transform - declared template MNI152NLin2009cAsym but measured ['MNI152 (FSL MNI152, 6th generation = MNI152NLin6Asym)', 'MNI152NLin6Asym'] |
| `_quarantine` | quarantine_prepared_status[longevity-schaefer200] | pass | under its prepared name the derivative is validated_native on MNI152NLin6Asym (LAS) |
| `_quarantine` | quarantine_integrity[longevity-schaefer200] | pass | prepared derivative sha256 matches its manifest |
| `_quarantine` | quarantine_copy[longevity-schaefer200] | pass | the prepared derivative is a byte-exact copy of the live source (rename/relocate only) |
