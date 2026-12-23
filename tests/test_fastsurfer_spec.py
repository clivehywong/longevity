"""Focused, synthetic-only tests for ``neuconn_app.utils.fastsurfer_spec``.

No cluster, no container, no real image, no real data and no real path: every
input is a literal built by ``tests/fastsurfer_backend_fixtures.py`` and every
capability record is explicitly labelled synthetic.
"""

from __future__ import annotations

import ast
import copy
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import fastsurfer_spec as fs  # noqa: E402
from neuconn_app.utils.fastsurfer_spec import (  # noqa: E402
    APPROVED_AVERAGING_METHOD,
    DEVICE_CLASS_CPU,
    DEVICE_CLASS_GPU,
    EVIDENCE_RECORDED,
    EVIDENCE_SYNTHETIC,
    IDENTITY_APPROVED,
    IDENTITY_REJECTED,
    IDENTITY_REVIEW_REQUIRED,
    INTENT_EXECUTE,
    INTENT_PLAN,
    SPEC_SCHEMA_VERSION,
    CapabilityEvidenceSet,
    ImageCapabilityEvidence,
    ImagePin,
    Refusal,
    SingleRunException,
    SpecRefused,
    assert_image_capability,
    assert_within_root,
    backend_config_projection,
    build_spec,
    canonical_json,
    hash_payload,
    parse_slurm_time,
)
from tests.fastsurfer_backend_fixtures import (  # noqa: E402
    SYNTH_IMAGE_SHA,
    SYNTH_SIF_SHA,
    synthetic_config,
    synthetic_evidence,
    synthetic_pin,
    synthetic_pool,
    synthetic_session,
    synthetic_spec,
)

BACKEND_MODULES = (
    "fastsurfer_spec.py",
    "fastsurfer_slurm.py",
    "fastsurfer_scheduler.py",
    "fastsurfer_state.py",
)


def _codes(exc: SpecRefused):
    return set(exc.codes)


# ---------------------------------------------------------------------------
# Canonical JSON and hashing
# ---------------------------------------------------------------------------


def test_canonical_json_sorts_keys_and_preserves_list_order():
    assert canonical_json({"b": 1, "a": 2}) == canonical_json({"a": 2, "b": 1})
    assert canonical_json([1, 2]) != canonical_json([2, 1])


def test_canonical_json_sorts_declared_unordered_metadata_only():
    a = {"bind_mounts": ["/a", "/b"], "args": ["x", "y"]}
    b = {"bind_mounts": ["/b", "/a"], "args": ["x", "y"]}
    c = {"bind_mounts": ["/a", "/b"], "args": ["y", "x"]}
    assert hash_payload(a) == hash_payload(b)
    assert hash_payload(a) != hash_payload(c)


def test_canonical_json_refuses_non_finite_and_unsupported_values():
    with pytest.raises(fs.FastSurferError):
        canonical_json({"value": float("nan")})
    with pytest.raises(fs.FastSurferError):
        canonical_json({"value": object()})


def test_parse_slurm_time_accepts_every_documented_form():
    assert parse_slurm_time("30") == 1800
    assert parse_slurm_time("01:30") == 90
    assert parse_slurm_time("02:00:00") == 7200
    assert parse_slurm_time("1-00") == 86400
    assert parse_slurm_time("1-00:00") == 86400
    assert parse_slurm_time("1-00:00:00") == 86400


def test_parse_slurm_time_refuses_malformed_values():
    with pytest.raises(SpecRefused) as excinfo:
        parse_slurm_time("not-a-time")
    assert "pool_time_limit_invalid" in _codes(excinfo.value)


def test_assert_within_root_refuses_escape():
    assert assert_within_root("/root", "/root/child") == "/root/child"
    with pytest.raises(SpecRefused) as excinfo:
        assert_within_root("/root", "/elsewhere/child")
    assert "root_confinement_violation" in _codes(excinfo.value)


def test_labels_are_normalised_to_bids_form():
    assert fs.normalize_subject_label("001") == "sub-001"
    assert fs.normalize_subject_label("sub-001") == "sub-001"
    assert fs.normalize_session_label("01") == "ses-01"
    assert fs.normalize_session_label("ses-01") == "ses-01"


# ---------------------------------------------------------------------------
# Config projection: the single documented source of truth
# ---------------------------------------------------------------------------


