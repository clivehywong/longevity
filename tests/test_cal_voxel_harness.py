"""Focused tests for the CAL-VOXEL calibration harness.

Scope: the harness is **synthetic only**.  These tests never touch real data,
never touch a real derivative, never start the app and never run a real
estimator on a real map.  They pin the properties that must not drift:

* the acceptance criteria are exactly the Stage 4 pre-registered values;
* the seeds are fresh and disjoint from every earlier stage;
* the declared geometry rule and the generator are deterministic;
* the preregistration is immutable and its hash is verified;
* ``ols`` C1/C2 stay **not evaluable** -- the shipped compiler's refusal of
  ``ols`` + ``ptfce`` is an accepted behaviour and is asserted here so it can
  never be quietly relaxed;
* the new sources carry no absolute user path and no real subject identifier.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = REPO_ROOT / "script"
for extra in (REPO_ROOT, SCRIPT_DIR):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import cal_voxel_design as design  # noqa: E402
import cal_voxel_generate as generate  # noqa: E402


def _load_harness():
    spec = importlib.util.spec_from_file_location(
        "cal_voxel_harness", SCRIPT_DIR / "cal_voxel_harness.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["cal_voxel_harness"] = module
    spec.loader.exec_module(module)
    return module


harness = _load_harness()


def _evidence() -> dict:
    return json.loads(
        (REPO_ROOT / design.CRITERIA_SOURCE_RELATIVE_PATH).read_text(encoding="utf-8")
    )


# ---------------------------------------------------------------------------
# Criteria and scope
# ---------------------------------------------------------------------------


def test_criteria_are_exactly_the_stage4_preregistered_values() -> None:
    recorded = _evidence()["pre_registration"]
    assert design.CRITERIA["C1_any_direction_max_hits"] == recorded["C1_any_direction_max_hits"]
    assert design.CRITERIA["C2_per_direction_max_hits"] == recorded["C2_per_direction_max_hits"]
    assert design.CRITERIA["C3_range"] == recorded["C3_range"]
    assert (
        design.CRITERIA["C4_centroid_tolerance_voxels"]
        == recorded["C4_centroid_tolerance_voxels"]
    )
    assert design.CRITERIA["n_seeds_per_estimator"] == recorded["n_seeds_per_estimator"]


def test_the_criteria_were_not_relaxed_relative_to_stage4() -> None:
    """A relaxation would show up as a wider C3 band or a larger hit budget."""
    recorded = _evidence()["pre_registration"]
    assert design.CRITERIA["C1_any_direction_max_hits"] <= recorded["C1_any_direction_max_hits"]
    assert design.CRITERIA["C2_per_direction_max_hits"] <= recorded["C2_per_direction_max_hits"]
    low, high = design.CRITERIA["C3_range"]
    recorded_low, recorded_high = recorded["C3_range"]
    assert low >= recorded_low and high <= recorded_high
    assert (
        design.CRITERIA["C4_centroid_tolerance_voxels"]
        <= recorded["C4_centroid_tolerance_voxels"]
    )


def test_c3_is_pooled_only() -> None:
    assert design.CRITERIA_SCOPE["C3"] == "pooled_delta_t only"
    payload = design.build_preregistration(
        geometry=design.GeometryRecord(
            origin=(0, 0, 0),
            size=design.BOX_SIZE,
            in_mask_voxels=10,
            whole_mask_in_mask_voxels=20,
            affine=((1.0, 0.0, 0.0, 0.0),) * 4,
            blob_centre_mni_mm=(0.0, 0.0, 0.0),
        ),
        mask_sha256="0" * 64,
        criteria_source_sha256="1" * 64,
        code_hashes={},
        tool_config={},
        versions={},
        created_utc="2026-12-22T00:00:00Z",
    )
    assert payload["criteria"]["C3"]["applies_to"] == ["pooled_delta_t"]


# ---------------------------------------------------------------------------
# Seeds
# ---------------------------------------------------------------------------


def test_study_seeds_are_fresh_and_disjoint_from_every_earlier_stage() -> None:
    used = set(design.null_seeds())
    used.add(design.EFFECT_SEED)
    used.update(design.SUPPLEMENTARY_EFFECT_SEEDS)
    used.update(design.PILOT_SEEDS)
    for _label, first, last in design.HISTORICAL_SEED_RANGES:
        assert not used & set(range(first, last + 1))


def test_seed_groups_do_not_overlap_each_other() -> None:
    nulls = set(design.null_seeds())
    assert design.EFFECT_SEED not in nulls
    assert not set(design.SUPPLEMENTARY_EFFECT_SEEDS) & nulls
    assert not set(design.PILOT_SEEDS) & nulls
    assert design.EFFECT_SEED not in set(design.SUPPLEMENTARY_EFFECT_SEEDS)
    assert not set(design.PILOT_SEEDS) & set(design.SUPPLEMENTARY_EFFECT_SEEDS)


def test_seed_list_digest_is_stable() -> None:
    assert design.seed_list_sha256(design.null_seeds()) == design.seed_list_sha256(
        tuple(design.null_seeds())
    )
    assert design.seed_list_sha256([1, 2]) != design.seed_list_sha256([2, 1])


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------


def test_box_rule_is_deterministic_and_respects_the_declared_fill_band() -> None:
    mask = np.zeros((30, 30, 30), dtype=bool)
    mask[4:26, 4:26, 4:26] = True
    mask[10:14, 10:14, 10:14] = False  # carve a hole so the fill band bites
    first = design.select_box(mask)
    assert first == design.select_box(mask)
    block = mask[
        first[0] : first[0] + design.BOX_SIZE,
        first[1] : first[1] + design.BOX_SIZE,
        first[2] : first[2] + design.BOX_SIZE,
    ]
    fraction = np.count_nonzero(block) / design.BOX_SIZE**3
    assert design.BOX_FILL_MIN <= fraction <= design.BOX_FILL_MAX


def test_box_rule_refuses_a_mask_with_no_acceptable_box() -> None:
    mask = np.zeros((30, 30, 30), dtype=bool)
    with pytest.raises(ValueError):
        design.select_box(mask)


def test_cropped_affine_shifts_only_the_origin() -> None:
    affine = np.array(
        [[-2.0, 0.0, 0.0, 90.0], [0.0, 2.0, 0.0, -126.0], [0.0, 0.0, 2.0, -72.0], [0, 0, 0, 1]]
    )
    cropped = design.cropped_affine(affine, (36, 53, 20))
    assert np.allclose(cropped[:3, :3], affine[:3, :3])
    assert np.allclose(cropped[:3, 3], (affine @ np.array([36, 53, 20, 1.0]))[:3])


# ---------------------------------------------------------------------------
# Generator
# ---------------------------------------------------------------------------


def _mask() -> np.ndarray:
    return np.ones((design.BOX_SIZE,) * 3, dtype=bool)


def _affine() -> np.ndarray:
    return np.array(
        [[2.0, 0, 0, -90.0], [0, 2.0, 0, -126.0], [0, 0, 2.0, -72.0], [0, 0, 0, 1.0]]
    )


def test_generator_is_deterministic_for_a_seed(tmp_path: Path) -> None:
    import nibabel as nib

    first = generate.generate_dataset(
        4242, mask=_mask(), affine=_affine(), out_dir=tmp_path / "a", effect=False
    )
    second = generate.generate_dataset(
        4242, mask=_mask(), affine=_affine(), out_dir=tmp_path / "b", effect=False
    )
    assert first.n_rows_manifest == second.n_rows_manifest
    for path_a, path_b in zip(sorted(first.maps), sorted(second.maps)):
        a = np.asanyarray(nib.load(path_a).dataobj)
        b = np.asanyarray(nib.load(path_b).dataobj)
        assert np.array_equal(a, b, equal_nan=True)


def test_generator_differs_between_seeds(tmp_path: Path) -> None:
    import nibabel as nib

    first = generate.generate_dataset(
        1, mask=_mask(), affine=_affine(), out_dir=tmp_path / "a", effect=False
    )
    second = generate.generate_dataset(
        2, mask=_mask(), affine=_affine(), out_dir=tmp_path / "b", effect=False
    )
    a = np.asanyarray(nib.load(sorted(first.maps)[0]).dataobj)
    b = np.asanyarray(nib.load(sorted(second.maps)[0]).dataobj)
    assert not np.array_equal(np.nan_to_num(a), np.nan_to_num(b))


def test_generator_plants_the_effect_only_in_walking_post(tmp_path: Path) -> None:
    import nibabel as nib
    import pandas as pd

    null = generate.generate_dataset(
        77, mask=_mask(), affine=_affine(), out_dir=tmp_path / "null", effect=False
    )
    effect = generate.generate_dataset(
        77, mask=_mask(), affine=_affine(), out_dir=tmp_path / "effect", effect=True
    )
    participants = pd.read_csv(effect.participants, sep="\t")
    groups = dict(zip(participants["participant_id"], participants["group"]))
    manifest = pd.read_csv(effect.manifest, sep="\t")
    assert len(manifest) == len(null.maps)

    differing = []
    for row in manifest.itertuples():
        a = np.asanyarray(nib.load(row.path).dataobj, dtype=np.float64)
        null_path = Path(str(row.path).replace("/effect/", "/null/"))
        b = np.asanyarray(nib.load(null_path).dataobj, dtype=np.float64)
        if not np.array_equal(a, b, equal_nan=True):
            differing.append((row.participant_id, row.session_id))
    assert differing, "the effect dataset must differ from the null dataset"
    for subject, session in differing:
        assert groups[subject] == "Walking"
        assert session == "ses-02"


def test_generator_plants_the_declared_missingness(tmp_path: Path) -> None:
    import pandas as pd

    dataset = generate.generate_dataset(
        99, mask=_mask(), affine=_affine(), out_dir=tmp_path / "d", effect=False
    )
    assert len(dataset.single_wave_subjects) == design.N_SINGLE_WAVE_SUBJECTS
    assert len(dataset.missing_age_subjects) == design.N_MISSING_AGE_SUBJECTS
    assert not set(dataset.single_wave_subjects) & set(dataset.missing_age_subjects)
    assert len(dataset.nonfinite_voxels) == design.N_NONFINITE_VOXELS
    assert len(dataset.constant_voxels) == design.N_CONSTANT_VOXELS
    assert not set(dataset.nonfinite_voxels) & set(dataset.constant_voxels)

    participants = pd.read_csv(dataset.participants, sep="\t")
    assert participants["age"].isna().sum() == design.N_MISSING_AGE_SUBJECTS
    manifest = pd.read_csv(dataset.manifest, sep="\t")
    assert len(manifest) == design.N_SUBJECTS * len(design.SESSIONS) - design.N_SINGLE_WAVE_SUBJECTS
    for voxel in dataset.nonfinite_voxels + dataset.constant_voxels:
        distance = np.linalg.norm(
            np.array(voxel, dtype=float) - np.array(design.BLOB_CENTRE_VOXEL, dtype=float)
        )
        assert distance >= 4.0


def test_generator_never_writes_a_real_subject_identifier(tmp_path: Path) -> None:
    dataset = generate.generate_dataset(
        5, mask=_mask(), affine=_affine(), out_dir=tmp_path / "d", effect=False
    )
    for path in dataset.maps:
        assert "subsim-" in Path(path).name


# ---------------------------------------------------------------------------
# Preregistration immutability
# ---------------------------------------------------------------------------


def test_preregistration_hash_detects_tampering() -> None:
    payload = design.build_preregistration(
        geometry=design.GeometryRecord(
            origin=(0, 0, 0),
            size=design.BOX_SIZE,
            in_mask_voxels=10,
            whole_mask_in_mask_voxels=20,
            affine=((1.0, 0.0, 0.0, 0.0),) * 4,
            blob_centre_mni_mm=(0.0, 0.0, 0.0),
        ),
        mask_sha256="0" * 64,
        criteria_source_sha256="1" * 64,
        code_hashes={},
        tool_config={},
        versions={},
        created_utc="2026-12-22T00:00:00Z",
    )
    before = design.preregistration_sha256(payload)
    tampered = json.loads(json.dumps(payload))
    tampered["criteria"]["C1"]["max_hits"] = 999
    assert design.preregistration_sha256(tampered) != before


def test_preregistration_is_canonical_and_stable() -> None:
    payload = {"b": 1, "a": 2}
    assert design.canonical_json(payload) == design.canonical_json({"a": 2, "b": 1})
    assert design.canonical_json(payload).endswith("\n")


def test_write_preregistration_refuses_to_overwrite(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / design.PREREGISTRATION_RELATIVE_PATH).parent.mkdir(parents=True, exist_ok=True)
    (repo / design.PREREGISTRATION_RELATIVE_PATH).write_text("{}\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        harness.write_preregistration(
            repo_root=repo,
            geometry={
                "origin": (0, 0, 0),
                "in_mask_voxels": 1,
                "whole_mask_in_mask_voxels": 2,
                "affine": np.eye(4),
                "blob_centre_mni_mm": (0.0, 0.0, 0.0),
            },
            mask_sha256="0" * 64,
            tool_config={},
            versions={},
        )


def test_verify_preregistration_refuses_a_missing_artefact(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        harness.verify_preregistration(tmp_path)


# ---------------------------------------------------------------------------
# Accepted behaviour that must never be relaxed
# ---------------------------------------------------------------------------


def test_the_shipped_compiler_still_refuses_ols_with_ptfce() -> None:
    """``ols`` + ``ptfce`` is refused on purpose; C1/C2 for ols stay not evaluable."""
    from neuconn_app.utils.group_model_spec import (
        ModelCompileError,
        ModelSpec,
        compile_model,
        compile_model_strict,
    )
    import pandas as pd

    rows = []
    for index in range(8):
        subject = f"subsim-{index:03d}"
        group = "Control" if index < 4 else "Walking"
        for session in design.SESSIONS:
            rows.append(
                {
                    "participant_id": subject,
                    "session_id": session,
                    "map_id": f"{subject}_{session}",
                    "group": group,
                    "age": 70.0 + index,
                }
            )
    frame = pd.DataFrame(rows)

    payload = json.loads(json.dumps(design.ESTIMATOR_SPECS["ols"]))
    payload["inference"] = "ptfce"
    spec = ModelSpec.from_dict(payload, "spec")

    compiled = compile_model(spec, frame)
    assert "unsupported_inference" in compiled.error_codes
    assert compiled.inference_plan["ptfce_compatible"] is False
    with pytest.raises(ModelCompileError) as excinfo:
        compile_model_strict(spec, frame)
    assert "unsupported_inference" in str(excinfo.value)

    # The refusal is specific: the supported ols configuration still compiles.
    supported = ModelSpec.from_dict(design.ESTIMATOR_SPECS["ols"], "spec")
    assert compile_model(supported, frame).is_valid


def test_ols_is_declared_not_evaluable_for_c1_c2() -> None:
    assert "unsupported_inference" in design.OLS_C1_C2_NOT_EVALUABLE_REASON
    payload = design.build_preregistration(
        geometry=design.GeometryRecord(
            origin=(0, 0, 0),
            size=design.BOX_SIZE,
            in_mask_voxels=10,
            whole_mask_in_mask_voxels=20,
            affine=((1.0, 0.0, 0.0, 0.0),) * 4,
            blob_centre_mni_mm=(0.0, 0.0, 0.0),
        ),
        mask_sha256="0" * 64,
        criteria_source_sha256="1" * 64,
        code_hashes={},
        tool_config={},
        versions={},
        created_utc="2026-12-22T00:00:00Z",
    )
    assert payload["criteria"]["ols_c1_c2"]["evaluable"] is False


def test_every_estimator_spec_is_declared_and_gated_correctly() -> None:
    assert set(design.ESTIMATOR_SPECS) == set(design.ESTIMATORS)
    assert design.ESTIMATOR_SPECS["mixedlm"]["inference"] == "ptfce"
    assert design.ESTIMATOR_SPECS["ols"]["inference"] == "none"
    assert design.RESEARCH_ACKNOWLEDGED_ESTIMATORS == frozenset({"mixedlm"})


def test_no_output_of_this_study_is_ever_calibrated() -> None:
    payload = design.build_preregistration(
        geometry=design.GeometryRecord(
            origin=(0, 0, 0),
            size=design.BOX_SIZE,
            in_mask_voxels=10,
            whole_mask_in_mask_voxels=20,
            affine=((1.0, 0.0, 0.0, 0.0),) * 4,
            blob_centre_mni_mm=(0.0, 0.0, 0.0),
        ),
        mask_sha256="0" * 64,
        criteria_source_sha256="1" * 64,
        code_hashes={},
        tool_config={},
        versions={},
        created_utc="2026-12-22T00:00:00Z",
    )
    assert payload["status"]["calibration_status"] == "NOT CALIBRATED"
    assert payload["status"]["real_cohort_inference_enabled"] is False
    assert payload["status"]["real_subject_data_used"] is False
    assert payload["status"]["whole_brain_calibration"] is False
    assert payload["status"]["criteria_relaxed"] is False


# ---------------------------------------------------------------------------
# Source hygiene
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["cal_voxel_design.py", "cal_voxel_generate.py", "cal_voxel_harness.py"],
)
def test_new_sources_carry_no_absolute_user_path_and_no_real_subject_id(name: str) -> None:
    text = (SCRIPT_DIR / name).read_text(encoding="utf-8")
    assert "/" + "home/" not in text
    assert "sub-0" not in text


def test_harness_hashes_the_sources_it_records() -> None:
    for name in (
        "neuconn_app/utils/group_voxel_model_engine.py",
        "script/group_custom_voxel_stats.py",
        "script/cal_voxel_design.py",
    ):
        digest = hashlib.sha256((REPO_ROOT / name).read_bytes()).hexdigest()
        assert len(digest) == 64


# ---------------------------------------------------------------------------
# Preregistration integrity gate (closeout 2026-12-22)
# ---------------------------------------------------------------------------


def _preregistration() -> dict:
    return json.loads(
        (REPO_ROOT / design.PREREGISTRATION_RELATIVE_PATH).read_text(encoding="utf-8")
    )


def _mirror_repo(tmp_path: Path) -> Path:
    """A throw-away repo root holding the current sources, the frozen
    preregistration and the deviation records."""
    repo = tmp_path / "repo"
    payload = _preregistration()
    for name in payload["code_hashes"]:
        source = REPO_ROOT / name
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    prereg = repo / design.PREREGISTRATION_RELATIVE_PATH
    prereg.parent.mkdir(parents=True, exist_ok=True)
    prereg.write_text(
        design.canonical_json(payload), encoding="utf-8"
    )
    (repo / design.PREREGISTRATION_HASH_RELATIVE_PATH).write_text(
        f"{design.preregistration_sha256(payload)}  "
        f"{prereg.name}\n",
        encoding="utf-8",
    )
    deviations = REPO_ROOT / harness.DEVIATIONS_RELATIVE_PATH
    target = repo / harness.DEVIATIONS_RELATIVE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(deviations.read_bytes())
    return repo


def test_the_real_repository_passes_the_integrity_gate() -> None:
    report = harness.verify_integrity(REPO_ROOT)
    assert report["code_drift_uncovered"] == []
    assert report["criteria_drift"] == []
    assert report["seed_drift"] == []
    assert report["spec_drift"] == []
    assert report["preregistration_sha256"] == design.preregistration_sha256(
        _preregistration()
    )


def test_a_mirrored_repository_passes_the_integrity_gate(tmp_path: Path) -> None:
    repo = _mirror_repo(tmp_path)
    report = harness.verify_integrity(repo)
    assert report["code_drift_uncovered"] == []
    assert sorted(report["code_drift"]) == sorted(
        report["covered_by_deviation_record"]
    )


def test_criteria_drift_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A live criterion that differs from the frozen preregistration is refused."""
    repo = _mirror_repo(tmp_path)
    monkeypatch.setitem(design.CRITERIA, "C1_any_direction_max_hits", 11)
    report = harness.integrity_report(repo)
    assert report["criteria_drift"] == ["C1_any_direction_max_hits"]
    with pytest.raises(SystemExit) as excinfo:
        harness.verify_integrity(repo)
    assert "criteria differ from the frozen preregistration" in str(excinfo.value)


