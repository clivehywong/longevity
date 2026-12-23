# Seed-catalog test fixtures

`neuconn_app/utils/seed_catalog.py` discovers seeds by reading the **column
header** of every `*_atlas-<id>_stat-mean_timeseries.tsv` file under
`<bids_root>/derivatives/preprocessing/xcpd/<pipeline>/**/func/`.

The unit tests for that behaviour used to point at whatever XCP-D outputs
happened to exist in the developer's checkout. On any other machine the
catalog came back empty, so 16 tests in `tests/test_seed_catalog.py` failed for
an environmental reason rather than a code reason.

This page describes the hermetic replacement, the opt-in real-data coverage
that keeps the original expectations, and the limits of both.

## Where each suite runs

| Suite | Runs in CI | Data |
|---|---|---|
| `tests/test_seed_catalog.py` (hermetic) | **yes** — it is listed in the *A3 static tests* step of `.github/workflows/playwright.yml` | synthetic XCP-D tree built by `tests/seed_catalog_fixtures.py`; no packs, no HPC, no real data |
| `tests/test_seed_catalog_real_data_integration.py` | **no** — deliberately absent from every CI step | a real project's XCP-D outputs, opt-in only |

The hermetic suite, the fixture module, the opt-in module and this page are all
listed in the workflow's *Source privacy gate* path list, and
`tests/test_privacy_scan.py` scans the same paths in its own active-lane test,
so the synthetic fixture code cannot grow a real subject label or an absolute
user path unnoticed.

## Hermetic fixture

`tests/seed_catalog_fixtures.py` builds a synthetic project root on demand:

```
<bids_root>/derivatives/preprocessing/xcpd/fc/sub-901/ses-01/func/
    sub-901_ses-01_task-rest_space-MNI152NLin6Asym_atlas-<atlas>_stat-mean_timeseries.tsv
    sub-901_ses-01_task-rest_space-MNI152NLin6Asym_atlas-<atlas>_stat-mean_timeseries.json
    sub-901_ses-01_task-rest_space-MNI152NLin6Asym_atlas-<atlas>_stat-alff_bold.tsv
```

* file names, BIDS entities and the JSON sidecar are the ones XCP-D writes;
* `sub-901` is outside the audited real subject ranges, so the fixture can never
  be mistaken for study data;
* the tables are compact: one header line plus three numeric rows. The catalog
  only ever reads the header, so more rows would prove nothing;
* the `stat-alff_bold` tables are decoys in a different stat slot — real XCP-D
  runs write them and the catalog must keep ignoring them.

### Label vocabularies

The parcel labels are generated from compact tables that reconstruct the real
atlas label vocabularies, so the fixture carries the real parcel counts and the
real label shapes:

| Atlas | Parcels | Label shapes the fixture reproduces |
|---|---|---|
| `4S256Parcels` | 256 | `LH_Vis_1`, region-tagged `LH_Cont_Par_1`, dash-style `LH-Pu`, `LH_Hippocampus`, `Cerebellar_Region1` |
| `4S456Parcels` | 456 | same shapes, Schaefer-400 cortical block |
| `Glasser` | 360 | `Right_V1` / `Left_V1` (HCP-MMP1 area names) |
| `Gordon` | 333 | `L_Default_1`, including the parcels literally named `L_None_*` |
| `Tian` | 50 | `HIP-head-m-rh`, `THA-VPm-rh`, … (Tian 3T Scale III) |

Provenance is nomenclature only — no imaging data and no prepared atlas pack is
read at test time:

* 4S family — Schaefer 2018 cortical parcels plus the 56 non-cortical 4S
  components, as published in the PennLINC AtlasPack label tables;
* Gordon — Gordon et al. 2016 333-parcel cortical parcellation labels;
* Glasser — HCP-MMP1 (Glasser et al. 2016) 360 cortical area names;
* Tian — Tian et al. 2020 subcortical atlas, 3T Scale III, which is the label
  set the project's XCP-D `atlas-Tian` outputs carry.