def test_projection_reads_only_the_documented_keys():
    projection = backend_config_projection(synthetic_config())
    assert set(projection) == {
        "remote_paths",
        "singularity_images",
        "slurm",
        "resources",
        "fastsurfer",
    }
    assert projection["resources"]["workloads"]["fastsurfer_seg"]["cpus"] == 8
    assert projection["resources"]["workloads"]["fastsurfer_surf"]["mem"] == "48G"


def test_projection_is_identical_for_raw_and_hydrated_config():
    raw = synthetic_config()
    hydrated = copy.deepcopy(raw)
    hydrated["hpc"]["remote_paths"]["bids"] = "/srv/synthetic/project/bids"
    hydrated["hpc"]["remote_paths"]["fastsurfer"] = (
        "/srv/synthetic/project/derivatives/fastsurfer"
    )
    assert hash_payload(backend_config_projection(raw)) == hash_payload(
        backend_config_projection(hydrated)
    )


def test_unrelated_config_keys_do_not_change_the_hash():
    base = synthetic_config()
    noisy = copy.deepcopy(base)
    noisy["hpc"]["unrelated_block"] = {"anything": [1, 2, 3]}
    noisy["totally_other"] = "value"
    assert hash_payload(backend_config_projection(base)) == hash_payload(
        backend_config_projection(noisy)
    )


def test_legacy_slurm_keys_and_local_binds_are_never_read():
    base = synthetic_config()
    stripped = copy.deepcopy(base)
    for key in (
        "fastsurfer_partition",
        "fastsurfer_cpus",
        "fastsurfer_memory",
        "fastsurfer_time",
        "max_concurrent_jobs",
    ):
        stripped["hpc"]["slurm"].pop(key)
    stripped.pop("software")
    assert hash_payload(backend_config_projection(base)) == hash_payload(
        backend_config_projection(stripped)
    )


def test_file_group_falls_back_to_account_and_nothing_else():
    config = synthetic_config()
    del config["hpc"]["slurm"]["file_group"]
    spec = build_spec(
        config=config,
        stream=fs.FREESURFER_STREAM_CROSS_SECTIONAL,
        pipeline_version="2.6.1",
        image=synthetic_pin(),
        sessions=(synthetic_session(),),
        geometry_ledger_id="g",
        identity_ledger_id="i",
    )
    assert spec.group == spec.account == "synth_account"


def test_spec_does_not_alias_the_supplied_configuration():
    config = synthetic_config()
    spec = build_spec(
        config=config,
        stream=fs.FREESURFER_STREAM_CROSS_SECTIONAL,
        pipeline_version="2.6.1",
        image=synthetic_pin(),
        sessions=(synthetic_session(),),
        geometry_ledger_id="g",
        identity_ledger_id="i",
    )
    before = spec.spec_hash
    config["hpc"]["slurm"]["account"] = "someone_else"
    assert spec.spec_hash == before
    assert spec.account == "synth_account"


def test_every_config_refusal_is_collected_not_lost():
    config = synthetic_config()
    del config["hpc"]["slurm"]["account"]
    del config["hpc"]["resources"]["modules"]["container"]
    config["hpc"]["remote_paths"]["bids"] = "relative/path"
    config["hpc"]["resources"]["workloads"]["fastsurfer_seg"]["gpu"]["mem"] = "32X"
    with pytest.raises(SpecRefused) as excinfo:
        build_spec(
            config=config,
            stream=fs.FREESURFER_STREAM_CROSS_SECTIONAL,
            pipeline_version="2.6.1",
            image=synthetic_pin(),
            sessions=(synthetic_session(),),
            geometry_ledger_id="",
            identity_ledger_id="",
        )
    codes = _codes(excinfo.value)
    assert "config_key_missing" in codes
    assert "remote_path_invalid" in codes
    assert "stage_resource_invalid" in codes
    assert "ledger_approval_missing" in codes
    assert len(excinfo.value.refusals) >= 4


# ---------------------------------------------------------------------------
# Spec construction and hashing
# ---------------------------------------------------------------------------


def test_synthetic_spec_builds_and_round_trips():
    spec = synthetic_spec()
    assert spec.schema_version == SPEC_SCHEMA_VERSION
    assert spec.stream == fs.FREESURFER_STREAM_CROSS_SECTIONAL
    rebuilt = fs.FastSurferSpec.from_dict(spec.to_dict())
    assert rebuilt.spec_hash == spec.spec_hash