def test_seed_drift_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _mirror_repo(tmp_path)
    monkeypatch.setattr(design, "EFFECT_SEED", 21999)
    with pytest.raises(SystemExit) as excinfo:
        harness.verify_integrity(repo)
    assert "seed sets differ" in str(excinfo.value)


def test_spec_drift_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _mirror_repo(tmp_path)
    tampered = json.loads(json.dumps(design.ESTIMATOR_SPECS["ancova"]))
    tampered["alpha"] = 0.01
    monkeypatch.setitem(design.ESTIMATOR_SPECS, "ancova", tampered)
    with pytest.raises(SystemExit) as excinfo:
        harness.verify_integrity(repo)
    assert "estimator specs differ" in str(excinfo.value)


def test_uncovered_code_drift_is_refused(tmp_path: Path) -> None:
    repo = _mirror_repo(tmp_path)
    target = repo / "neuconn_app/utils/group_voxel_fdr.py"
    target.write_text(
        target.read_text(encoding="utf-8") + "\n# an unauthorised edit\n",
        encoding="utf-8",
    )
    report = harness.integrity_report(repo)
    assert report["code_drift_uncovered"] == ["neuconn_app/utils/group_voxel_fdr.py"]
    with pytest.raises(SystemExit) as excinfo:
        harness.verify_integrity(repo)
    assert "no reviewed, authorised deviation record covers it" in str(excinfo.value)


