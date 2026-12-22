"""Regression checks for the cortical atlas pack's template-space validation.

These tests re-derive the space classification with
``script/validate_cortical_atlas_pack.py`` instead of trusting the generated
report, so a regression in the measurement logic or in the staged assets fails
here.

The pack itself lives under ``atlases/``, which is git-ignored, so every test
skips when the pack is not present (for example in CI).

Run:
    python -m pytest tests/atlas_preparation/cortical/ -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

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

pytestmark = pytest.mark.skipif(
    not (PACK / "_shared" / "references" / "references.json").is_file(),
    reason="cortical atlas pack is not staged in this checkout",
)

# Golden expectations: path relative to the pack root ->
# (status, template, direction, derived_from or None, transform or None).
# These are the facts a regression must not silently change.
GOLDEN = {
    "schaefer2018-200/source/mni/"
    "Schaefer2018_200Parcels_7Networks_order_FSLMNI152_2mm.nii.gz":
        ("validated_native", "MNI152NLin6Asym", "LAS", None, None),
    "schaefer2018-200/source/mni/"
    "Schaefer2018_200Parcels_17Networks_order_FSLMNI152_2mm.nii.gz":
        ("validated_native", "MNI152NLin6Asym", "LAS", None, None),
    "schaefer2018-200/reused/"
    "Schaefer2018_200Parcels_7Networks_order_FSLMNI152_2mm.nii.gz":
        ("validated_native", "MNI152NLin6Asym", "LAS", None, None),
    "schaefer2018-200/reused/"
    "Schaefer2018_200Parcels_7Networks_MNI152NLin6Asym_2mm.nii.gz":
        ("validated_transformed", "MNI152NLin6Asym", "RAS",
         "schaefer2018-200/reused/"
         "Schaefer2018_200Parcels_7Networks_order_FSLMNI152_2mm.nii.gz",
         "x-axis storage flip (LAS -> RAS), voxel-exact"),
    "schaefer2018-400/source/mni/"
    "Schaefer2018_400Parcels_7Networks_order_FSLMNI152_2mm.nii.gz":
        ("validated_native", "MNI152NLin6Asym", "LAS", None, None),
    "schaefer2018-400/source/mni/"
    "Schaefer2018_400Parcels_17Networks_order_FSLMNI152_2mm.nii.gz":
        ("validated_native", "MNI152NLin6Asym", "LAS", None, None),
    "schaefer2018-400/reused/"
    "Schaefer2018_400Parcels_7Networks_order_FSLMNI152_2mm.nii.gz":
        ("validated_native", "MNI152NLin6Asym", "LAS", None, None),
    "schaefer2018-400/reused/"
    "Schaefer2018_400Parcels_7Networks_MNI152NLin6Asym_2mm.nii.gz":
        ("validated_transformed", "MNI152NLin6Asym", "RAS",
         "schaefer2018-400/reused/"
         "Schaefer2018_400Parcels_7Networks_order_FSLMNI152_2mm.nii.gz",
         "x-axis storage flip (LAS -> RAS), voxel-exact"),
    "yan2023-homotopic-400/source/mni/"
    "yeo7_400Parcels_Yeo2011_7Networks_FSLMNI152_2mm.nii.gz":
        ("validated_native", "MNI152NLin6Asym", "LAS", None, None),
    "yan2023-homotopic-400/source/mni/"
    "yeo17_400Parcels_Yeo2011_17Networks_FSLMNI152_2mm.nii.gz":
        ("validated_native", "MNI152NLin6Asym", "LAS", None, None),
    "yan2023-homotopic-400/source/mni/"
    "kong17_400Parcels_Kong2022_17Networks_FSLMNI152_2mm.nii.gz":
        ("validated_native", "MNI152NLin6Asym", "LAS", None, None),
    "glasser-hcpmmp1-360/reused/"
    "tpl-MNI152NLin6Asym_atlas-Glasser_res-2_dseg.nii.gz":
        ("validated_native", "MNI152NLin6Asym", "RAS", None, None),
    "glasser-hcpmmp1-360/reused/Glasser360_MNI152NLin6Asym_2mm.nii.gz":
        ("validated_transformed", "MNI152NLin6Asym", "RAS",
         "glasser-hcpmmp1-360/reused/"
         "tpl-MNI152NLin6Asym_atlas-Glasser_res-2_dseg.nii.gz",
         "identity (squeeze + int16 cast), voxel-exact"),
    "gordon-333/reused/"
    "tpl-MNI152NLin6Asym_atlas-Gordon_res-2_dseg.nii.gz":
        ("validated_native", "MNI152NLin6Asym", "RAS", None, None),
    "gordon-333/reused/Gordon333_MNI152NLin6Asym_2mm.nii.gz":
        ("validated_transformed", "MNI152NLin6Asym", "RAS",
         "gordon-333/reused/"
         "tpl-MNI152NLin6Asym_atlas-Gordon_res-2_dseg.nii.gz",
         "identity (squeeze + int16 cast), voxel-exact"),
}


@pytest.fixture(scope="module")
def refs():
    return v.load_references(PACK)


def test_reference_registry_is_present_and_intact(refs):
    assert refs, "no trusted references registered"
    for ref in refs:
        assert ref["present"], f"{ref['path']} missing"
        assert ref["sha256_matches_registry"], (
            f"{ref['path']} sha256 does not match the registry")


def test_references_discriminate_the_two_mni_templates(refs):
    by_id = {r["id"]: r for r in refs}
    tf6 = by_id.get("templateflow-MNI152NLin6Asym-res02")
    tf9 = by_id.get("templateflow-MNI152NLin2009cAsym-res02")
    assert tf6 and tf9, "both TemplateFlow 2 mm references must be registered"
    assert not v._grid_equal(tf6["measured_geometry"], tf9["measured_geometry"]), (
        "the two templates are indistinguishable by grid; template assignment "
        "would be ambiguous")


def test_templateflow_and_fsl_references_share_one_world_grid(refs):
    by_id = {r["id"]: r for r in refs}
    tf6 = by_id["templateflow-MNI152NLin6Asym-res02"]
    fsl = by_id["fsl-MNI152-2mm-brain-mask-dil"]
    g1, g2 = tf6["measured_geometry"], fsl["measured_geometry"]
    assert v._grid_equal(g1, g2), (
        "the TemplateFlow and FSL references must share a world grid")
    assert g1["direction"] != g2["direction"], (
        "the direction-agnostic comparison is not being exercised")
    relation, axis = v.affine_relation(g1, g2)
    assert relation == f"axis{axis}_flip", (
        f"expected a pure axis flip between the two references, got {relation}")


@pytest.mark.parametrize("rel", sorted(GOLDEN))
def test_pack_nifti_space_status_is_as_expected(refs, rel):
    path = PACK / rel
    assert path.is_file(), f"{rel} is not staged"
    (expected_status, expected_template, expected_direction,
     derived_from, transform) = GOLDEN[rel]
    cls = v.classify_nifti(
        path, refs,
        provenance="derived" if derived_from else "upstream",
        derived_from=(PACK / derived_from) if derived_from else None,
        transform=transform,
    )
    assert cls["status"] in v.STATUSES
    assert cls["status"] == expected_status, (
        f"{rel}: expected {expected_status}, got {cls['status']} "
        f"({cls.get('reason')})")
    assert cls["measured_template"] == expected_template
    assert cls["direction"] == expected_direction
    assert cls["header_quality"] == "ok", (
        f"{rel}: header issues {cls.get('header_issues')}")


@pytest.mark.parametrize("rel", sorted(r for r in GOLDEN if GOLDEN[r][3]))
def test_derived_volumes_are_proven_derivations(rel):
    """The 'transformed' claim must be re-proven voxel-exact, not asserted."""
    import nibabel as nib

    derived_from = GOLDEN[rel][3]
    a = np.asarray(nib.load(PACK / derived_from).dataobj).squeeze().astype(int)
    b = np.asarray(nib.load(PACK / rel).dataobj).squeeze().astype(int)
    identical = bool(np.array_equal(a, b))
    flipped = bool(np.array_equal(a[::-1], b))
    assert identical or flipped, (
        f"{rel} is neither identical to nor an x-flip of {derived_from}; "
        f"the validated_transformed status would be unsupported")
    assert not (identical and flipped), "ambiguous derivation"


def test_every_pack_nifti_is_classified_and_none_is_blocked(refs):
    files = sorted(PACK.rglob("*.nii.gz"))
    assert files, "no NIfTI files staged"
    for p in files:
        if "_shared" in p.parts or "_quarantine" in p.parts:
            continue
        cls = v.classify_nifti(p, refs, provenance="upstream")
        assert cls["status"] in v.STATUSES
        assert cls["status"] not in ("blocked", "requires_transform"), (
            f"{p.relative_to(PACK)} is {cls['status']}: {cls.get('reason')}")


def test_pack_nifti_headers_are_self_consistent(refs):
    for p in sorted(PACK.rglob("*.nii.gz")):
        if "_shared" in p.parts or "_quarantine" in p.parts:
            continue
        geo = v.measure_geometry(p)
        assert geo["sform_code"] > 0, f"{p.name}: sform_code is 0"
        assert geo["qform_code"] > 0, f"{p.name}: qform_code is 0"
        assert geo["sform_equals_qform"], f"{p.name}: sform != qform"
        assert abs(geo["determinant"]) > 1e-8, f"{p.name}: degenerate affine"
        assert not geo["is_oblique"], f"{p.name}: oblique affine"


def test_surface_assets_record_mesh_and_density_and_are_not_mni():
    checked = 0
    for p in sorted(PACK.rglob("*")):
        if not p.is_file() or not v.is_surface(p):
            continue
        if p.name.endswith(".dlabel.nii"):
            kind = "cifti-dlabel"
        elif p.name.endswith(".dscalar.nii"):
            kind = "cifti-dscalar"
        elif p.name.endswith(".annot"):
            kind = "freesurfer-annot"
        else:
            continue
        desc = v.surface_descriptor(p, kind)
        assert desc["is_volume"] is False
        assert "MNI" not in desc["space"], (
            f"{p.name} is a surface asset but its space says {desc['space']!r}")
        assert desc["mesh"] and desc["mesh"] != "unknown"
        assert desc["density"] and desc["density"] != "unknown"
        checked += 1
    assert checked >= 20, f"expected the pack's surface assets, saw {checked}"


def test_quarantine_entry_is_requires_transform_and_byte_exact(refs):
    qdir = PACK / "_quarantine" / "longevity-schaefer200"
    man = qdir / "manifest.json"
    assert man.is_file(), "the LongevitySchaefer200 quarantine manifest is gone"
    manifest = json.loads(man.read_text())
    prepared = PACK / manifest["prepared_path"]
    assert prepared.is_file()

    original_decl = {
        "declared_token": manifest["declared_template_from_path"],
        "declared_template": manifest["declared_template_from_path"],
        "declaration_specific": True,
        "source": "declaration of the live source path",
    }
    cls_orig = v.classify_nifti(prepared, refs, provenance="upstream",
                                declared_override=original_decl)
    assert cls_orig["status"] == "requires_transform", (
        "the quarantined file must still be requires_transform against its "
        "original declaration")
    assert cls_orig["measured_template"] == "MNI152NLin6Asym"
    assert cls_orig["direction"] == "LAS"

    cls_prepared = v.classify_nifti(prepared, refs, provenance="upstream")
    assert cls_prepared["status"] == "validated_native", (
        "under its prepared name the derivative must validate cleanly")

    assert manifest["prepared_sha256"] == manifest["live_source_sha256"], (
        "the prepared derivative must be a byte-exact copy of the live source")
    assert v.sha256(prepared) == manifest["prepared_sha256"]
    assert manifest["live_source_modified"] is False


def test_declaration_mismatch_is_detected_synthetically(refs, tmp_path):
    """A volume on the NLin6Asym grid declared as 2009cAsym must be flagged."""
    import nibabel as nib

    src = PACK / "_shared" / "tpl-MNI152NLin6Asym_res-02_T1w.nii.gz"
    assert src.is_file()
    img = nib.load(src)
    data = np.asarray(img.dataobj).astype(np.int16)
    # Give the synthetic file a plausible label-like content but keep the grid.
    fake = nib.Nifti1Image(data, img.affine, img.header)
    wrong = tmp_path / "tpl-MNI152NLin2009cAsym" / \
        "tpl-MNI152NLin2009cAsym_atlas-Fake_res-02_dseg.nii.gz"
    wrong.parent.mkdir(parents=True, exist_ok=True)
    nib.save(fake, wrong)

    cls = v.classify_nifti(wrong, refs, provenance="upstream")
    assert cls["status"] == "requires_transform", (
        f"a mis-declared file must be flagged, got {cls['status']}")
    assert cls["measured_template"] == "MNI152NLin6Asym"
    assert cls["declaration_mismatches"]


def test_no_trusted_reference_means_blocked(refs, tmp_path):
    """A volume on an unknown grid must be blocked, not guessed."""
    import nibabel as nib

    aff = np.array([[2.0, 0, 0, -100.0], [0, 2.0, 0, -100.0],
                    [0, 0, 2.0, -100.0], [0, 0, 0, 1.0]])
    img = nib.Nifti1Image(np.zeros((40, 41, 42), dtype=np.int16), aff)
    p = tmp_path / "tpl-MNI152NLin6Asym_unknown_grid.nii.gz"
    nib.save(img, p)
    cls = v.classify_nifti(p, refs, provenance="upstream")
    assert cls["status"] == "blocked"
    assert "no trusted reference" in (cls.get("reason") or "")


def test_validation_report_agrees_with_the_golden_expectations():
    report = DOCS / "validation-report.json"
    assert report.is_file(), "validation report missing"
    payload = json.loads(report.read_text())
    rows = {r["path"]: r for r in payload.get("nifti_space_status", [])}
    for rel, golden in GOLDEN.items():
        status, template, direction = golden[0], golden[1], golden[2]
        assert rel in rows, f"{rel} missing from the report space table"
        row = rows[rel]
        assert row["status"] == status
        assert row["measured_template"] == template
        assert row["direction"] == direction
    assert payload["n_fail"] == 0, (
        f"the pack validation report has {payload['n_fail']} failures")