def test_session_hash_ignores_the_roster_and_the_notes():
    one = synthetic_spec(sessions=(synthetic_session(subject="sub-001"),))
    two = synthetic_spec(
        sessions=(
            synthetic_session(subject="sub-001"),
            synthetic_session(subject="sub-002"),
        )
    )
    assert (
        one.session_for("sub-001", "ses-01").session_hash
        == two.session_for("sub-001", "ses-01").session_hash
    )
    assert one.batch_hash != two.batch_hash


def test_session_hash_changes_when_that_session_changes():
    base = synthetic_spec(sessions=(synthetic_session(subject="sub-001"),))
    changed = synthetic_spec(
        sessions=(synthetic_session(subject="sub-001", run_count=1,
                                    single_run_exception=SingleRunException(
                                        approval_id="a", reason="r")),)
    )
    assert (
        base.session_for("sub-001", "ses-01").session_hash
        != changed.session_for("sub-001", "ses-01").session_hash
    )


def test_spec_hash_is_order_independent_for_sessions_and_notes():
    first = synthetic_spec(
        sessions=(
            synthetic_session(subject="sub-001"),
            synthetic_session(subject="sub-002"),
        )
    )
    second = synthetic_spec(
        sessions=(
            synthetic_session(subject="sub-002"),
            synthetic_session(subject="sub-001"),
        )
    )
    assert first.spec_hash == second.spec_hash


def test_spec_hash_changes_when_ordered_run_order_changes():
    base = synthetic_session()
    swapped = fs.T1Input(
        subject=base.subject,
        session=base.session,
        runs=(base.runs[1], base.runs[0]),
        average_relative_path=base.average_relative_path,
        average_sha256=base.average_sha256,
        averaging_method=base.averaging_method,
        provenance=dict(base.provenance),
        geometry_approval_id=base.geometry_approval_id,
        identity_approval_id=base.identity_approval_id,
        stream=base.stream,
        pipeline_version=base.pipeline_version,
    )
    assert synthetic_spec(sessions=(base,)).spec_hash != synthetic_spec(
        sessions=(swapped,)
    ).spec_hash


def test_spec_hash_changes_when_the_configuration_changes():
    assert synthetic_spec().spec_hash != synthetic_spec(
        config=synthetic_config(umask="022")
    ).spec_hash


def test_pipeline_version_must_equal_the_image_version():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(pipeline_version="2.6.1", pin=synthetic_pin(image_version="2.6.0"))
    assert "spec_version_mismatch" in _codes(excinfo.value)


def test_legacy_image_version_is_refused_even_though_the_old_table_allows_it():
    from neuconn_app.utils import hpc_resources as hr

    assert "2.5.4" in hr.FASTSURFER_DEVICE_SUPPORT
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(
            pipeline_version="2.5.4", pin=synthetic_pin(image_version="2.5.4")
        )
    assert "legacy_image_version" in _codes(excinfo.value)


def test_legacy_image_version_needs_an_explicit_exception_approval():
    spec = synthetic_spec(
        pipeline_version="2.5.4",
        pin=synthetic_pin(image_version="2.5.4"),
        sessions=(
            synthetic_session(pipeline_version="2.5.4"),
            synthetic_session(subject="sub-002", pipeline_version="2.5.4"),
        ),
        legacy_exception_approval_id="approval-legacy-001",
    )
    assert spec.pipeline_version == "2.5.4"


def test_spec_refuses_an_unsupported_stream():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(stream="longitudinal")
    assert "spec_stream_unsupported" in _codes(excinfo.value)


def test_spec_refuses_missing_ledger_approvals():
    with pytest.raises(SpecRefused) as excinfo:
        build_spec(
            config=synthetic_config(),
            stream=fs.FREESURFER_STREAM_CROSS_SECTIONAL,
            pipeline_version="2.6.1",
            image=synthetic_pin(),
            sessions=(synthetic_session(),),
            geometry_ledger_id="",
            identity_ledger_id="",
        )
    assert "ledger_approval_missing" in _codes(excinfo.value)


def test_spec_refuses_a_duplicate_session():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(sessions=(synthetic_session(), synthetic_session()))
    assert "t1_duplicate_session" in _codes(excinfo.value)


def test_spec_refuses_an_empty_session_list():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(sessions=())
    assert "t1_missing_runs" in _codes(excinfo.value)