def test_a_deviation_record_must_be_reviewed_and_authorised(tmp_path: Path) -> None:
    repo = _mirror_repo(tmp_path)
    path = repo / harness.DEVIATIONS_RELATIVE_PATH
    payload = json.loads(path.read_text(encoding="utf-8"))

    unreviewed = json.loads(json.dumps(payload))
    for record in unreviewed["deviations"]:
        record["reviewed"] = False
    path.write_text(json.dumps(unreviewed), encoding="utf-8")
    with pytest.raises(SystemExit) as excinfo:
        harness.verify_integrity(repo)
    assert "no reviewed, authorised deviation record covers it" in str(excinfo.value)

    unauthorised = json.loads(json.dumps(payload))
    for record in unauthorised["deviations"]:
        record["authorisation"] = "   "
    path.write_text(json.dumps(unauthorised), encoding="utf-8")
    with pytest.raises(SystemExit) as excinfo:
        harness.verify_integrity(repo)
    assert "no reviewed, authorised deviation record covers it" in str(excinfo.value)


def test_an_absent_deviation_file_covers_nothing(tmp_path: Path) -> None:
    repo = _mirror_repo(tmp_path)
    (repo / harness.DEVIATIONS_RELATIVE_PATH).unlink()
    assert harness.load_deviations(repo) == []
    assert harness.covered_files([]) == set()
    with pytest.raises(SystemExit):
        harness.verify_integrity(repo)


