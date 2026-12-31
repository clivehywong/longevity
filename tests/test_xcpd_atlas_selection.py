"""Registration and staging of the selected custom atlases.

Two groups of tests:

* the **real** registration in ``neuconn_app/config/atlas_selection.yaml`` -
  declared IDs, roles, claims, relative paths, declared checksums and grid
  fingerprints, and verify that defaults use the 5 built-in atlases while keeping registered
and quarantined custom atlases out of default selections;
* a **synthetic** registration written to ``tmp_path`` and injected through
  ``utils.xcpd_atlases.ATLAS_SELECTION_CONFIG_PATH`` - this is what exercises
  staging, because the real entries declare checksums and grids that only the
  real prepared packs can satisfy.

Staging rules under test:

* declared ``source_sha256`` / ``label_sha256`` are recomputed and compared
  **before** anything is staged;
* every selected resource is validated **before** the dataset root is created or
  any file is written;
* a staged image is replaced when its **content** differs, never on mtime;
* stale files for a selected atlas ID (old template / resolution) are pruned;
* a declared ``grid_fingerprint`` (shape + affine) is enforced.

Run:
    python -m pytest tests/test_xcpd_atlas_selection.py -q
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

import utils.xcpd_atlases as xa  # noqa: E402
from utils.xcpd_atlases import (  # noqa: E402
    ATLAS_SELECTION_CONFIG_PATH,
    LEGACY_PROJECT_CUSTOM_ATLASES,
    XCPD_BUILTIN_ATLASES,
    blocked_atlas_selection_entries,
    ensure_xcpd_atlas_dataset,
    file_sha256,
    get_xcpd_atlas_catalog,
    load_atlas_selection,
    registered_custom_atlas_specs,
    validate_atlas_spec_resources,
)

EXPECTED_REGISTERED = {
    "Longevity442",
    "Yan2023Yeo7",
    "Yan2023Yeo17",
    "Yan2023Kong17",
    "NettekovenSym32",
    "LongevitySchaefer400TianS3",
    "LongevitySchaefer400TianS4",
    "Brainnetome246",
}

FORBIDDEN_IDS = {"Buckner17", "Buckner7", "Ji2019", "Ji10", "Glasser", "Gordon"}


@pytest.fixture(scope="module")
def selection() -> dict:
    return load_atlas_selection()


@pytest.fixture(scope="module")
def specs():
    return registered_custom_atlas_specs()


# ---------------------------------------------------------------------------
# The real registration file
# ---------------------------------------------------------------------------

def test_selection_file_is_present() -> None:
    assert ATLAS_SELECTION_CONFIG_PATH.is_file(), ATLAS_SELECTION_CONFIG_PATH


def test_registered_ids_are_exactly_the_approved_set(specs) -> None:
    assert set(specs) == EXPECTED_REGISTERED


def test_blocked_resources_are_not_registered(specs) -> None:
    assert not (set(specs) & FORBIDDEN_IDS)
    joined = " ".join(spec.source_relpath or "" for spec in specs.values())
    for token in ("buckner2011", "ji2019", "_quarantine", "/source/LongevitySchaefer400TianCer"):
        assert token not in joined


def test_not_registered_entries_carry_reasons() -> None:
    entries = blocked_atlas_selection_entries()
    ids = {entry["id"] for entry in entries}
    assert {"Buckner17", "Ji2019", "GlasserNativeBalsa"} <= ids
    for entry in entries:
        assert entry.get("reason"), entry["id"]
        assert entry.get("evidence"), entry["id"]


def test_registration_does_not_shadow_existing_entries(specs) -> None:
    assert not (set(specs) & set(XCPD_BUILTIN_ATLASES))
    assert not (set(specs) & set(LEGACY_PROJECT_CUSTOM_ATLASES))


def test_every_entry_declares_template_resolution_and_provenance(specs) -> None:
    for atlas_id, spec in specs.items():
        assert spec.source_type == "custom"
        assert spec.template, atlas_id
        assert spec.resolution, atlas_id
        assert spec.n_parcels and spec.n_parcels > 0, atlas_id
        assert spec.space_status in {"validated_native", "validated_transformed"}, atlas_id
        assert spec.role, atlas_id
        assert spec.provenance, atlas_id
        assert spec.caveats, atlas_id
        assert spec.require_consistent_header is True, atlas_id


def test_every_entry_declares_checksums_and_grid_fingerprint(specs) -> None:
    for atlas_id, spec in specs.items():
        provenance = xa.spec_provenance(spec)
        assert provenance.get("source_sha256"), atlas_id
        assert provenance.get("label_sha256"), atlas_id
        assert spec.grid_shape and len(spec.grid_shape) == 3, atlas_id
        assert spec.grid_affine and len(spec.grid_affine) == 4, atlas_id


def test_paths_are_relative_and_stay_inside_the_atlases_directory(specs) -> None:
    for atlas_id, spec in specs.items():
        for relpath in (spec.source_relpath, spec.label_relpath):
            assert relpath, atlas_id
            path = Path(relpath)
            assert not path.is_absolute(), f"{atlas_id}: {relpath}"
            assert ".." not in path.parts, f"{atlas_id}: {relpath}"


def test_no_hardcoded_user_paths_in_registration_or_loader() -> None:
    for path in (ATLAS_SELECTION_CONFIG_PATH, REPO_ROOT / "neuconn_app/utils/xcpd_atlases.py"):
        text = path.read_text()
        assert "/home/" not in text, path
        assert "C:\\" not in text, path


def test_claims_are_availability_only(selection) -> None:
    status = selection["status"]
    claims = selection["claims"]
    assert status["registration"] == "availability_only"
    assert status["defaults_changed"] is False
    assert claims["cohort_validation"] == "none"
    assert claims["activation"] == "none"
    assert claims["qsirecon_ready"] is False
    assert claims["cifti_activation"] is False


def test_roles_record_the_approved_assignments(selection) -> None:
    roles = selection["roles"]
    assert roles["longevity442"]["role"] == "confirmatory_frozen"
    assert roles["schaefer400"]["role"] == "cortical_primary_candidate"
    assert roles["schaefer200"]["role"] == "scale_sensitivity"
    assert roles["glasser360"]["role"] == "alternative_cortical_sensitivity"
    assert roles["gordon333"]["role"] == "alternative_cortical_sensitivity"
    assert roles["yan2023_400"]["role"] == "homotopic_lateralization_only"
    assert roles["tian_3t_s2"]["role"] == "subcortical_primary"
    assert roles["tian_3t_s3_s4"]["role"] == "targeted_followup_only"
    assert roles["four_s_cit168_hcp"]["role"] == "targeted_nuclei"
    assert roles["four_s_456"]["role"] == "cross_modal_sensitivity_low_friction"
    assert roles["king10"]["role"] == "frozen_cerebellar"
    assert roles["nettekoven_sym32"]["role"] == "new_functional_sensitivity"
    assert roles["buckner17"]["role"] == "blocked_pending_space_verification"
    assert roles["suit_diedrichsen"]["role"] == "anatomical"


def test_default_atlas_selections_exclude_registered_and_quarantined(specs) -> None:
    """XCP-D defaults use the 5 built-ins; custom registrations stay opt-in."""
    config = yaml.safe_load(
        (REPO_ROOT / "neuconn_app/config/longevity_config.yaml").read_text()
    )
    expected = ["4S256Parcels", "4S456Parcels", "Glasser", "Gordon", "Tian"]
    for pipeline in ("fc", "fc_gsr", "ec"):
        atlases = config["xcpd"][pipeline]["atlases"]
        assert atlases == expected
        assert "LongevitySchaefer200" not in atlases
        assert not (set(specs) & set(atlases))


def test_catalog_contains_builtins_legacy_and_registered(specs) -> None:
    catalog = get_xcpd_atlas_catalog({})
    assert set(XCPD_BUILTIN_ATLASES) <= set(catalog)
    assert set(LEGACY_PROJECT_CUSTOM_ATLASES) <= set(catalog)
    assert set(specs) <= set(catalog)
    assert len(catalog) == (
        len(XCPD_BUILTIN_ATLASES) + len(LEGACY_PROJECT_CUSTOM_ATLASES) + len(specs)
    )


# ---------------------------------------------------------------------------
# Synthetic registration + atlases directory
# ---------------------------------------------------------------------------

SYNTHETIC_AFFINE = [
    [-2.0, 0.0, 0.0, 90.0],
    [0.0, 2.0, 0.0, -126.0],
    [0.0, 0.0, 2.0, -72.0],
    [0.0, 0.0, 0.0, 1.0],
]
SYNTHETIC_SHAPE = [10, 10, 10]


def _synthetic_entries() -> list[dict]:
    return [
        {
            "atlas_id": "SynTsv",
            "label": "Synthetic TSV atlas",
            "description": "synthetic",
            "source_relpath": "synthetic/SynTsv.nii.gz",
            "label_relpath": "synthetic/SynTsv_labels.tsv",
            "label_format": "tsv",
            "n_parcels": 8,
            "template": "MNI152NLin6Asym",
            "resolution": "02",
            "space_status": "validated_native",
            "role": "test",
            "caveats": "synthetic",
            "require_consistent_header": True,
            "_declare": {"checksums": True, "grid": False},
        },
        {
            "atlas_id": "SynGrid",
            "label": "Synthetic grid-fingerprinted atlas",
            "description": "synthetic",
            "source_relpath": "synthetic/SynGrid.nii.gz",
            "label_relpath": "synthetic/SynGrid_labels.tsv",
            "label_format": "tsv",
            "n_parcels": 8,
            "template": "MNI152NLin6Asym",
            "resolution": "02",
            "space_status": "validated_native",
            "role": "test",
            "caveats": "synthetic",
            "require_consistent_header": True,
            "_declare": {"checksums": False, "grid": True},
        },
        {
            "atlas_id": "SynPairs",
            "label": "Synthetic pairs atlas",
            "description": "synthetic",
            "source_relpath": "synthetic/SynPairs.nii",
            "label_relpath": "synthetic/SynPairs_labels.txt",
            "label_format": "pairs",
            "n_parcels": 5,
            "template": "MNI152NLin2009cAsym",
            "resolution": "02",
            "space_status": "validated_transformed",
            "role": "test",
            "caveats": "synthetic",
            "require_consistent_header": True,
            "_declare": {"checksums": False, "grid": False},
        },
        {
            "atlas_id": "SynVariantA",
            "label": "Synthetic variant atlas",
            "description": "synthetic",
            "source_relpath": "synthetic/SynVariantA.nii.gz",
            "label_relpath": "synthetic/SynVariant_labels.tsv",
            "label_format": "tsv",
            "label_variant_column": "variant",
            "label_variant_value": "a",
            "n_parcels": 4,
            "template": "MNI152NLin6Asym",
            "resolution": "01",
            "space_status": "validated_native",
            "role": "test",
            "caveats": "synthetic",
            "require_consistent_header": True,
            "_declare": {"checksums": True, "grid": False},
        },
    ]


def _write_volume(path: Path, n_labels: int, *, shape=SYNTHETIC_SHAPE, affine=SYNTHETIC_AFFINE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.zeros(tuple(shape), dtype=np.uint16)
    flat = data.reshape(-1)
    for index in range(1, n_labels + 1):
        flat[index - 1] = index
    aff = np.array(affine, dtype=float)
    img = nib.Nifti1Image(data, aff)
    img.set_qform(aff, code=4)
    img.set_sform(aff, code=4)
    nib.save(img, str(path))


def _write_labels(path: Path, entry: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = entry["n_parcels"]
    fmt = entry["label_format"]
    if fmt == "pairs":
        lines = []
        for index in range(1, n + 1):
            lines.append(f"region_{index}")
            lines.append(f"{index} 1 2 3 255")
        path.write_text("\n".join(lines) + "\n")
    elif fmt == "index_name":
        path.write_text("\n".join(f"{index}\tregion_{index}" for index in range(1, n + 1)) + "\n")
    else:
        variant_column = entry.get("label_variant_column")
        if variant_column:
            header = f"index\tname\t{variant_column}"
            rows = []
            for variant in ("a", "b"):
                for index in range(1, n + 1):
                    rows.append(f"{index}\tregion_{index}\t{variant}")
            path.write_text(header + "\n" + "\n".join(rows) + "\n")
        else:
            path.write_text(
                "index\tname\n" + "\n".join(f"{index}\tregion_{index}" for index in range(1, n + 1)) + "\n"
            )


class SyntheticEnv:
    def __init__(self, tmp_path: Path, entries: list[dict]) -> None:
        self.tmp_path = tmp_path
        self.atlases_dir = tmp_path / "atlases"
        self.registration_path = tmp_path / "atlas_selection.yaml"
        self.entries = entries
        self.config = {"paths": {"atlases_dir": str(self.atlases_dir)}}
        self._build()

    def _build(self) -> None:
        payload_entries = []
        for entry in self.entries:
            entry = dict(entry)
            declare = entry.pop("_declare", {})
            source = self.atlases_dir / entry["source_relpath"]
            label = self.atlases_dir / entry["label_relpath"]
            _write_volume(source, entry["n_parcels"])
            _write_labels(label, entry)
            if declare.get("checksums"):
                entry["provenance"] = {
                    "pack": "synthetic",
                    "source_sha256": file_sha256(source),
                    "label_sha256": file_sha256(label),
                }
            if declare.get("grid"):
                entry["grid_fingerprint"] = {
                    "shape": list(SYNTHETIC_SHAPE),
                    "affine": [list(row) for row in SYNTHETIC_AFFINE],
                }
            payload_entries.append(entry)

        self.registration_path.write_text(
            yaml.safe_dump(
                {
                    "schema_version": 1,
                    "status": {"registration": "availability_only", "defaults_changed": False},
                    "claims": {
                        "cohort_validation": "none",
                        "activation": "none",
                        "qsirecon_ready": False,
                        "cifti_activation": False,
                    },
                    "roles": {},
                    "registered_custom_atlases": payload_entries,
                    "not_registered": [],
                },
                sort_keys=False,
            )
        )

    @property
    def specs(self):
        return registered_custom_atlas_specs(self.registration_path)

    def source(self, atlas_id: str) -> Path:
        return self.atlases_dir / self.specs[atlas_id].source_relpath

    def label(self, atlas_id: str) -> Path:
        return self.atlases_dir / self.specs[atlas_id].label_relpath


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SyntheticEnv:
    environment = SyntheticEnv(tmp_path, _synthetic_entries())
    monkeypatch.setattr(xa, "ATLAS_SELECTION_CONFIG_PATH", environment.registration_path)
    xa._ATLAS_SELECTION_CACHE.clear()
    yield environment
    xa._ATLAS_SELECTION_CACHE.clear()


# ---------------------------------------------------------------------------
# Staging
# ---------------------------------------------------------------------------

def test_staging_writes_dataset_and_label_tables(env: SyntheticEnv) -> None:
    specs = env.specs
    root = ensure_xcpd_atlas_dataset(env.config, list(specs))
    assert root is not None and root.is_dir()
    assert (root / "dataset_description.json").is_file()

    for atlas_id, spec in specs.items():
        stem = f"tpl-{spec.template}_atlas-{atlas_id}_res-{spec.resolution}_{spec.image_suffix}"
        template_dir = root / f"tpl-{spec.template}"
        assert (template_dir / f"{stem}.nii.gz").is_file(), atlas_id
        tsv = template_dir / f"{stem}.tsv"
        assert tsv.is_file(), atlas_id
        rows = tsv.read_text().splitlines()
        assert rows[0] == "index\tname"
        assert len(rows) - 1 == spec.n_parcels, atlas_id
        assert rows[1].startswith("1\tregion_1")
        assert (template_dir / f"{stem}.json").is_file()
        assert (root / f"atlas-{atlas_id}_description.json").is_file()


def test_staging_leaves_no_temporary_files(env: SyntheticEnv) -> None:
    root = ensure_xcpd_atlas_dataset(env.config, list(env.specs))
    leftovers = [p.name for p in root.rglob("*") if p.name.startswith(".staging-")]
    assert leftovers == []


def test_staged_sidecar_records_template_and_space_status(env: SyntheticEnv) -> None:
    root = ensure_xcpd_atlas_dataset(env.config, ["SynTsv"])
    payload = json.loads((root / "atlas-SynTsv_description.json").read_text())
    spec = env.specs["SynTsv"]
    assert payload["Name"] == "SynTsv"
    assert payload["Template"] == spec.template
    assert payload["Resolution"] == spec.resolution
    assert payload["SpaceStatus"] == spec.space_status
    assert payload["Role"] == spec.role
    assert payload["NumberOfParcels"] == spec.n_parcels


def test_staging_is_idempotent(env: SyntheticEnv) -> None:
    first = ensure_xcpd_atlas_dataset(env.config, ["SynTsv"])
    digest = file_sha256(first / "tpl-MNI152NLin6Asym" /
                         "tpl-MNI152NLin6Asym_atlas-SynTsv_res-02_dseg.nii.gz")
    second = ensure_xcpd_atlas_dataset(env.config, ["SynTsv"])
    assert first == second
    assert file_sha256(second / "tpl-MNI152NLin6Asym" /
                       "tpl-MNI152NLin6Asym_atlas-SynTsv_res-02_dseg.nii.gz") == digest


def test_no_custom_selection_stages_nothing(env: SyntheticEnv) -> None:
    assert ensure_xcpd_atlas_dataset(env.config, ["4S256Parcels"]) is None


def test_variant_filter_is_applied(env: SyntheticEnv) -> None:
    root = ensure_xcpd_atlas_dataset(env.config, ["SynVariantA"])
    tsv = (root / "tpl-MNI152NLin6Asym" /
           "tpl-MNI152NLin6Asym_atlas-SynVariantA_res-01_dseg.tsv")
    rows = tsv.read_text().splitlines()
    assert len(rows) - 1 == 4


# ── checksums ──────────────────────────────────────────────────────────────

def test_source_checksum_mismatch_is_refused_before_staging(env: SyntheticEnv) -> None:
    source = env.source("SynTsv")
    source.write_bytes(source.read_bytes() + b"\x00")  # same size class, different bytes
    with pytest.raises(ValueError, match="source_sha256 mismatch"):
        ensure_xcpd_atlas_dataset(env.config, ["SynTsv"])
    assert not (env.atlases_dir / xa.PROJECT_ATLAS_DATASET_DIRNAME).exists()


def test_label_checksum_mismatch_is_refused(env: SyntheticEnv) -> None:
    label = env.label("SynTsv")
    label.write_text(label.read_text() + "\n")
    with pytest.raises(ValueError, match="label_sha256 mismatch"):
        ensure_xcpd_atlas_dataset(env.config, ["SynTsv"])


def test_checksums_are_recomputed_not_trusted(env: SyntheticEnv) -> None:
    """The declared digest must be compared with a fresh recomputation."""
    spec = env.specs["SynTsv"]
    labels = validate_atlas_spec_resources(spec, env.source("SynTsv"), env.label("SynTsv"))
    assert len(labels) == spec.n_parcels


# ── validate everything before writing ─────────────────────────────────────

def test_failure_on_second_atlas_leaves_no_writes(env: SyntheticEnv) -> None:
    spec = env.specs["SynPairs"]
    # break the second atlas only
    env.label("SynPairs").write_text("region_1\n1 1 2 3 255\n")
    dataset_root = env.atlases_dir / xa.PROJECT_ATLAS_DATASET_DIRNAME
    with pytest.raises(ValueError):
        ensure_xcpd_atlas_dataset(env.config, ["SynTsv", "SynPairs"])
    assert not dataset_root.exists()
    assert not any(env.atlases_dir.rglob("*.json"))


def test_validation_precedes_dataset_root_creation(env: SyntheticEnv) -> None:
    dataset_root = env.atlases_dir / xa.PROJECT_ATLAS_DATASET_DIRNAME
    env.source("SynPairs").unlink()
    with pytest.raises(FileNotFoundError):
        ensure_xcpd_atlas_dataset(env.config, ["SynTsv", "SynPairs"])
    assert not dataset_root.exists()


# ── content-based staging ──────────────────────────────────────────────────

def test_stale_staged_image_is_replaced_despite_newer_mtime(env: SyntheticEnv) -> None:
    root = ensure_xcpd_atlas_dataset(env.config, ["SynTsv"])
    staged = (root / "tpl-MNI152NLin6Asym" /
              "tpl-MNI152NLin6Asym_atlas-SynTsv_res-02_dseg.nii.gz")
    good = file_sha256(staged)

    # staged content drifts, and the source keeps an older mtime than the staged
    # file: an mtime rule would leave the wrong image in place.
    staged.write_bytes(b"corrupted")
    source = env.source("SynTsv")
    old = time.time() - 10_000
    os.utime(source, (old, old))
    os.utime(staged, (time.time(), time.time()))
    assert staged.stat().st_mtime > source.stat().st_mtime

    ensure_xcpd_atlas_dataset(env.config, ["SynTsv"])
    assert file_sha256(staged) == good


def test_source_change_with_preserved_mtime_is_staged(env: SyntheticEnv) -> None:
    """A source rewritten with an older mtime must still be re-staged.

    Uses an entry without a declared checksum, so the change is not refused
    first: the point is that staging compares content, never mtime.
    """
    root = ensure_xcpd_atlas_dataset(env.config, ["SynPairs"])
    staged = (root / "tpl-MNI152NLin2009cAsym" /
              "tpl-MNI152NLin2009cAsym_atlas-SynPairs_res-02_dseg.nii.gz")
    before = file_sha256(staged)

    source = env.source("SynPairs")
    shifted = [list(row) for row in SYNTHETIC_AFFINE]
    shifted[1][3] = -120.0
    _write_volume(source, env.specs["SynPairs"].n_parcels, affine=shifted)
    old = time.time() - 10_000
    os.utime(source, (old, old))
    os.utime(staged, (time.time(), time.time()))
    assert staged.stat().st_mtime > source.stat().st_mtime

    ensure_xcpd_atlas_dataset(env.config, ["SynPairs"])
    assert file_sha256(staged) != before


def test_unchanged_staged_image_is_kept(env: SyntheticEnv) -> None:
    root = ensure_xcpd_atlas_dataset(env.config, ["SynTsv"])
    staged = (root / "tpl-MNI152NLin6Asym" /
              "tpl-MNI152NLin6Asym_atlas-SynTsv_res-02_dseg.nii.gz")
    digest = file_sha256(staged)
    ensure_xcpd_atlas_dataset(env.config, ["SynTsv"])
    assert file_sha256(staged) == digest


# ── pruning ────────────────────────────────────────────────────────────────

def test_stale_files_for_selected_atlas_are_pruned(env: SyntheticEnv) -> None:
    dataset_root = env.atlases_dir / xa.PROJECT_ATLAS_DATASET_DIRNAME
    stale_template = dataset_root / "tpl-MNI152NLin2009cAsym"
    stale_template.mkdir(parents=True)
    stale_image = stale_template / "tpl-MNI152NLin2009cAsym_atlas-SynTsv_res-02_dseg.nii.gz"
    stale_image.write_bytes(b"stale")
    stale_res = dataset_root / "tpl-MNI152NLin6Asym"
    stale_res.mkdir(parents=True)
    stale_resolution = stale_res / "tpl-MNI152NLin6Asym_atlas-SynTsv_res-01_dseg.nii.gz"
    stale_resolution.write_bytes(b"stale")

    root = ensure_xcpd_atlas_dataset(env.config, ["SynTsv"])

    assert not stale_image.exists()
    assert not stale_resolution.exists()
    assert not stale_template.exists()  # emptied by the prune
    assert (root / "tpl-MNI152NLin6Asym" /
            "tpl-MNI152NLin6Asym_atlas-SynTsv_res-02_dseg.nii.gz").is_file()


def test_pruning_does_not_touch_other_atlases(env: SyntheticEnv) -> None:
    dataset_root = env.atlases_dir / xa.PROJECT_ATLAS_DATASET_DIRNAME
    other_dir = dataset_root / "tpl-MNI152NLin6Asym"
    other_dir.mkdir(parents=True)
    other = other_dir / "tpl-MNI152NLin6Asym_atlas-SynPairs_res-02_dseg.nii.gz"
    other.write_bytes(b"other atlas")
    prefix_similar = other_dir / "tpl-MNI152NLin6Asym_atlas-SynTsv2_res-02_dseg.nii.gz"
    prefix_similar.write_bytes(b"prefix similar")

    ensure_xcpd_atlas_dataset(env.config, ["SynTsv"])

    assert other.is_file()
    assert prefix_similar.is_file()


def test_prune_helper_reports_removed_paths(env: SyntheticEnv) -> None:
    dataset_root = env.atlases_dir / xa.PROJECT_ATLAS_DATASET_DIRNAME
    (dataset_root / "tpl-X").mkdir(parents=True)
    stale = dataset_root / "tpl-X" / "tpl-X_atlas-SynTsv_res-09_dseg.nii.gz"
    stale.write_bytes(b"stale")
    kept = dataset_root / "tpl-X" / "tpl-X_atlas-SynTsv_res-02_dseg.nii.gz"
    kept.write_bytes(b"keep")

    removed = xa.prune_stale_atlas_files(
        dataset_root, "SynTsv", ["tpl-X/tpl-X_atlas-SynTsv_res-02_dseg.nii.gz"]
    )
    assert [p.name for p in removed] == ["tpl-X_atlas-SynTsv_res-09_dseg.nii.gz"]
    assert kept.is_file()


# ── grid fingerprint ───────────────────────────────────────────────────────

def test_wrong_grid_shape_is_refused(env: SyntheticEnv) -> None:
    _write_volume(env.source("SynGrid"), env.specs["SynGrid"].n_parcels, shape=[8, 8, 8])
    with pytest.raises(ValueError, match="grid shape mismatch"):
        ensure_xcpd_atlas_dataset(env.config, ["SynGrid"])


def test_wrong_grid_affine_is_refused(env: SyntheticEnv) -> None:
    shifted = [list(row) for row in SYNTHETIC_AFFINE]
    shifted[0][3] = 91.0
    _write_volume(env.source("SynGrid"), env.specs["SynGrid"].n_parcels, affine=shifted)
    with pytest.raises(ValueError, match="grid affine mismatch"):
        ensure_xcpd_atlas_dataset(env.config, ["SynGrid"])


def test_declared_grid_is_enforced_before_staging(env: SyntheticEnv) -> None:
    _write_volume(env.source("SynGrid"), env.specs["SynGrid"].n_parcels, shape=[8, 8, 8])
    with pytest.raises(ValueError):
        ensure_xcpd_atlas_dataset(env.config, ["SynGrid"])
    assert not (env.atlases_dir / xa.PROJECT_ATLAS_DATASET_DIRNAME).exists()


def test_matching_grid_is_accepted(env: SyntheticEnv) -> None:
    root = ensure_xcpd_atlas_dataset(env.config, ["SynGrid"])
    assert (root / "tpl-MNI152NLin6Asym" /
            "tpl-MNI152NLin6Asym_atlas-SynGrid_res-02_dseg.nii.gz").is_file()


def test_entries_without_grid_fingerprint_are_unaffected(env: SyntheticEnv) -> None:
    """Only declared fingerprints are enforced."""
    _write_volume(env.source("SynPairs"), env.specs["SynPairs"].n_parcels, shape=[6, 6, 6])
    root = ensure_xcpd_atlas_dataset(env.config, ["SynPairs"])
    assert root is not None


# ── other refusals ─────────────────────────────────────────────────────────

def test_label_count_mismatch_is_rejected(env: SyntheticEnv) -> None:
    env.label("SynPairs").write_text("region_1\n1 1 2 3 255\n")
    with pytest.raises(ValueError, match="expected 5 labels"):
        ensure_xcpd_atlas_dataset(env.config, ["SynPairs"])


def test_volume_label_mismatch_is_rejected(env: SyntheticEnv) -> None:
    _write_volume(env.source("SynPairs"), env.specs["SynPairs"].n_parcels - 1)
    with pytest.raises(ValueError, match="volume labels and label table disagree"):
        ensure_xcpd_atlas_dataset(env.config, ["SynPairs"])


def test_ambiguous_header_is_rejected(env: SyntheticEnv) -> None:
    source = env.source("SynPairs")
    img = nib.load(str(source))
    conflicting = img.affine.copy()
    conflicting[0, 3] += 5.0
    img.set_qform(conflicting, code=1)
    img.set_sform(img.affine, code=1)
    nib.save(img, str(source))
    with pytest.raises(ValueError, match="ambiguous header"):
        ensure_xcpd_atlas_dataset(env.config, ["SynPairs"])


def test_missing_source_file_raises(env: SyntheticEnv) -> None:
    env.source("SynTsv").unlink()
    with pytest.raises(FileNotFoundError):
        ensure_xcpd_atlas_dataset(env.config, ["SynTsv"])


def test_validate_returns_labels(env: SyntheticEnv) -> None:
    spec = env.specs["SynTsv"]
    labels = validate_atlas_spec_resources(spec, env.source("SynTsv"), env.label("SynTsv"))
    assert len(labels) == spec.n_parcels
    assert labels[0] == {"index": "1", "name": "region_1"}