def test_spec_from_dict_refuses_a_tampered_hash():
    payload = synthetic_spec().to_dict()
    payload["account"] = "someone_else"
    with pytest.raises(SpecRefused) as excinfo:
        fs.FastSurferSpec.from_dict(payload)
    assert "spec_hash_mismatch" in _codes(excinfo.value)


def test_spec_from_dict_refuses_an_unsupported_schema_version():
    payload = synthetic_spec().to_dict()
    payload["schema_version"] = SPEC_SCHEMA_VERSION + 1
    with pytest.raises(SpecRefused) as excinfo:
        fs.FastSurferSpec.from_dict(payload)
    assert "spec_schema_version_unsupported" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# T1 manifest rules
# ---------------------------------------------------------------------------


def test_multi_run_t1_input_is_accepted():
    session = synthetic_session(run_count=2)
    session.validate()
    assert len(session.source_hashes) == 2


def test_zero_run_t1_input_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_session(run_count=0).validate()
    assert "t1_missing_runs" in _codes(excinfo.value)


def test_single_run_without_an_exception_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_session(run_count=1).validate()
    assert "t1_single_run_unapproved" in _codes(excinfo.value)


def test_single_run_with_a_documented_exception_is_accepted():
    synthetic_session(
        run_count=1,
        single_run_exception=SingleRunException(
            approval_id="approval-single-001", reason="second run rejected by QC"
        ),
    ).validate()


def test_single_run_exception_without_an_approval_id_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_session(
            run_count=1, single_run_exception=SingleRunException(approval_id="", reason="why")
        ).validate()
    assert "t1_single_run_unapproved" in _codes(excinfo.value)


def test_duplicate_run_content_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_session(run_count=2, duplicate_content=True).validate()
    assert "t1_duplicate_run_content" in _codes(excinfo.value)


def test_duplicate_run_id_is_refused():
    base = synthetic_session(run_count=2)
    duplicated = fs.T1Run(
        run_id=base.runs[0].run_id,
        relative_path=base.runs[1].relative_path,
        sha256="9" * 64,
        identity_status=IDENTITY_APPROVED,
    )
    session = fs.T1Input(
        subject=base.subject,
        session=base.session,
        runs=(base.runs[0], duplicated),
        average_relative_path=base.average_relative_path,
        average_sha256=base.average_sha256,
        averaging_method=base.averaging_method,
        provenance=dict(base.provenance),
        geometry_approval_id=base.geometry_approval_id,
        identity_approval_id=base.identity_approval_id,
    )
    with pytest.raises(SpecRefused) as excinfo:
        session.validate()
    assert "t1_duplicate_run_id" in _codes(excinfo.value)


def test_omitted_identity_status_fails_closed():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_session(identity_status=None).validate()
    assert "t1_identity_status_missing" in _codes(excinfo.value)


def test_identity_status_never_defaults_to_approved_on_deserialisation():
    payload = synthetic_session().to_dict()
    for run in payload["runs"]:
        run.pop("identity_status")
    session = fs.T1Input.from_dict(payload)
    assert all(run.identity_status is None for run in session.runs)
    with pytest.raises(SpecRefused) as excinfo:
        session.validate()
    assert "t1_identity_status_missing" in _codes(excinfo.value)


def test_identity_review_flag_refuses_the_input():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_session(identity_status=IDENTITY_REVIEW_REQUIRED).validate()
    assert "t1_identity_review_required" in _codes(excinfo.value)


def test_identity_rejection_refuses_the_input():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_session(identity_status=IDENTITY_REJECTED).validate()
    assert "t1_identity_rejected" in _codes(excinfo.value)


def test_approved_run_with_leftover_identity_flags_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_session(identity_flags=("possible_swap",)).validate()
    assert "t1_identity_flags_unapproved" in _codes(excinfo.value)


def test_t1_path_must_start_with_the_session_anat_prefix():
    base = synthetic_session()
    session = fs.T1Input(
        subject=base.subject,
        session=base.session,
        runs=base.runs,
        average_relative_path="elsewhere/anat/other_T1w.nii.gz",
        average_sha256=base.average_sha256,
        averaging_method=base.averaging_method,
        provenance=dict(base.provenance),
        geometry_approval_id=base.geometry_approval_id,
        identity_approval_id=base.identity_approval_id,
    )
    with pytest.raises(SpecRefused) as excinfo:
        session.validate()
    assert "t1_path_prefix_invalid" in _codes(excinfo.value)