def test_every_shipped_deviation_record_is_reviewed_and_authorised() -> None:
    records = harness.load_deviations(REPO_ROOT)
    assert records, "the baseline_score deviation must be recorded explicitly"
    for record in records:
        assert record["reviewed"] is True
        assert isinstance(record["authorisation"], str) and record["authorisation"].strip()
        assert record["dated"] == "2026-12-22"
        assert record["files"]
        assert record["does_not_change"]
    covered = harness.covered_files(records)
    assert "script/cal_voxel_design.py" in covered
    assert "script/cal_voxel_generate.py" in covered
    assert "script/cal_voxel_harness.py" in covered


def test_the_baseline_score_deviation_records_the_constants() -> None:
    records = {record["id"]: record for record in harness.load_deviations(REPO_ROOT)}
    record = records["DEV-01-baseline-score-column"]
    constants = record["constants_added"]["script/cal_voxel_design.py"]
    assert constants["BASELINE_SCORE_MEAN"] == design.BASELINE_SCORE_MEAN
    assert constants["BASELINE_SCORE_SD"] == design.BASELINE_SCORE_SD
    assert (
        constants["BASELINE_SCORE_STREAM_TAG"] == design.BASELINE_SCORE_STREAM_TAG
    )
    assert record["behaviour"]["scalar_is_inert"]
    assert record["behaviour"]["separate_rng_stream"]
    assert record["behaviour"]["earliest_retained_run_postdates_fix"] is True