At authoring time (2026-12-23) the generated label lists were compared with the
headers of the real XCP-D `stat-mean_timeseries` tables in this project: all five
atlases matched byte-for-byte, in the same column order. That comparison was a
one-off check, not a test — the fixture itself has no dependency on real
outputs.

### What the hermetic tests prove

* probe-directory discovery through the XCP-D glob, including that JSON
  sidecars and other stat slots are not ingested;
* column-order `parcel_index` assignment and `atlas-<id>_parcel-<label>` seed
  IDs, and that IDs stay unique across atlases;
* parcel counts per atlas;
* every branch of `_infer_network`: plain `LH_Vis_1`, region-tagged
  `LH_Cont_Par_1`, `<Struct>_Region<n>`, dash-style and two-segment
  subcortical labels (no network), Gordon `L_<Network>_<n>` including the
  `None` token, Tian first-dash-segment networks, and Glasser (no network);
* source / atlas / network / query filters, including the case-insensitive
  query;
* `group_by_network` ordering and the `unknown` bucket for labels without a
  network;
* graceful degradation for a missing project root and for a project without
  XCP-D outputs;
* the fixture is a faithful XCP-D tree: the independent reader
  `utils.xcpd_outputs.XcpdDiscovery` sees the same five atlases and the same
  labels.

### What the hermetic tests do **not** prove

* that a real XCP-D run writes exactly these files, spaces or atlas IDs — only
  the opt-in test below can show that;
* that the real project still uses the same atlas versions, parcel counts or
  label vocabularies;
* anything about atlas **volumes, grids or affines**: the catalog never opens a
  NIfTI, it only reads TSV headers, so no synthetic volume is written;
* that discovery is space-aware. `SeedCatalog._find_probe_tsv_dir` globs
  `**/func/*_atlas-*_stat-mean_timeseries.tsv` and never looks at the `space-`
  entity, so a second space in the same tree would be ingested as extra atlases.
  The fixture deliberately writes a single space, as XCP-D does;
* the `XcpdDiscovery` branch inside `_find_probe_tsv_dir` — it calls
  `XcpdDiscovery(...).find_timeseries_dir(...)`, a method that does not exist on
  the class in `main`, so the call always falls through to the glob. The
  fixture therefore exercises the glob path, which is the only path that can
  succeed today;
* multi-subject ordering: the fixture writes one probe subject/session, so the
  "first sorted hit wins" rule for several subjects is not covered.

## Opt-in real-data integration

`tests/test_seed_catalog_real_data_integration.py` keeps the original real-data
expectations (atlas discovery, exact parcel counts, network inference, seed IDs
and seed source, sorted `list_networks`, filters) against a real project's
XCP-D outputs. The exact parcel counts are imported from
`tests/seed_catalog_fixtures.py`, so the hermetic and the real-data suites
cannot drift apart; Tian stays a lower bound because the real label set depends
on which Tian scale the project's XCP-D run used.

This module is **not** in any CI step — it stays opt-in only.

```bash
cd <repo root>
NEUCONN_TEST_REAL_DATA_ROOT=/path/to/project \
NEUCONN_TEST_REAL_XCPD_PIPELINE=fc \
python -m pytest tests/test_seed_catalog_real_data_integration.py -q
```

| Variable | Meaning |
|---|---|
| `NEUCONN_TEST_REAL_DATA_ROOT` | Project root containing `derivatives/preprocessing/xcpd/<pipeline>/`. Same opt-in gate as `tests/ingest/conftest.py`. |
| `NEUCONN_TEST_REAL_XCPD_PIPELINE` | XCP-D pipeline directory to read (default `fc`). |

Behaviour:

* **env var absent** → the three tests skip, and nothing else in the suite does.
  This is the only place in the seed-catalog suite where a skip is allowed;
* **env var set** → the tests must pass. A root that is not a directory, or a
  project without XCP-D atlas timeseries tables, is a failure, not a skip, so
  opting in can never silently drop the coverage.

The real-data tests are marked `integration`; they are collected by the normal
unit run and show up as skips when the opt-in is absent.