def test_run_path_must_start_with_the_session_anat_prefix():
    base = synthetic_session()
    bad_run = fs.T1Run(
        run_id=base.runs[0].run_id,
        relative_path="sub-999/ses-01/anat/x_T1w.nii.gz",
        sha256=base.runs[0].sha256,
        identity_status=IDENTITY_APPROVED,
    )
    session = fs.T1Input(
        subject=base.subject,
        session=base.session,
        runs=(bad_run, base.runs[1]),
        average_relative_path=base.average_relative_path,
        average_sha256=base.average_sha256,
        averaging_method=base.averaging_method,
        provenance=dict(base.provenance),
        geometry_approval_id=base.geometry_approval_id,
        identity_approval_id=base.identity_approval_id,
    )
    with pytest.raises(SpecRefused) as excinfo:
        session.validate()
    assert "t1_path_prefix_invalid" in _codes(excinfo.value)


def test_traversal_in_a_t1_path_is_refused():
    base = synthetic_session()
    session = fs.T1Input(
        subject=base.subject,
        session=base.session,
        runs=base.runs,
        average_relative_path="sub-001/ses-01/anat/../../outside_T1w.nii.gz",
        average_sha256=base.average_sha256,
        averaging_method=base.averaging_method,
        provenance=dict(base.provenance),
        geometry_approval_id=base.geometry_approval_id,
        identity_approval_id=base.identity_approval_id,
    )
    with pytest.raises(SpecRefused) as excinfo:
        session.validate()
    assert "t1_path_invalid" in _codes(excinfo.value)


def test_wrong_averaging_method_is_refused():
    base = synthetic_session()
    session = fs.T1Input(
        subject=base.subject,
        session=base.session,
        runs=base.runs,
        average_relative_path=base.average_relative_path,
        average_sha256=base.average_sha256,
        averaging_method="simple_mean",
        provenance=dict(base.provenance),
        geometry_approval_id=base.geometry_approval_id,
        identity_approval_id=base.identity_approval_id,
    )
    with pytest.raises(SpecRefused) as excinfo:
        session.validate()
    assert "t1_average_invalid" in _codes(excinfo.value)


def test_average_identical_to_one_run_is_refused():
    base = synthetic_session(run_count=2)
    session = fs.T1Input(
        subject=base.subject,
        session=base.session,
        runs=base.runs,
        average_relative_path=base.average_relative_path,
        average_sha256=base.runs[0].sha256,
        averaging_method=APPROVED_AVERAGING_METHOD,
        provenance=dict(base.provenance),
        geometry_approval_id=base.geometry_approval_id,
        identity_approval_id=base.identity_approval_id,
    )
    with pytest.raises(SpecRefused) as excinfo:
        session.validate()
    assert "t1_average_matches_single_run" in _codes(excinfo.value)


def test_incomplete_provenance_is_refused():
    base = synthetic_session()
    session = fs.T1Input(
        subject=base.subject,
        session=base.session,
        runs=base.runs,
        average_relative_path=base.average_relative_path,
        average_sha256=base.average_sha256,
        averaging_method=base.averaging_method,
        provenance={"tool": "averager"},
        geometry_approval_id=base.geometry_approval_id,
        identity_approval_id=base.identity_approval_id,
    )
    with pytest.raises(SpecRefused) as excinfo:
        session.validate()
    assert "t1_provenance_incomplete" in _codes(excinfo.value)


def test_missing_geometry_and_identity_approvals_are_refused():
    base = synthetic_session()
    session = fs.T1Input(
        subject=base.subject,
        session=base.session,
        runs=base.runs,
        average_relative_path=base.average_relative_path,
        average_sha256=base.average_sha256,
        averaging_method=base.averaging_method,
        provenance=dict(base.provenance),
        geometry_approval_id="",
        identity_approval_id="",
    )
    with pytest.raises(SpecRefused) as excinfo:
        session.validate()
    codes = _codes(excinfo.value)
    assert "geometry_approval_missing" in codes
    assert "identity_approval_missing" in codes


# ---------------------------------------------------------------------------
# Target pin versus verified evidence
# ---------------------------------------------------------------------------


def test_pin_placeholders_are_reported():
    pin = ImagePin(reference="", registry_digest="TODO", sif_sha256="", image_version="2.6.1")
    assert set(pin.placeholders()) == {"reference", "registry_digest", "sif_sha256"}
    assert pin.image_sha256 == ""