# ---------------------------------------------------------------------------
# Frozen thresholds
# ---------------------------------------------------------------------------


def test_frozen_criteria_come_from_the_preregistration_not_the_live_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _preregistration()
    monkeypatch.setitem(design.CRITERIA, "C1_any_direction_max_hits", 999)
    monkeypatch.setitem(design.CRITERIA, "C2_per_direction_max_hits", 999)
    frozen = harness.frozen_criteria(payload)
    assert frozen["C1_any_direction_max_hits"] == 12
    assert frozen["C2_per_direction_max_hits"] == 9
    assert frozen["C3_range"] == [0.045, 0.055]
    assert frozen["C4_centroid_tolerance_voxels"] == 2.0
    assert frozen["n_seeds_per_estimator"] == 200


def test_the_harness_never_reads_a_live_criterion_constant() -> None:
    """Verdict thresholds must come from the frozen preregistration."""
    text = (SCRIPT_DIR / "cal_voxel_harness.py").read_text(encoding="utf-8")
    assert "design.CRITERIA[" not in text


def test_frozen_criteria_reject_a_malformed_payload() -> None:
    payload = _preregistration()
    payload["criteria"]["C1"]["max_hits"] = "twelve"
    with pytest.raises((TypeError, ValueError)):
        harness.frozen_criteria(payload)


