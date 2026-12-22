"""Space classification and reference-independence regressions.

These exercise the real ``classify`` / ``reference_independence`` functions with
synthetic records, so a change in the measurement logic fails here rather than
silently changing the recorded statuses.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from ._support import MNI_C_AFFINE, MNI_C_SHAPE, SUIT_AFFINE, SUIT_SHAPE


def _rec(**kw):
    base = {
        "declared_space_identity": None,
        "exact_grid_reference": None,
        "nearest_reference_translation_mm": None,
        "classification": None,
        "_pack": Path("/tmp/pack"),
    }
    base.update(kw)
    return base


def _refs():
    return {
        "tpl-MNI152NLin6AsymC": {
            "path": "/tmp/pack/templates/tpl-MNI152NLin6AsymC_T1w.nii",
            "space": "MNI152NLin6AsymC",
        },
        "tpl-SUIT": {
            "path": "/tmp/pack/templates/tpl-SUIT_T1w.nii",
            "space": "SUIT",
        },
    }


def test_native_when_lattice_matches_declared_space(grid_module) -> None:
    rec = _rec(
        declared_space_identity="MNI152NLin6AsymC",
        exact_grid_reference={"id": "tpl-MNI152NLin6AsymC", "space": "MNI152NLin6AsymC"},
    )
    cls, reason, limitations = grid_module.classify(
        "nettekoven2024-sym32/atl-NettekovenSym32_space-MNI_dseg.nii", rec, _refs()
    )
    assert cls == "validated_native"
    assert "tpl-MNI152NLin6AsymC" in reason
    assert limitations == []


def test_pack_template_is_its_own_reference(grid_module) -> None:
    rec = _rec(
        declared_space_identity="MNI152NLin6AsymC",
        exact_grid_reference={"id": "tpl-MNI152NLin6AsymC", "space": "MNI152NLin6AsymC"},
    )
    cls, reason, _ = grid_module.classify(
        "templates/tpl-MNI152NLin6AsymC_T1w.nii", rec, _refs()
    )
    assert cls == "validated_native"
    assert "itself the trusted reference" in reason


def test_suit_lattice_declared_mni_is_not_native(grid_module) -> None:
    rec = _rec(
        declared_space_identity="MNI152NLin6AsymC",
        exact_grid_reference={"id": "tpl-SUIT", "space": "SUIT"},
    )
    cls, reason, limitations = grid_module.classify(
        "ji2019-cabnp10/atl-Ji10_space-SUIT_dseg.nii", rec, _refs()
    )
    assert cls == "requires_transform"
    assert "world-affine resample" in reason
    assert any("tpl-SUIT" in lim for lim in limitations)


def test_verified_transform_is_its_own_class(grid_module) -> None:
    rec = _rec(
        declared_space_identity="MNI152NLin6AsymC",
        exact_grid_reference={"id": "tpl-SUIT", "space": "SUIT"},
    )
    cls, reason, _ = grid_module.classify(
        "king2019-mdtb10/atl-MDTB10_space-MNI_dseg.nii", rec, _refs()
    )
    assert cls == "validated_transformed"
    assert "100 % label agreement" in reason


def test_blocked_entries_stay_blocked(grid_module) -> None:
    for rel in (
        "buckner2011-17net/atl-Buckner17_space-MNI_dseg.nii",
        "ji2019-cabnp10/atl-Ji10_space-MNI_dseg.nii",
        "buckner2011-7net/atl-Buckner7_desc_confid_space-MNI.nii",
    ):
        rec = _rec(declared_space_identity="MNI152NLin6AsymC",
                   exact_grid_reference={"id": "tpl-SUIT", "space": "SUIT"})
        cls, _, _ = grid_module.classify(rel, rec, _refs())
        assert cls == "blocked", rel


def test_translation_offset_is_not_treated_as_the_reference(grid_module) -> None:
    rec = _rec(
        declared_space_identity="MNI152NLin6AsymC",
        exact_grid_reference=None,
        nearest_reference_translation_mm={
            "reference": "tpl-MNI152NLin6AsymC", "offset_mm": [-2.0, 0.0, 0.0]},
    )
    cls, reason, _ = grid_module.classify(
        "templates/tpl-MNI152NLin6AsymC_desc-cereb_mask.nii", rec, _refs()
    )
    assert cls == "requires_transform"
    assert "[-2.0, 0.0, 0.0]" in reason


def test_grid_comparison_detects_mirrored_storage(grid_module) -> None:
    las = grid_module.np.array(
        [[-1.0, 0, 0, 70.0], [0, 1.0, 0, -100.0], [0, 0, 1.0, -75.0], [0, 0, 0, 1.0]])
    c = grid_module.compare(las, SUIT_SHAPE, SUIT_AFFINE, SUIT_SHAPE)
    assert c["identical_grid"] is False
    assert c["identical_shape"] is True
    assert c["voxel_transform_is_integer"] is True


def test_grid_comparison_detects_identical_grid(grid_module) -> None:
    c = grid_module.compare(MNI_C_AFFINE, MNI_C_SHAPE, MNI_C_AFFINE, MNI_C_SHAPE)
    assert c["identical_grid"] is True


def test_reference_independence_levels(grid_module) -> None:
    crop_ok = [{
        "crop": "tpl-MNI152NLin6AsymC",
        "available": True,
        "voxel_transform_is_integer": True,
        "crop_inside_full_brain_box": True,
    }]
    crop_missing = [{
        "crop": "tpl-MNI152NLin2009cSymC",
        "available": False,
        "reason": "0-byte placeholder",
    }]

    native = _rec(
        declared_space_identity="MNI152NLin6AsymC",
        exact_grid_reference={"id": "tpl-MNI152NLin6AsymC", "space": "MNI152NLin6AsymC"},
        classification="validated_native",
    )
    out = grid_module.reference_independence("x/y.nii", native, crop_ok, _refs())
    assert out["level"] == "independent_templateflow_crosscheck"
    assert out["independent_crosscheck"] is True

    symc = _rec(
        declared_space_identity="MNI152NLin2009cSymC",
        exact_grid_reference={"id": "tpl-MNI152NLin2009cSymC", "space": "MNI152NLin2009cSymC"},
        classification="validated_native",
    )
    out = grid_module.reference_independence("x/y.nii", symc, crop_missing, _refs())
    assert out["level"] == "upstream_template_only"
    assert out["independent_crosscheck"] is False
    assert "NO independent verification" in out["note"]

    suit = _rec(
        declared_space_identity="SUIT",
        exact_grid_reference={"id": "tpl-SUIT", "space": "SUIT"},
        classification="validated_native",
    )
    out = grid_module.reference_independence("x/y.nii", suit, crop_ok, _refs())
    assert out["level"] == "upstream_template_only"
    assert "no TemplateFlow counterpart" in out["note"]

    verified = _rec(
        declared_space_identity="MNI152NLin6AsymC",
        exact_grid_reference={"id": "tpl-SUIT", "space": "SUIT"},
        classification="validated_transformed",
    )
    out = grid_module.reference_independence(
        "king2019-mdtb10/atl-MDTB10_space-MNI_dseg.nii", verified, crop_ok, _refs())
    assert out["level"] == "independent_trusted_rendering"

    blocked = _rec(classification="blocked")
    out = grid_module.reference_independence(
        "buckner2011-17net/atl-Buckner17_space-MNI_dseg.nii", blocked, crop_ok, _refs())
    assert out["level"] == "none"
    assert out["independent_crosscheck"] is False


def test_classification_semantics_are_documented(grid_module) -> None:
    semantics = grid_module.CLASSIFICATION_SEMANTICS
    assert "does NOT mean" in semantics["validated_transformed"]
    assert "cortical and subcortical" in semantics["validated_transformed"]