def test_capability_is_refused_without_evidence():
    with pytest.raises(SpecRefused) as excinfo:
        assert_image_capability(
            pin=synthetic_pin(),
            device="cuda",
            evidence=CapabilityEvidenceSet(),
            need_surfaces=False,
            need_nv=True,
            intent=INTENT_PLAN,
        )
    assert "capability_unverified" in _codes(excinfo.value)


def test_a_placeholder_pin_is_refused_in_every_intent():
    pin = ImagePin(
        reference="/srv/synthetic/software/fastsurfer-synth.sif",
        registry_digest="PLACEHOLDER",
        sif_sha256=SYNTH_SIF_SHA,
        image_version="2.6.1",
    )
    for intent in (INTENT_PLAN, INTENT_EXECUTE):
        with pytest.raises(SpecRefused) as excinfo:
            assert_image_capability(
                pin=pin,
                device="cuda",
                evidence=synthetic_evidence(),
                need_surfaces=False,
                need_nv=True,
                intent=intent,
            )
        assert "capability_unverified" in _codes(excinfo.value)


def test_capability_refuses_a_missing_nv_flag():
    with pytest.raises(SpecRefused) as excinfo:
        assert_image_capability(
            pin=synthetic_pin(),
            device="cuda",
            evidence=synthetic_evidence(supports_nv=False),
            need_surfaces=False,
            need_nv=True,
            intent=INTENT_PLAN,
        )
    assert "capability_nv_unsupported" in _codes(excinfo.value)


def test_capability_refuses_missing_surface_support():
    with pytest.raises(SpecRefused) as excinfo:
        assert_image_capability(
            pin=synthetic_pin(),
            device="cpu",
            evidence=synthetic_evidence(surfaces_supported=False),
            need_surfaces=True,
            need_nv=False,
            intent=INTENT_PLAN,
        )
    assert "capability_surfaces_unsupported" in _codes(excinfo.value)


def test_capability_refuses_an_sif_hash_mismatch():
    evidence = CapabilityEvidenceSet.of(
        ImageCapabilityEvidence(
            image_version="2.6.1",
            image_sha256=SYNTH_IMAGE_SHA,
            sif_sha256="0" * 64,
            device="cuda",
            supports_nv=True,
            surfaces_supported=True,
            verification_evidence_hash="c" * 64,
            evidence_kind=EVIDENCE_SYNTHETIC,
        )
    )
    with pytest.raises(SpecRefused) as excinfo:
        assert_image_capability(
            pin=synthetic_pin(),
            device="cuda",
            evidence=evidence,
            need_surfaces=False,
            need_nv=True,
            intent=INTENT_PLAN,
        )
    assert "capability_image_mismatch" in _codes(excinfo.value)


def test_capability_refuses_conflicting_evidence():
    first = ImageCapabilityEvidence(
        image_version="2.6.1",
        image_sha256=SYNTH_IMAGE_SHA,
        sif_sha256=SYNTH_SIF_SHA,
        device="cuda",
        supports_nv=True,
        surfaces_supported=True,
        verification_evidence_hash="c" * 64,
        evidence_kind=EVIDENCE_SYNTHETIC,
    )
    second = ImageCapabilityEvidence(
        image_version=first.image_version,
        image_sha256=first.image_sha256,
        sif_sha256=first.sif_sha256,
        device="cuda",
        supports_nv=True,
        surfaces_supported=True,
        verification_evidence_hash="e" * 64,
        evidence_kind=EVIDENCE_SYNTHETIC,
    )
    with pytest.raises(SpecRefused) as excinfo:
        assert_image_capability(
            pin=synthetic_pin(),
            device="cuda",
            evidence=CapabilityEvidenceSet.of(first, second),
            need_surfaces=False,
            need_nv=True,
            intent=INTENT_PLAN,
        )
    assert "capability_conflicting" in _codes(excinfo.value)


def test_capability_refuses_synthetic_evidence_for_real_execution():
    with pytest.raises(SpecRefused) as excinfo:
        assert_image_capability(
            pin=synthetic_pin(),
            device="cuda",
            evidence=synthetic_evidence(),
            need_surfaces=False,
            need_nv=True,
            intent=INTENT_EXECUTE,
        )
    assert "capability_evidence_not_recorded" in _codes(excinfo.value)