# ---------------------------------------------------------------------------
# Sampled-seed reconstruction
# ---------------------------------------------------------------------------


def test_verify_dataset_refuses_a_missing_retained_dataset(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as excinfo:
        harness.verify_dataset(tmp_path, 424242, False)
    assert "no retained dataset" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Design-constant bindings and pinned deviation hashes (final review 2026-12-22)
# ---------------------------------------------------------------------------


def test_the_design_constant_bindings_are_complete_and_synchronised() -> None:
    assert set(harness.DESIGN_CONSTANT_FROZEN_PATHS) == set(
        harness.DESIGN_CONSTANT_GETTERS
    )
    labels = set(harness.DESIGN_CONSTANT_FROZEN_PATHS)
    # geometry / planted effect / cohort / generator must all be covered
    for section in ("geometry.", "planted_effect.", "cohort.", "generator."):
        assert any(label.startswith(section) for label in labels), section
    # the specific constants the review named must be bound
    assert "planted_effect.amplitude" in labels
    assert "generator.subject_sd" in labels
    assert "cohort.single_wave_subjects" in labels
    assert len(labels) >= 28


def test_the_real_repository_has_no_design_constant_drift() -> None:
    report = harness.integrity_report(REPO_ROOT)
    assert report["design_constant_drift"] == []


@pytest.mark.parametrize(
    ("attribute", "value", "expected_label"),
    [
        ("BLOB_AMPLITUDE", 3.5, "planted_effect.amplitude"),
        ("SUBJECT_SD", 0.95, "generator.subject_sd"),
        ("N_SINGLE_WAVE_SUBJECTS", 4, "cohort.single_wave_subjects"),
    ],
)
def test_a_design_constant_drift_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    attribute: str,
    value: object,
    expected_label: str,
) -> None:
    repo = _mirror_repo(tmp_path)
    monkeypatch.setattr(design, attribute, value)
    report = harness.integrity_report(repo)
    assert report["design_constant_drift"] == [expected_label]
    with pytest.raises(SystemExit) as excinfo:
        harness.verify_integrity(repo)
    message = str(excinfo.value)
    assert "design constants" in message
    assert expected_label in message


