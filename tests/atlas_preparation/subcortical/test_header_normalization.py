"""Header-normalization quarantine and consistency test.

Proves two things for every normalized derivative in this pack:

1. **Old-header quarantine** - the source volume was not modified, still has the
   ambiguous header that made it `blocked`, and is still classified `blocked`.
2. **New-header consistency** - the derivative has qform_code == sform_code == 4
   with qform == sform, its affine is exactly the source sform affine, geometry
   (shape / axis order / voxel sizes / dtype) is unchanged, the voxel bytes are
   identical, the label set and per-label voxel counts are identical, and its
   canonical grid equals the trusted reference geometry recorded in
   `normalized-validation.json`.

The test is hermetic: it needs only nibabel + numpy and the files already in the
pack (the trusted reference geometry is embedded in the validation report, so no
external template download is required).

Run:
    python -m pytest tests/atlas_preparation/subcortical/ -q
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest

HERE = Path(__file__).resolve().parent      # tests/atlas_preparation/subcortical
ROOT = HERE.parents[2]                      # repo root
DOCS = ROOT / "docs/developer/atlas-preparation/subcortical"
assert (ROOT / "atlases" / "subcortical").is_dir(), f"unexpected repo root: {ROOT}"
assert DOCS.is_dir(), f"pack documentation directory not found: {DOCS}"
TOL = 1e-6
XFORM_CODE = 4

MANIFEST = json.loads((DOCS / "header-normalization-manifest.json").read_text())
REPORT = json.loads((DOCS / "normalized-validation.json").read_text())
GRID = json.loads((DOCS / "grid-validation.json").read_text())

DERIVATIVES = [d for d in REPORT["derivatives"]]
assert DERIVATIVES, "no derivatives recorded"
SOURCES = {d["source"]: d for d in DERIVATIVES}
GRID_BY_PATH = {f["path"]: f for f in GRID["files"]}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def data_of(img):
    d = np.asanyarray(img.dataobj)
    if d.ndim == 4 and d.shape[3] == 1:
        d = d[..., 0]
    return d


def label_counts(d) -> dict[int, int]:
    v, c = np.unique(d, return_counts=True)
    return {int(x): int(y) for x, y in zip(v, c)}


def test_manifest_and_report_agree():
    assert MANIFEST["xform_code_used"] == XFORM_CODE
    assert MANIFEST["n_created"] == len(DERIVATIVES)
    for d in DERIVATIVES:
        rec = next((r for r in MANIFEST["files"] if r.get("derivative") == d["derivative"]), None)
        assert rec is not None, d["derivative"]
        assert rec["status"] == d["status"], "manifest status must match the validation report"
        assert rec["source_sha256"] == d["source_sha256"]


@pytest.mark.parametrize("entry", DERIVATIVES, ids=lambda e: Path(e["derivative"]).name)
def test_old_header_is_quarantined(entry):
    """The source must be untouched and must still be ambiguous/blocked."""
    src = ROOT / entry["source"]
    assert src.exists(), "source file disappeared"
    assert sha256(src) == entry["source_sha256"], "source file was modified"

    hdr = nib.load(str(src)).header
    q, s = int(hdr["qform_code"]), int(hdr["sform_code"])
    ambiguous = (q != s) or not np.allclose(hdr.get_qform(), hdr.get_sform(), atol=TOL)
    assert ambiguous, "source header is no longer ambiguous - was it overwritten?"

    grid_entry = GRID_BY_PATH.get(entry["source"])
    assert grid_entry is not None, "source missing from grid-validation.json"
    assert grid_entry["classification"] == "blocked", (
        "original must remain blocked / provenance-only")
    assert grid_entry["header_severity"] == "ambiguous"


@pytest.mark.parametrize("entry", DERIVATIVES, ids=lambda e: Path(e["derivative"]).name)
def test_new_header_is_consistent(entry):
    src_img = nib.load(str(ROOT / entry["source"]))
    der_path = ROOT / entry["derivative"]
    der_img = nib.load(str(der_path))
    der_hdr = der_img.header

    # header codes and qform/sform agreement
    assert int(der_hdr["qform_code"]) == XFORM_CODE
    assert int(der_hdr["sform_code"]) == XFORM_CODE
    assert np.allclose(der_hdr.get_qform(), der_hdr.get_sform(), atol=TOL)

    # affine is exactly the validated source sform
    assert np.allclose(der_img.affine, src_img.header.get_sform(), atol=TOL)

    # geometry unchanged
    assert der_img.shape == src_img.shape
    assert nib.aff2axcodes(der_img.affine) == nib.aff2axcodes(src_img.affine)
    assert [round(float(z), 6) for z in der_hdr.get_zooms()[:3]] == \
           [round(float(z), 6) for z in src_img.header.get_zooms()[:3]]
    assert str(der_img.get_data_dtype()) == str(src_img.get_data_dtype())

    # voxel bytes and labels unchanged
    src_data, der_data = data_of(src_img), data_of(der_img)
    assert src_data.dtype == der_data.dtype
    assert src_data.shape == der_data.shape
    assert src_data.tobytes() == der_data.tobytes(), "voxel bytes changed"
    assert label_counts(src_data) == label_counts(der_data), "labels changed"

    # grid equals the trusted reference geometry recorded in the report
    ref = entry["checks"]["G_grid"]["trusted_reference"]
    assert ref is not None
    ref_geom = REPORT["trusted_references"][ref]
    canon = nib.as_closest_canonical(der_img)
    assert [int(x) for x in canon.shape[:3]] == ref_geom["canonical_shape"]
    assert np.allclose(canon.affine, np.array(ref_geom["canonical_affine"]), atol=1e-4)


@pytest.mark.parametrize("entry", DERIVATIVES, ids=lambda e: Path(e["derivative"]).name)
def test_derivative_is_not_the_source_and_not_qsirecon_ready(entry):
    src = (ROOT / entry["source"]).resolve()
    der = (ROOT / entry["derivative"]).resolve()
    assert src != der, "derivative overwrote the source path"
    assert der.exists()
    assert entry["qsirecon_ready"] is False, (
        "header normalization does not make a file QSIRecon-ready")
    grid_entry = GRID_BY_PATH.get(entry["derivative"])
    assert grid_entry is not None
    assert grid_entry["qsirecon_ready"] is False
    assert grid_entry["classification"] == "validated_transformed"
    assert grid_entry.get("derived_from") == entry["source"]


def test_every_blocked_volume_has_a_normalized_derivative():
    """No blocked volume is left without a derivative (except the provenance copy)."""
    blocked = {f["path"] for f in GRID["files"] if f["classification"] == "blocked"}
    covered = set(SOURCES)
    uncovered = sorted(blocked - covered)
    assert not uncovered, f"blocked volumes without a normalized derivative: {uncovered}"


def test_live_checkout_is_not_referenced_as_a_write_target():
    """No derivative path may point into the live checkout."""
    for d in DERIVATIVES:
        assert "/home/clivewong/proj/longevity" not in d["derivative"]
        assert str(ROOT) in str((ROOT / d["derivative"]).resolve())