def test_capability_accepts_recorded_evidence_for_real_execution():
    record = assert_image_capability(
        pin=synthetic_pin(),
        device="cuda",
        evidence=synthetic_evidence(evidence_kind=EVIDENCE_RECORDED),
        need_surfaces=False,
        need_nv=True,
        intent=INTENT_EXECUTE,
    )
    assert record.is_synthetic is False


def test_capability_refuses_an_unknown_device_value():
    with pytest.raises(SpecRefused) as excinfo:
        assert_image_capability(
            pin=synthetic_pin(),
            device="mps",
            evidence=synthetic_evidence(),
            need_surfaces=False,
            need_nv=False,
            intent=INTENT_PLAN,
        )
    assert "capability_unknown_device" in _codes(excinfo.value)


def test_version_2_6_1_is_not_in_the_legacy_device_support_table():
    """The backend must never inherit a device assumption from hpc_resources."""

    from neuconn_app.utils import hpc_resources as hr

    assert "2.6.1" not in hr.FASTSURFER_DEVICE_SUPPORT
    assert hr.fastsurfer_device_values("fastsurfer-cu126-v2.6.1.sif") is None

    source = (REPO_ROOT / "neuconn_app" / "utils" / "fastsurfer_spec.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    referenced = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    }
    assert "FASTSURFER_DEVICE_SUPPORT" not in referenced
    assert "hpc_resources" not in referenced


# ---------------------------------------------------------------------------
# Pools
# ---------------------------------------------------------------------------


def test_unverified_pool_is_ineligible():
    pool = synthetic_pool(
        partition="p", device_class=DEVICE_CLASS_GPU, verified=False,
        gpu_model="M", gpu_count=1, gres="gpu:1",
    )
    codes = {refusal.code for refusal in pool.eligible(device_class=DEVICE_CLASS_GPU)}
    assert "pool_unverified" in codes


def test_pool_device_mismatch_is_refused():
    pool = synthetic_pool(partition="p", device_class=DEVICE_CLASS_CPU)
    codes = {refusal.code for refusal in pool.eligible(device_class=DEVICE_CLASS_GPU)}
    assert "pool_device_mismatch" in codes


def test_gpu_pool_without_gpu_nodes_is_refused():
    pool = synthetic_pool(
        partition="p", device_class=DEVICE_CLASS_GPU, gpu_model="", gpu_count=0, gres="gpu:1"
    )
    codes = {refusal.code for refusal in pool.eligible(device_class=DEVICE_CLASS_GPU)}
    assert "pool_no_eligible_nodes" in codes


def test_gpu_pool_without_gres_is_refused():
    pool = synthetic_pool(
        partition="p", device_class=DEVICE_CLASS_GPU, gpu_model="M", gpu_count=1, gres=""
    )
    codes = {refusal.code for refusal in pool.eligible(device_class=DEVICE_CLASS_GPU)}
    assert "pool_gres_missing" in codes


def test_gpu_pool_with_a_malformed_gres_is_refused():
    pool = synthetic_pool(
        partition="p", device_class=DEVICE_CLASS_GPU, gpu_model="M", gpu_count=1,
        gres="gpu",
    )
    codes = {refusal.code for refusal in pool.eligible(device_class=DEVICE_CLASS_GPU)}
    assert "pool_gres_invalid" in codes


def test_pool_reports_gpu_models_and_accepts_a_valid_gres():
    pool = synthetic_pool(
        partition="p", device_class=DEVICE_CLASS_GPU, gpu_model="SynthGPU-A",
        gpu_count=2, gres="gpu:1",
    )
    assert pool.gpu_models == ("SynthGPU-A",)
    assert pool.total_gpus == 4
    assert pool.eligible(device_class=DEVICE_CLASS_GPU) == ()


def test_a_malformed_partition_label_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_pool(partition="bad partition", device_class=DEVICE_CLASS_CPU)
    assert "spec_field_invalid" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# Stage resources and extra arguments
# ---------------------------------------------------------------------------


def test_stage_resources_come_from_hpc_resources_workloads():
    spec = synthetic_spec()
    seg = spec.stage("seg")
    assert seg.workload_key == "fastsurfer_seg"
    assert (seg.cpus, seg.memory, seg.time_limit) == (8, "32G", "02:00:00")
    assert seg.max_concurrent == 4
    assert spec.stage("surf").max_concurrent == 3


def test_stage_device_class_is_structural_and_ignores_config_device():
    spec = synthetic_spec()
    assert spec.stage("seg").device_class == DEVICE_CLASS_GPU
    assert spec.stage("surf").device_class == DEVICE_CLASS_CPU


def test_malformed_memory_is_refused():
    config = synthetic_config(seg_mem="32X")
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(config=config)
    assert "stage_resource_invalid" in _codes(excinfo.value)


def test_missing_max_concurrent_is_refused():
    config = synthetic_config()
    del config["hpc"]["resources"]["workloads"]["fastsurfer_seg"]["max_concurrent"]
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(config=config)
    assert "config_key_missing" in _codes(excinfo.value)


@pytest.mark.parametrize(
    "flag", ["--seg_only", "--surf_only", "--sd", "--sid", "--t1", "--fs_license", "--device"]
)
def test_reserved_flags_are_refused_in_extra_args(flag: str):
    config = synthetic_config(seg_extra_args=(flag, "x"))
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(config=config)
    assert "stage_command_invalid" in _codes(excinfo.value)


@pytest.mark.parametrize("flag", ["--surf", "--seg_input"])
def test_invented_flags_are_refused_in_extra_args(flag: str):
    config = synthetic_config(surf_extra_args=(flag, "x"))
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(config=config)
    assert "stage_command_invalid" in _codes(excinfo.value)


def test_missing_entrypoint_is_refused():
    config = synthetic_config(entrypoint="")
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(config=config)
    assert "config_key_missing" in _codes(excinfo.value)


def test_a_pool_must_be_configured_for_every_stage():
    config = synthetic_config()
    config["hpc"]["resources"]["cpu_partitions"] = []
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(config=config)
    assert "pool_not_configured" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# Refusal-code discipline
# ---------------------------------------------------------------------------


def _code_literals() -> set:
    used: set = set()
    for name in BACKEND_MODULES:
        source = (REPO_ROOT / "neuconn_app" / "utils" / name).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            is_add = isinstance(func, ast.Attribute) and func.attr == "add"
            is_refuse = isinstance(func, ast.Name) and func.id == "_refuse"
            if is_add or is_refuse:
                if node.args and isinstance(node.args[0], ast.Constant):
                    value = node.args[0].value
                    if isinstance(value, str):
                        used.add(value)
            for keyword in node.keywords:
                if (
                    keyword.arg == "code"
                    and isinstance(keyword.value, ast.Constant)
                    and isinstance(keyword.value.value, str)
                ):
                    used.add(keyword.value.value)
    return used


def test_every_emitted_refusal_code_is_declared():
    used = _code_literals()
    # ``add`` is also used for non-code collections; keep only snake_case tokens.
    candidates = {code for code in used if code in fs.REFUSAL_CODES or "_" in code}
    unknown = {
        code
        for code in candidates
        if code not in fs.REFUSAL_CODES
        and code not in {"pool_exclusions", "task_key", "stage"}
    }
    assert unknown == set(), unknown


def test_no_declared_refusal_code_is_unused():
    used = _code_literals()
    declared = set(fs.REFUSAL_CODES)
    # A code may also be produced by a mapping of upstream refusals; those are
    # still emitted through ``add`` / ``Refusal(code=...)`` literals.
    assert declared - used == set(), declared - used


def test_no_backend_function_carries_an_unused_parameter():
    unused = []
    for name in BACKEND_MODULES:
        tree = ast.parse((REPO_ROOT / "neuconn_app" / "utils" / name).read_text(
            encoding="utf-8"
        ))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            names = [
                arg.arg
                for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs
                if arg.arg not in ("self", "cls")
            ]
            used = {item.id for item in ast.walk(node) if isinstance(item, ast.Name)}
            used |= {
                item.attr for item in ast.walk(node) if isinstance(item, ast.Attribute)
            }
            unused.extend(
                f"{name}:{node.name}() -> {candidate}"
                for candidate in names
                if candidate not in used
            )
    assert unused == [], unused


def test_no_declared_blocked_reason_is_unused():
    from neuconn_app.utils import fastsurfer_scheduler as sch

    source = (REPO_ROOT / "neuconn_app" / "utils" / "fastsurfer_scheduler.py").read_text(
        encoding="utf-8"
    )
    missing = [reason for reason in sch.BLOCKED_REASONS if f'"{reason}"' not in source]
    assert missing == [], missing


def test_refusal_codes_are_validated():
    with pytest.raises(fs.FastSurferError):
        Refusal(code="not_a_real_code", message="x")