def test_a_pinned_covered_file_cannot_drift_beyond_its_approval(tmp_path: Path) -> None:
    repo = _mirror_repo(tmp_path)
    target = repo / "script/cal_voxel_design.py"
    target.write_text(
        target.read_text(encoding="utf-8") + "\n# drifted beyond the approved pin\n",
        encoding="utf-8",
    )
    report = harness.integrity_report(repo)
    assert report["deviation_pins"]["drifted_beyond_approval"] == [
        "script/cal_voxel_design.py"
    ]
    with pytest.raises(SystemExit) as excinfo:
        harness.verify_integrity(repo)
    assert "drifted beyond the content hash its deviation record approved" in str(
        excinfo.value
    )


def test_a_deviation_record_without_pinned_hashes_is_refused(tmp_path: Path) -> None:
    repo = _mirror_repo(tmp_path)
    path = repo / harness.DEVIATIONS_RELATIVE_PATH
    payload = json.loads(path.read_text(encoding="utf-8"))
    for record in payload["deviations"]:
        record.pop("approved_file_hashes", None)
    path.write_text(json.dumps(payload), encoding="utf-8")
    report = harness.integrity_report(repo)
    assert report["deviation_pins"]["unpinned"]
    with pytest.raises(SystemExit) as excinfo:
        harness.verify_integrity(repo)
    assert "no approved content hash pinned" in str(excinfo.value)


def test_every_shipped_deviation_record_pins_its_files() -> None:
    records = harness.load_deviations(REPO_ROOT)
    for record in records:
        approved = record["approved_file_hashes"]
        for name in record["files"]:
            assert name in approved
            digest = hashlib.sha256((REPO_ROOT / name).read_bytes()).hexdigest()
            assert approved[name] == digest


def test_the_baseline_score_deviation_is_still_explicitly_authorized() -> None:
    records = {record["id"]: record for record in harness.load_deviations(REPO_ROOT)}
    record = records["DEV-01-baseline-score-column"]
    assert record["reviewed"] is True
    assert record["authorisation"].strip()
    assert set(record["approved_file_hashes"]) == set(record["files"])
    assert "script/cal_voxel_design.py" in record["files"]
    assert "script/cal_voxel_generate.py" in record["files"]
