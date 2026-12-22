"""Registered custom atlas resources against the prepared packs.

These tests read the real prepared packs under ``atlases/`` (git-ignored) and
prove, for every entry registered in
``neuconn_app/config/atlas_selection.yaml``:

* the declared relative source and label files exist;
* the label table has exactly the declared parcel count;
* the volume's non-zero label set equals the label table's index set;
* the header is not ambiguous (qform must not contradict sform);
* every provenance path referenced by the registration exists;
* no registered subcortical source is classified ``blocked`` in the pack's grid
  report, and the blocked originals really would be rejected by the header
  guard.

The **YAML-only invariants** (registration matching, the normalized derivative,
Yan roles, Tian roles, single-source config) need no prepared pack and therefore
always run, including in CI where ``atlases/`` is not staged.  Only the tests
that genuinely read a pack carry the ``requires_prepared_packs`` skip mark, so a
missing pack can never hide a YAML regression.

Nothing here writes to a pack, and nothing reads the live checkout.

Run:
    python -m pytest tests/atlas_preparation/test_registered_atlas_resources.py -q
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest

HERE = Path(__file__).resolve().parent          # tests/atlas_preparation
REPO = HERE.parents[1]                          # repo root
sys.path.insert(0, str(REPO / "neuconn_app"))

from utils.xcpd_atlases import (  # noqa: E402
    ATLAS_SELECTION_CONFIG_PATH,
    load_atlas_selection,
    registered_custom_atlas_specs,
    validate_atlas_spec_resources,
)

ATLASES_DIR = REPO / "atlases"
SUBCORTICAL_GRID = REPO / "docs/developer/atlas-preparation/subcortical/grid-validation.json"

SPECS = registered_custom_atlas_specs()
ENTRIES = {
    entry["atlas_id"]: entry
    for entry in (load_atlas_selection().get("registered_custom_atlases") or [])
}

#: ``atlases/`` is gitignored, so CI has no prepared packs.  Only the tests that
#: genuinely read one are marked; the YAML-only invariants below always run.
PACKS_STAGED = bool(SPECS) and all(
    (ATLASES_DIR / spec.source_relpath).is_file() for spec in SPECS.values()
)
requires_prepared_packs = pytest.mark.skipif(
    not PACKS_STAGED,
    reason="prepared atlas packs are not staged in this checkout (atlases/ is gitignored)",
)

PROVENANCE_PATH_KEYS = (
    "pack",
    "manifest",
    "validation",
    "validation_report",
    "grid_report",
    "header_manifest",
    "selection_pack",
    "reuse_manifest",
    "derived_from",
)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def test_registration_entries_match_specs() -> None:
    assert SPECS, "atlas_selection.yaml must register at least one custom atlas"
    assert set(ENTRIES) == set(SPECS)
    for atlas_id, spec in SPECS.items():
        assert ENTRIES[atlas_id]["source_relpath"] == spec.source_relpath
        assert ENTRIES[atlas_id]["label_relpath"] == spec.label_relpath


@requires_prepared_packs
@pytest.mark.parametrize("atlas_id", sorted(SPECS))
def test_declared_files_exist(atlas_id: str) -> None:
    spec = SPECS[atlas_id]
    assert (ATLASES_DIR / spec.source_relpath).is_file(), spec.source_relpath
    assert (ATLASES_DIR / spec.label_relpath).is_file(), spec.label_relpath


@requires_prepared_packs
@pytest.mark.parametrize("atlas_id", sorted(SPECS))
def test_exact_label_count_and_volume_agreement(atlas_id: str) -> None:
    spec = SPECS[atlas_id]
    labels = validate_atlas_spec_resources(
        spec,
        ATLASES_DIR / spec.source_relpath,
        ATLASES_DIR / spec.label_relpath,
    )
    assert len(labels) == spec.n_parcels, atlas_id
    indices = [int(row["index"]) for row in labels]
    assert indices == list(range(1, spec.n_parcels + 1)), atlas_id


@requires_prepared_packs
@pytest.mark.parametrize("atlas_id", sorted(SPECS))
def test_header_is_not_ambiguous(atlas_id: str) -> None:
    spec = SPECS[atlas_id]
    header = nib.load(str(ATLASES_DIR / spec.source_relpath)).header
    assert np.allclose(header.get_qform(), header.get_sform(), atol=1e-6), atlas_id


@requires_prepared_packs
@pytest.mark.parametrize("atlas_id", sorted(SPECS))
def test_declared_grid_fingerprint_matches_the_source(atlas_id: str) -> None:
    spec = SPECS[atlas_id]
    assert spec.grid_shape is not None, atlas_id
    assert spec.grid_affine is not None, atlas_id
    image = nib.load(str(ATLASES_DIR / spec.source_relpath))
    assert tuple(int(v) for v in image.shape[:3]) == tuple(spec.grid_shape), atlas_id
    assert np.allclose(image.affine, np.array(spec.grid_affine), atol=1e-4), atlas_id


@requires_prepared_packs
@pytest.mark.parametrize("atlas_id", sorted(SPECS))
def test_declared_checksums_are_enforced(atlas_id: str) -> None:
    """Validation recomputes the digests and refuses a changed resource."""
    spec = SPECS[atlas_id]
    provenance = json.loads(spec.provenance) if spec.provenance else {}
    assert provenance.get("source_sha256"), atlas_id
    assert provenance.get("label_sha256"), atlas_id
    # validate_atlas_spec_resources re-verifies both digests on every call
    validate_atlas_spec_resources(
        spec,
        ATLASES_DIR / spec.source_relpath,
        ATLASES_DIR / spec.label_relpath,
    )


@requires_prepared_packs
@pytest.mark.parametrize("atlas_id", sorted(SPECS))
def test_recorded_checksums_match_the_files(atlas_id: str) -> None:
    spec = SPECS[atlas_id]
    provenance = ENTRIES[atlas_id]["provenance"]
    assert sha256(ATLASES_DIR / spec.source_relpath) == provenance["source_sha256"]
    assert sha256(ATLASES_DIR / spec.label_relpath) == provenance["label_sha256"]


@requires_prepared_packs
@pytest.mark.parametrize("atlas_id", sorted(SPECS))
def test_provenance_paths_exist(atlas_id: str) -> None:
    provenance = ENTRIES[atlas_id]["provenance"]
    for key in PROVENANCE_PATH_KEYS:
        value = provenance.get(key)
        if not value:
            continue
        assert (REPO / value).exists(), f"{atlas_id}: {key} -> {value}"


@requires_prepared_packs
def test_registered_subcortical_sources_are_not_blocked() -> None:
    if not SUBCORTICAL_GRID.is_file():
        pytest.skip("subcortical grid report not staged")
    report = json.loads(SUBCORTICAL_GRID.read_text())
    by_path = {record["path"]: record for record in report["files"]}
    checked = 0
    for atlas_id, spec in SPECS.items():
        relpath = f"atlases/{spec.source_relpath}"
        record = by_path.get(relpath)
        if record is None:
            continue
        checked += 1
        assert record["classification"] in {"validated_native", "validated_transformed"}, atlas_id
        assert record["qsirecon_ready"] is False, atlas_id
    assert checked >= 4, "expected the subcortical registrations to be covered by the grid report"


@requires_prepared_packs
@pytest.mark.parametrize(
    "blocked_relpath",
    [
        "subcortical/longevity442/source/LongevitySchaefer400TianCer_MNI152NLin6Asym_2mm.nii.gz",
        "subcortical/tian-3t-s3/cortex-subcortex/"
        "Schaefer2018_400Parcels_7Networks_order_Tian_Subcortex_S3_MNI152NLin6Asym_2mm.nii.gz",
    ],
)
def test_blocked_originals_would_be_rejected(blocked_relpath: str) -> None:
    """The header guard must actually exclude the blocked originals.

    The declared checksums are dropped for this probe so the failure comes from
    the header check rather than from the earlier digest comparison.
    """
    path = ATLASES_DIR / blocked_relpath
    if not path.is_file():
        pytest.skip(f"{blocked_relpath} is not staged")
    spec = dataclasses.replace(SPECS["Longevity442"], provenance=None)
    with pytest.raises(ValueError, match="ambiguous header"):
        validate_atlas_spec_resources(spec, path, ATLASES_DIR / spec.label_relpath)


def test_longevity442_uses_the_normalized_derivative() -> None:
    assert "Longevity442" in SPECS, "the 442 registration must exist"
    spec = SPECS["Longevity442"]
    assert "normalized" in spec.source_relpath
    assert "/source/" not in spec.source_relpath
    assert spec.template == "MNI152NLin6Asym"
    assert spec.resolution == "02"
    assert spec.n_parcels == 442


def test_yan_registrations_are_homotopic_only() -> None:
    for atlas_id in ("Yan2023Yeo7", "Yan2023Yeo17", "Yan2023Kong17"):
        assert atlas_id in SPECS, f"{atlas_id} must stay registered"
        assert SPECS[atlas_id].role == "homotopic_lateralization_only"
        assert SPECS[atlas_id].n_parcels == 400


def test_tian_s3_s4_are_targeted_follow_up() -> None:
    for atlas_id, expected in (
        ("LongevitySchaefer400TianS3", 450),
        ("LongevitySchaefer400TianS4", 454),
    ):
        assert atlas_id in SPECS, f"{atlas_id} must stay registered"
        spec = SPECS[atlas_id]
        assert spec.role == "targeted_followup_only"
        assert spec.n_parcels == expected
        assert "normalized" in spec.source_relpath


@requires_prepared_packs
def test_nettekoven_background_row_is_excluded() -> None:
    spec = SPECS["NettekovenSym32"]
    labels = validate_atlas_spec_resources(
        spec,
        ATLASES_DIR / spec.source_relpath,
        ATLASES_DIR / spec.label_relpath,
    )
    assert len(labels) == 32
    assert min(int(row["index"]) for row in labels) == 1


def test_registration_file_is_the_single_source() -> None:
    assert ATLAS_SELECTION_CONFIG_PATH.is_file()
    assert ATLAS_SELECTION_CONFIG_PATH.name == "atlas_selection.yaml"
    assert SPECS, "the single-source registration file must declare custom atlases"
