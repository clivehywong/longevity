# Blockers — cortical selection pack

Recorded on 2026-12-19; the two BALSA blockers were **resolved later the same
day** by an authenticated download. Both original blockers were verified by
direct HTTP probes, not inferred.

---

## B1 — Glasser / HCP-MMP1: original native fsLR32k dense label

**Asset:** the original HCP/BALSA
`Q1-Q6_RelatedParcellation210.CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii`.

**Status: RESOLVED — native artifact staged.**

Original blocker, verified by probe:

```
$ curl -sSI https://balsa.wustl.edu/file/download/3VLx
HTTP/2 302
location: http://balsa.wustl.edu/login/auth?reqURL=/file/download/3VLx

$ curl -sSI https://balsa.wustl.edu/file/download/Brp5
HTTP/2 302
location: http://balsa.wustl.edu/login/auth?reqURL=/file/download/Brp5
```

Resolution: an authenticated BALSA download of study **RVVG** (Glasser et al.
2016, *A multi-modal parcellation of human cerebral cortex*), extracted as a
single named archive entry from
`$BALSA_DOWNLOADS/Glasser_et_al_2016_HCP_MMP1.0_v6_RVVG.zip`.

| | |
|---|---|
| Staged path | `atlases/cortical/glasser-hcpmmp1-360/source/balsa-fslr32k/Q1-Q6_RelatedParcellation210.CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii` |
| Archive sha256 | `06dabfff3afef2596595a2dcb5a1d6d8046182b4d64766259b303d5cfed176a9` |
| Archive entry CRC32 | `4d520808` (verified after extraction) |
| Staged sha256 | `52841628e64ce49d6c1b6c4389655c60b754cd9633e7b77f5d72951a009a016f` |
| Rows / label table | 59412 / 361 (labels used 1..360, no 0) |
| Label table name | `#1 dilated` |
| Structures | CORTEX_LEFT 29696 + CORTEX_RIGHT 29716, fsLR32k (32492/hemi), cortex-only |

Terms to record: HCP Open Access Data Use Terms
(<https://www.humanconnectome.org/study/hcp-young-adult/document/hcp-open-access-data-use-terms>)
and BALSA terms (<https://balsa.wustl.edu/terms/submission>).

### Open issue — it is NOT the same parcellation as the XCP-D redistribution

The native file is the **CorticalAreasAndSubRegions_dil** variant (areas plus
M1S1 sensorimotor subregions). The XCP-D redistribution
(`tpl-fsLR_atlas-Glasser_den-32k_dseg.dlabel.nii`, label table `INDEXMAX`) is a
**different variant**. Measured, not assumed:

| | native BALSA | XCP-D |
|---|---|---|
| Rows | 59412 | 59412 |
| Label table entries | 361 | 361 |
| Cortical vertex union | 29759 | 29759 (identical) |
| Label-table name | `#1 dilated` | `INDEXMAX` |
| Names only in this file | 10 (`L/R_M1S1{Face,LowerExtremity,Ocular,Trunk,UpperExtremity}_ROI`) | 10 (`L/R_{1,2,3a,3b,4}_ROI`) |
| Common names | 350 | 350 |
| Common names with identical vertex sets | **0** | **0** |
| Per-name Dice | mean 0.8868, median 0.8967, min 0.6957, max 0.9796 | — |
| Keys carrying the same name | 15 of 361 | — |

**Both files are preserved. No index mapping is asserted between them**, and
no `balsa-index-map.json` is written for Glasser.

---

## B2 — Gordon 333: official fsLR32k dense label

**Asset:** `Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii`.

**Status: RESOLVED — native artifact staged, and the index map is verified.**

Original blocker, verified by probe:

```
$ curl -sSI https://balsa.wustl.edu/file/download/JX5V
HTTP/2 302
location: http://balsa.wustl.edu/login/auth?reqURL=/file/download/JX5V
```

Resolution: authenticated BALSA download, extracted as a single named archive
entry from `$BALSA_DOWNLOADS/BALSA_2016_lL_WG33.zip`.

| | |
|---|---|
| Staged path | `atlases/cortical/gordon-333/source/balsa-fslr32k/Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii` |
| Archive sha256 | `24793f654eaa9beb29096a7aaf842b122b22425123708e18a85e768eb01ef8e3` |
| Archive entry CRC32 | `0b3a6e49` (verified after extraction) |
| Staged sha256 | `55510d5243ab127ea64e400f201b658205e7e8240b3a0b88c49030d88b25690e` |
| Rows / label table | 91282 / 353 (labels used 0..352) |
| Label table name | `333Cort+SubCort` |
| Structures | CORTEX_LEFT 29696 + CORTEX_RIGHT 29716 (fsLR32k) **plus 19 subcortical/cerebellar volume structures** — a grayordinate file |

### Verified index mapping — the previously unresolved item

The XCP-D CIFTI label table uses `Parcel_N` names, which share nothing with the
native names. The correspondence comes from the XCP-D **TSV `label` column**:

* the XCP-D TSV `label` name set **equals** the native cortical label-table
  name set (333 names, both unique);
* **every one of the 333 names has an identical fsLR32k vertex set** in both
  files (Dice 1.0000 for all).

The verified map is written to
`atlases/cortical/gordon-333/labels/balsa-index-map.json` (333 entries,
`status: verified`). Example: XCP-D index **1** (`Parcel_1`, name
`L_Default_1`) ↔ native BALSA key **48**.

This independently confirms the third-party LNCD mapping table
(<https://lncd.pitt.edu/wiki/doku.php?id=tools%3Agordonatlas>), which was
previously unverified.

**Caveats recorded in the map file:**

* Index equivalence must not be assumed — XCP-D index 1 is BALSA key 48.
* The map is a permutation; exactly **one** entry is a coincidental identity
  (`xcpd_index 189 == balsa_key 189`, `R_DorsalAttn_20`).
* The native file's 19 subcortical/cerebellar labels (keys 334..352) have no
  XCP-D counterpart.

**Gordon333Ext (QSIRecon) is still a different asset:** QSIRecon documents it
as "Gordon et al., extended with subcortical parcels", built by PennLINC in
`PennLINC/qsiprep-atlas` from the cortex-only Gordon333 volume plus the merged
subcortical atlas, in `MNI152NLin2009cAsym` 1 mm LPS+. It is not the native
BALSA artifact and is not staged.

---

## Not blocked

| Asset | Source | Notes |
|---|---|---|
| Schaefer 200/400 official fsLR32k dlabel + dscalar | CBIG tag `v0.33.1-Schaefer2018_add_centroids` | public raw, MIT |
| Schaefer 200/400 official fsaverage `.annot` | same | public raw, MIT |
| Schaefer 200/400 official MNI 2 mm | same | public raw, MIT |
| Yan2023 400 official fsLR32k dlabel + dscalar | CBIG tag `v0.29.5-Yan2023-add-centroids` | public raw, MIT |
| Yan2023 400 official fsaverage `.annot` | same | public raw, MIT |
| Yan2023 400 official MNI 2 mm | same | public raw, MIT |
| Glasser / Gordon MNI `res-2` `dseg` | live checkout (XCP-D 26.0.2) | reused read-only |
| Glasser / Gordon native fsLR32k dlabel | authenticated BALSA download | staged + validated |

## Still blocked

None. Both original BALSA blockers are resolved.

---

## Deliberately not downloaded (see `non-core-comparison.md`)

CAB-NP, Brainnetome 246, Kong MS-HBM (2019 / 2022), Yeo 2011, DiFuMo.
