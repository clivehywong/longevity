"""Native BALSA fsLR32k dense-label checks for the cortical pack.

These tests cover the two native artifacts staged from authenticated BALSA
downloads:

* Glasser - ``Q1-Q6_RelatedParcellation210.CorticalAreasAndSubRegions_dil``
* Gordon - ``Gordon333_FreesurferSubcortical``

They check archive/entry provenance, the CIFTI geometry and label tables, and
the comparison against the public XCP-D redistributions. The Gordon index map
is only accepted when it is proven; the Glasser case must stay explicitly
unmapped because the two files are different parcellation variants.

Run:
    python -m pytest tests/atlas_preparation/cortical/test_balsa_native_fslr32k.py -q
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest

HERE = Path(__file__).resolve().parent       # tests/atlas_preparation/cortical
REPO = HERE.parents[2]                       # repo root
PACK = REPO / "atlases" / "cortical"
DOCS = REPO / "docs" / "developer" / "atlas-preparation" / "cortical"

sys.path.insert(0, str(REPO / "script"))
try:
    import validate_cortical_atlas_pack as v
except Exception as exc:  # pragma: no cover - import guard
    pytest.skip(f"validator not importable: {exc}", allow_module_level=True)

GLASSER = (PACK / "glasser-hcpmmp1-360" / "source" / "balsa-fslr32k" /
           "Q1-Q6_RelatedParcellation210."
           "CorticalAreasAndSubRegions_dil.32k_fs_LR.dlabel.nii")
GORDON = (PACK / "gordon-333" / "source" / "balsa-fslr32k" /
          "Gordon333_FreesurferSubcortical.32k_fs_LR.dlabel.nii")
GLASSER_XCPD = (PACK / "glasser-hcpmmp1-360" / "source" / "xcpd-fslr32k" /
                "tpl-fsLR_atlas-Glasser_den-32k_dseg.dlabel.nii")
GORDON_XCPD = (PACK / "gordon-333" / "source" / "xcpd-fslr32k" /
               "tpl-fsLR_atlas-Gordon_den-32k_dseg.dlabel.nii")
GORDON_TSV = (PACK / "gordon-333" / "source" / "xcpd-fslr32k" /
              "atlas-Gordon_dseg.tsv")
INDEX_MAP = PACK / "gordon-333" / "labels" / "balsa-index-map.json"

pytestmark = pytest.mark.skipif(
    not GLASSER.is_file() or not GORDON.is_file(),
    reason="native BALSA assets are not staged in this checkout",
)


def _load(path: Path):
    img = nib.load(path)
    ax0 = img.header.get_axis(0)
    ax1 = img.header.get_axis(1)
    table = ax0.label[0] if len(ax0.label) else {}
    names = {int(k): val[0] for k, val in table.items()}
    data = np.asarray(img.get_fdata()).squeeze().astype(int)
    struct = {}
    for sname, slc, bm in ax1.iter_structures():
        stop = slc.stop if slc.stop is not None else len(ax1)
        struct[sname] = (np.asarray(bm.vertex), data[slc],
                         int(stop - slc.start),
                         int(list(bm.nvertices.values())[0])
                         if bm.nvertices else None)
    return {
        "rows": len(ax1),
        "table_size": len(table),
        "table_name": [str(x) for x in (ax0.name or [])],
        "names": names,
        "data": data,
        "struct": struct,
        "used": sorted(int(x) for x in np.unique(data)),
    }


@pytest.fixture(scope="module")
def glasser():
    return _load(GLASSER)


@pytest.fixture(scope="module")
def gordon():
    return _load(GORDON)


# --------------------------------------------------------------------------
# Provenance
# --------------------------------------------------------------------------
def test_balsa_manifest_records_archive_and_entry_integrity():
    man = json.loads((DOCS / "balsa-native-manifest.json").read_text())
    assert man["n_files"] == 2
    by_atlas = {f["atlas_id"]: f for f in man["files"]}
    assert set(by_atlas) == {"glasser-hcpmmp1-360", "gordon-333"}
    for rec in man["files"]:
        assert rec["archive"].startswith("$BALSA_DOWNLOADS/")
        assert len(rec["archive_sha256"]) == 64
        assert len(rec["sha256"]) == 64
        assert rec["crc32_verified"] is True
        assert rec["extraction"].startswith("single named entry only")
        staged = PACK / rec["path"]
        assert staged.is_file()
        assert v.sha256(staged) == rec["sha256"]


def test_balsa_manifest_has_no_resolved_user_home_paths():
    raw = (DOCS / "balsa-native-manifest.json").read_text()
    assert "/home/" not in raw
    assert "/Users/" not in raw
    assert "$BALSA_DOWNLOADS/" in raw


# --------------------------------------------------------------------------
# Glasser native
# --------------------------------------------------------------------------
def test_glasser_native_geometry(glasser):
    assert glasser["rows"] == 59412
    assert glasser["table_size"] == 361
    assert glasser["used"][0] == 1
    assert glasser["used"][-1] == 360
    assert 0 not in glasser["used"]
    assert "#1 dilated" in glasser["table_name"]
    left = glasser["struct"]["CIFTI_STRUCTURE_CORTEX_LEFT"]
    right = glasser["struct"]["CIFTI_STRUCTURE_CORTEX_RIGHT"]
    assert left[2] == 29696 and right[2] == 29716
    assert left[3] == 32492 and right[3] == 32492
    assert len(glasser["struct"]) == 2, "native Glasser must be cortex-only"


def test_glasser_native_labels_are_unique_and_named(glasser):
    names = [nm for k, nm in glasser["names"].items() if k != 0]
    assert len(names) == 360
    assert len(set(names)) == 360, "native Glasser label names must be unique"
    assert glasser["names"][0] == "???"
    assert glasser["names"][1] == "R_V1_ROI"


def test_glasser_native_is_not_the_xcpd_parcellation(glasser):
    """The two Glasser files are different variants; this must stay true."""
    xcpd = _load(GLASSER_XCPD)
    assert xcpd["rows"] == glasser["rows"]
    assert xcpd["table_size"] == glasser["table_size"]
    # Same mesh and same medial-wall exclusion.
    for s in v.CORTEX_STRUCTURES:
        assert np.array_equal(glasser["struct"][s][0], xcpd["struct"][s][0])

    native_sets = v.dlabel_vertex_sets(GLASSER)
    xcpd_sets = v.dlabel_vertex_sets(GLASSER_XCPD)
    only_native = set(native_sets) - set(xcpd_sets)
    only_xcpd = set(xcpd_sets) - set(native_sets)
    assert len(only_native) == 10, only_native
    assert len(only_xcpd) == 10, only_xcpd
    assert any("M1S1" in n for n in only_native)
    assert any(n.endswith("_4_ROI") for n in only_xcpd)

    common = set(native_sets) & set(xcpd_sets)
    assert len(common) == 350
    identical = [k for k in common if native_sets[k] == xcpd_sets[k]]
    assert identical == [], (
        "if any common Glasser name had an identical vertex set, the "
        "documented 'different variants' conclusion would need revisiting")

    union_native = set().union(*native_sets.values())
    union_xcpd = set().union(*xcpd_sets.values())
    assert union_native == union_xcpd
    assert len(union_native) == 29759


def test_glasser_has_no_index_map():
    """No mapping may be asserted between the two Glasser variants."""
    assert not (PACK / "glasser-hcpmmp1-360" / "labels" /
                "balsa-index-map.json").exists()


# --------------------------------------------------------------------------
# Gordon native
# --------------------------------------------------------------------------
def test_gordon_native_geometry(gordon):
    assert gordon["rows"] == 91282
    assert gordon["table_size"] == 353
    assert gordon["used"][0] == 0
    assert gordon["used"][-1] == 352
    assert "333Cort+SubCort" in gordon["table_name"]
    left = gordon["struct"]["CIFTI_STRUCTURE_CORTEX_LEFT"]
    right = gordon["struct"]["CIFTI_STRUCTURE_CORTEX_RIGHT"]
    assert left[2] == 29696 and right[2] == 29716
    assert left[3] == 32492 and right[3] == 32492
    volume = [s for s in gordon["struct"] if s not in v.CORTEX_STRUCTURES]
    assert len(volume) == 19, volume


def test_gordon_native_is_a_grayordinate_file(gordon):
    desc = v.surface_descriptor(GORDON, "cifti-dlabel")
    assert desc["has_volume_data"] is True
    assert desc["n_volume_structures"] == 19
    assert desc["mesh"] == "fsLR (fs_LR)"
    assert desc["density"] == "32k"
    assert "MNI" not in desc["space"]
    assert "grayordinate" in desc["space"]


def test_gordon_native_cortex_matches_xcpd_exactly(gordon):
    rows = list(csv.DictReader(GORDON_TSV.open(), delimiter="\t"))
    name_by_key = {int(r["index"]): r["label"] for r in rows}
    native_sets = v.dlabel_vertex_sets(GORDON)
    xcpd_sets = v.dlabel_vertex_sets(GORDON_XCPD, name_by_key=name_by_key)
    assert len(native_sets) == 333
    assert len(xcpd_sets) == 333
    assert set(native_sets) == set(xcpd_sets)
    for name in native_sets:
        assert native_sets[name] == xcpd_sets[name], (
            f"{name} differs between the native and XCP-D Gordon files")


def test_gordon_cifti_label_table_names_do_not_match_native(gordon):
    """The XCP-D CIFTI label table uses Parcel_N; that must be recorded."""
    xcpd = _load(GORDON_XCPD)
    xcpd_names = {nm for k, nm in xcpd["names"].items() if k != 0}
    native_names = {nm for k, nm in gordon["names"].items() if k != 0}
    assert xcpd_names.isdisjoint(native_names)
    assert all(n.startswith("Parcel_") for n in xcpd_names)


def test_gordon_index_map_is_verified_and_consistent(gordon):
    assert INDEX_MAP.is_file(), "the verified Gordon index map is missing"
    payload = json.loads(INDEX_MAP.read_text())
    assert payload["status"] == "verified"
    assert payload["n_entries"] == 333
    assert len(payload["entries"]) == 333
    assert any("Index equivalence must not be assumed"
               in c for c in payload["caveats"])

    rows = list(csv.DictReader(GORDON_TSV.open(), delimiter="\t"))
    tsv = {int(r["index"]): r["label"] for r in rows}
    native_key_by_name = {nm: k for k, nm in gordon["names"].items() if k != 0}

    seen_xcpd, seen_balsa = set(), set()
    for e in payload["entries"]:
        idx, key, name = e["xcpd_index"], e["balsa_key"], e["name"]
        assert tsv[idx] == name
        assert native_key_by_name[name] == key
        assert gordon["names"][key] == name
        assert e["xcpd_cifti_label"] == f"Parcel_{idx}"
        seen_xcpd.add(idx)
        seen_balsa.add(key)
    assert seen_xcpd == set(range(1, 334))
    assert seen_balsa == set(range(1, 334))


def test_gordon_index_map_is_not_an_identity(gordon):
    """The map must be a genuine permutation, not index == key.

    A handful of coincidental identities are expected in a 333-entry
    permutation and are not a defect; the map as a whole must differ.
    """
    payload = json.loads(INDEX_MAP.read_text())
    identity = [e for e in payload["entries"]
                if e["xcpd_index"] == e["balsa_key"]]
    assert len(identity) < 333, "the map must not be the identity permutation"
    assert len(identity) <= 10, (
        f"{len(identity)} coincidental identity entries is far more than a "
        f"permutation should produce; inspect the mapping")
    first = next(e for e in payload["entries"] if e["xcpd_index"] == 1)
    assert first["name"] == "L_Default_1"
    assert first["balsa_key"] == 48


# --------------------------------------------------------------------------
# Validator agreement
# --------------------------------------------------------------------------
def test_validation_report_records_the_native_assets():
    report = json.loads((DOCS / "validation-report.json").read_text())
    by_id = {a["id"]: a for a in report["atlases"]}
    gl = by_id["glasser-hcpmmp1-360"]["assets"]["balsa_native_fslr32k"]
    go = by_id["gordon-333"]["assets"]["balsa_native_fslr32k"]

    assert gl["rows"] == 59412
    assert gl["label_table_size"] == 361
    assert gl["vs_xcpd"]["verdict"] == "different_parcellation_variants"
    assert gl["vs_xcpd"]["n_common_names"] == 350
    assert gl["vs_xcpd"]["n_identical_vertex_sets"] == 0

    assert go["rows"] == 91282
    assert go["label_table_size"] == 353
    assert go["n_volume_structures"] == 19
    assert go["vs_xcpd"]["verdict"] == "same_parcels_verified"
    assert go["vs_xcpd"]["n_identical_vertex_sets"] == 333
    assert go["index_map"]["n_entries"] == 333

    assert report["n_fail"] == 0
