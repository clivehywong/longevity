# Sources, licences and provenance

## Pinned source

| item | value |
|---|---|
| repository | `https://github.com/DiedrichsenLab/cerebellar_atlases` |
| pinned commit | `6857dfa732de6dd60c94da2f84d0b15ccf316618` |
| commit message | "Version 1.2 released under more permissive licence (CC BY)" |
| commit date | 2026-09-12 |
| raw base | `https://raw.githubusercontent.com/DiedrichsenLab/cerebellar_atlases/6857dfa732de6dd60c94da2f84d0b15ccf316618/` |
| files fetched | 88 (all recorded in `atlases/cerebellum/_fetch/fetch_manifest.json` with URL, size and SHA-256) |
| files deliberately not fetched | `atlases/cerebellum/_fetch/skipped.json` |

Every downloaded file is stored **byte-identical** to the upstream file; the pack
never rewrites, resamples or re-grids an official asset. Derived artefacts are
written under different names (`labels_from_official_lut.tsv`, `validation.json`,
`qc/*.png`, `manifest.json`, `checksums.sha256`).

The GitHub API reports **no licence file** in the repository tree at this commit
(`license: null`); the root contains `README.md`, `CITATION.cff`,
`package_description.json`, `.datalad/config`, `.gitattributes`, `.gitignore`,
`.noannex`. Several `atlas_description.json` files say "See LICENSE file", which
does not exist upstream at this commit. The licence statements below are therefore
quoted from the README, from `tpl-SUIT/LICENSE`, and from the upstream authors'
own releases.

## Collection-level licence

`README.md` at the pinned commit:

> "The atlas collection was curated by the Diedrichsenlab. If not otherwise noted
> in the contributing paper, the atlases are distributed under a Creative Commons
> CC BY (Attribution) license."

The immediately preceding commit (`1b62fdc`, 2025-10-26) said **CC BY-ND**
("Attribution - No derivatives"). The change to CC BY is the whole point of the
pinned v1.2 commit. Anything packaged against the older terms - notably the
XCP-D / AtlasPack 4S metadata - still carries the older, more restrictive text.

`CITATION.cff`: "A collection of Atlasses for the human cerebellum", version 1.2,
released 2026-09-12, authors Diedrichsen, Zhi, Nettekoven.

## Per-atlas licence position

| atlas | upstream statement | position |
|---|---|---|
| Nettekoven 2024 | collection README: CC BY | CC BY, attribute Nettekoven et al. 2024 (Nat Commun) |
| King 2019 MDTB | collection README: CC BY | CC BY upstream; **see the 4S conflict below** |
| Buckner 2011 | collection README: CC BY | CC BY, attribute Buckner et al. 2011 (J Neurophysiol) |
| Ji 2019 / CAB-NP | collection README: CC BY "if not otherwise noted in the contributing paper" | **non-commercial caveat, see below** |
| Diedrichsen 2009 | collection README: CC BY | CC BY, attribute Diedrichsen et al. 2009 and 2011 |
| Xue 2021 | collection README: CC BY | metadata only; nothing downloaded |
| SUIT template and files in `tpl-SUIT/` | `tpl-SUIT/LICENSE` | **CC BY-NC 3.0 Unported** (non-commercial) |

### SUIT template licence (quoted)

`tpl-SUIT/LICENSE`, Copyright (C) 2006-2023 Diedrichsenlab, Western University:

> "The SUIT template, associated files and atlases are distributed under a
> Creative Commons Attribution-NonCommercial 3.0 Unported License, meaning that it
> can be freely used for non-commercial purposes, as long as proper attribution in
> form of acknowledgments and links (for online use) or citations (in publications)
> are given."

This is a **non-commercial** licence and it is stricter than the collection-level
CC BY statement. It applies at least to `tpl-SUIT_T1w.nii`, the SUIT flat map and
the SUIT-space atlas files. Recorded, not resolved: if the study needs commercial
use or redistribution of SUIT-space assets, that has to be cleared with the
Diedrichsen lab.

### Ji 2019 / CAB-NP licence (quoted)

The CAB-NP release that `atl-Ji10` derives from
(`https://github.com/ColeLab/ColeAnticevicNetPartition`, Zenodo
`10.5281/zenodo.1455791`) ships this licence:

> "The Software is distributed 'AS IS' under this License solely for
> non-commercial use ..."
> "No part of the Software may be reproduced, modified, transmitted or
> transferred in any form or by any means, electronic or mechanical, without the
> express permission of the University."
> "You are not permitted under this License to use this Software commercially."

Consequences recorded for this pack:

* `ji2019-cabnp10/` is **optional network-sensitivity material only**;
* the Diedrichsen collection's blanket CC BY statement does not obviously cover a
  map whose upstream licence forbids reproduction and modification without
  permission - this is an **unresolved licence question**, not something this
  preparation can settle;
* no commercial use, no redistribution without clearing it with Rutgers/Yale.

### 4S / King 2019 MDTB licence conflict (recorded)

`atlases/xcpd_atlases/atlas-4S256Parcels_description.json` (XCP-D / AtlasPack
metadata, in the project) states for the Cerebellum source atlas:

> "License": "Creative Commons license CC BY-ND (Attribution - No derivatives)"

while the upstream collection at the pinned commit states CC BY. Both statements
are on record. Practically: using the 4S labels **as distributed** is the
lowest-burden path; producing and redistributing derivatives of the MDTB
component may be restricted by the older CC BY-ND wording that the 4S packaging
was built against. This is a licence question for the study, not a technical one.

## Independent sources consulted for metadata only

| purpose | source |
|---|---|
| Nettekoven domain names (motor / action / multi-demand / social-linguistic-spatial) and the three-level hierarchy | Nettekoven et al. 2024, *Nature Communications*, open access, `https://www.nature.com/articles/s41467-024-52371-w` |
| Yeo 2011 colour scheme used to identify Buckner7 network indices | official `Yeo2011_7Networks_ColorLUT.txt` and dataset README held in the project at `atlases/yeo_2011/` |
| CAB-NP licence text | `https://raw.githubusercontent.com/ColeLab/ColeAnticevicNetPartition/master/LICENSE` |
| TemplateFlow reference grids | local TemplateFlow cache (`~/.cache/templateflow`), read-only |

## What was read from the project, read-only

* `atlases/cerebellar_atlases/Nettekoven_2024/` - reused after byte-identity check
* `atlases/buckner_cerebellum/` - reuse-validity checks
* `atlases/xcpd_atlases/`, `atlases/tian/` - 4S / Longevity442 cross-checks
* `atlases/yeo_2011/` - colour identity check
* `derivatives/preprocessing/qsirecon/atlases/` and its `dataset_description.json` -
  QSIRecon target grid and version facts
* `neuconn_app/config/longevity_config.yaml` - declared QSIPrep/QSIRecon versions

No project file was modified.
