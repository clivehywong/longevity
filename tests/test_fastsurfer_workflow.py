"""Stage-2a tests for the FastSurfer cohort, image pin and spec wrapper.

Everything is synthetic: no real subject, path, cluster, image or identity
ledger is named, and no HPC connection exists in this file.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import fastsurfer_workflow as wf  # noqa: E402
from neuconn_app.utils.fastsurfer_spec import (  # noqa: E402
    INTENT_EXECUTE,
    INTENT_PLAN,
    SpecRefused,
    backend_config_projection,
)
from tests.fastsurfer_adapter_fixtures import (  # noqa: E402
    SYNTH_INDEX_DIGEST,
    SYNTH_MANIFEST_DIGEST,
    SYNTH_PREP_BIDS_ROOT,
    adaptive_config,
    adaptive_pin,
    adaptive_sessions,
    adaptive_spec,
    make_bids_tree,
)

CONFIG_DIR = REPO_ROOT / "neuconn_app" / "config"


def _codes(exc) -> set:
    return set(exc.codes)


# ---------------------------------------------------------------------------
# Image metadata and pin
# ---------------------------------------------------------------------------


def test_image_metadata_reads_the_configured_block():
    metadata = wf.ImageMetadata.from_config(adaptive_config())
    assert metadata.reference == "docker://deepmi/fastsurfer:cu126-v2.6.1"
    assert metadata.image_version == "2.6.1"
    assert metadata.registry_index_digest == SYNTH_INDEX_DIGEST
    assert metadata.manifest_digest == SYNTH_MANIFEST_DIGEST
    assert metadata.manifest_platform == "linux/amd64"


def test_image_metadata_tag_comes_from_the_reference():
    assert wf.ImageMetadata.from_config(adaptive_config()).tag == "cu126-v2.6.1"


def test_image_metadata_requires_the_block():
    config = adaptive_config()
    del config["hpc"]["fastsurfer"]["image"]
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.ImageMetadata.from_config(config)
    assert "image_metadata_missing" in _codes(excinfo.value)


def test_image_metadata_requires_a_reference():
    config = adaptive_config()
    config["hpc"]["fastsurfer"]["image"]["reference"] = ""
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.ImageMetadata.from_config(config)
    assert "image_metadata_missing" in _codes(excinfo.value)


def test_image_metadata_requires_both_digests():
    config = adaptive_config()
    config["hpc"]["fastsurfer"]["image"]["manifest_digest"] = ""
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.ImageMetadata.from_config(config)
    assert "image_metadata_missing" in _codes(excinfo.value)


def test_image_metadata_rejects_a_malformed_digest():
    config = adaptive_config()
    config["hpc"]["fastsurfer"]["image"]["manifest_digest"] = "sha256:abc"
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.ImageMetadata.from_config(config)
    assert "image_metadata_invalid" in _codes(excinfo.value)


def test_image_metadata_rejects_identical_index_and_manifest_digests():
    config = adaptive_config()
    config["hpc"]["fastsurfer"]["image"]["manifest_digest"] = SYNTH_INDEX_DIGEST
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.ImageMetadata.from_config(config)
    assert "image_digest_confusion" in _codes(excinfo.value)


def test_pin_uses_the_manifest_digest_by_default():
    pin = adaptive_pin()
    assert pin.registry_digest == SYNTH_MANIFEST_DIGEST


def test_pin_can_pin_the_registry_index_digest():
    pin = wf.build_image_pin(
        config=adaptive_config(),
        sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
        sif_sha256="b" * 64,
        digest_kind="index",
    )
    assert pin.registry_digest == SYNTH_INDEX_DIGEST


def test_pin_rejects_an_unknown_digest_kind():
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.build_image_pin(
            config=adaptive_config(),
            sif_path="/srv/x.sif",
            sif_sha256="b" * 64,
            digest_kind="sif",
        )
    assert "image_metadata_invalid" in _codes(excinfo.value)


def test_pin_requires_a_sif_hash_for_a_real_intent():
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.build_image_pin(
            config=adaptive_config(),
            sif_path="/srv/x.sif",
            sif_sha256="",
            intent=INTENT_EXECUTE,
        )
    assert "image_sif_hash_required" in _codes(excinfo.value)


def test_pin_allows_a_missing_sif_hash_for_a_plan_intent():
    pin = wf.build_image_pin(
        config=adaptive_config(), sif_path="/srv/x.sif", intent=INTENT_PLAN
    )
    assert pin.sif_sha256 == ""
    assert "sif_sha256" in pin.placeholders()


def test_pin_refuses_a_sif_hash_equal_to_the_registry_digest():
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.build_image_pin(
            config=adaptive_config(),
            sif_path="/srv/x.sif",
            sif_sha256=SYNTH_MANIFEST_DIGEST.split(":", 1)[1],
        )
    assert "image_digest_confusion" in _codes(excinfo.value)


def test_pin_refuses_a_sif_hash_equal_to_the_index_digest():
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.build_image_pin(
            config=adaptive_config(),
            sif_path="/srv/x.sif",
            sif_sha256=SYNTH_INDEX_DIGEST.split(":", 1)[1],
        )
    assert "image_digest_confusion" in _codes(excinfo.value)


def test_pin_refuses_a_relative_sif_path():
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.build_image_pin(config=adaptive_config(), sif_path="software/x.sif")
    assert "image_metadata_invalid" in _codes(excinfo.value)


def test_pin_refuses_a_tilde_sif_path():
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.build_image_pin(config=adaptive_config(), sif_path="~/software/x.sif")
    assert "image_metadata_invalid" in _codes(excinfo.value)


def test_pin_reference_is_the_sif_path_not_the_docker_reference():
    pin = adaptive_pin()
    assert pin.reference.endswith(".sif")
    assert not pin.reference.startswith("docker://")


def test_projection_does_not_mutate_the_supplied_config():
    config = adaptive_config()
    before = json.dumps(config, sort_keys=True)
    wf.project_config_for_run(config, sif_path="/srv/other/fastsurfer.sif")
    assert json.dumps(config, sort_keys=True) == before


def test_projection_sets_the_image_path_and_bids_root():
    projected = wf.project_config_for_run(
        adaptive_config(),
        sif_path="/srv/other/fastsurfer.sif",
        bids_root="/srv/work/prep/bids",
    )
    assert projected["hpc"]["singularity_images"]["fastsurfer"] == (
        "/srv/other/fastsurfer.sif"
    )
    assert projected["hpc"]["remote_paths"]["bids"] == "/srv/work/prep/bids"


def test_projection_changes_only_the_projected_keys():
    config = adaptive_config()
    projected = wf.project_config_for_run(
        config, sif_path="/srv/other/fastsurfer.sif", bids_root="/srv/work/prep/bids"
    )
    before = backend_config_projection(config)
    after = backend_config_projection(projected)
    differing = {key for key in before if before[key] != after[key]}
    assert differing == {"singularity_images", "remote_paths"}


def test_shipped_configs_carry_the_additive_block():
    for name in ("default_config.yaml", "longevity_config.yaml"):
        document = yaml.safe_load((CONFIG_DIR / name).read_text(encoding="utf-8"))
        block = document["hpc"]["fastsurfer"]
        assert block["entrypoint"] == "run_fastsurfer.sh"
        assert block["seg_extra_args"] == []
        assert block["surf_extra_args"] == []
        image = block["image"]
        assert image["reference"] == "docker://deepmi/fastsurfer:cu126-v2.6.1"
        assert image["image_version"] == "2.6.1"
        assert image["registry_index_digest"] == (
            "sha256:d0a8afc6bd7f1156411836b6b1aa34f48ea22dfba695f783846ee748bda502ef"
        )
        assert image["manifest_digest"] == (
            "sha256:00c6f6e126f203f9d9e6b254a96634c7d2dd7f62bc54a4cec2a6b6ae2063f917"
        )
        assert image["manifest_platform"] == "linux/amd64"
        tool = block["t1_tool"]
        assert tool["method"] == "fsl_flirt_fslmerge_mean"
        assert tool["module"] == "fsl/6.0.7"
        assert tool["fsm_version_note"] == "verified module name from HPC skill"


def test_shipped_block_duplicates_no_resource_key():
    for name in ("default_config.yaml", "longevity_config.yaml"):
        document = yaml.safe_load((CONFIG_DIR / name).read_text(encoding="utf-8"))
        block = document["hpc"]["fastsurfer"]
        forbidden = {
            "cpus",
            "mem",
            "memory",
            "time",
            "time_limit",
            "max_concurrent",
            "pools",
            "partitions",
            "modules",
            "gpu_partitions",
            "cpu_partitions",
            "allowed_partitions",
        }
        assert forbidden.isdisjoint(block)
        assert forbidden.isdisjoint(block["image"])
        assert forbidden.isdisjoint(block["t1_tool"])


def test_legacy_keys_are_untouched_in_the_project_config():
    document = yaml.safe_load(
        (CONFIG_DIR / "longevity_config.yaml").read_text(encoding="utf-8")
    )
    assert document["hpc"]["singularity_images"]["fastsurfer"].endswith(
        "fastsurfer-cu128-v2.5.4.sif"
    )
    slurm = document["hpc"]["slurm"]
    assert slurm["fastsurfer_partition"] == "shared_gpu_l40"
    assert slurm["fastsurfer_cpus"] == 8
    assert slurm["fastsurfer_memory"] == "32GB"
    assert slurm["fastsurfer_time"] == "04:00:00"


# ---------------------------------------------------------------------------
# Identity normalisation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("approved", "approved"),
        ("  APPROVED  ", "approved"),
        ("Approve", "approved"),
        ("review", "review_required"),
        ("review_required", "review_required"),
        ("NEEDS_REVIEW", "review_required"),
        ("rejected", "rejected"),
        ("REJECTED", "rejected"),
        ("Reject", "rejected"),
        ("", "unknown"),
        ("maybe", "unknown"),
        ("REVIEW_REQUIRED ", "review_required"),
    ],
)
def test_identity_status_normalisation(raw, expected):
    assert wf.normalize_identity_status(raw) == expected


def test_identity_status_unknown_is_not_a_known_status():
    assert wf.normalize_identity_status("pending") == wf.IDENTITY_UNKNOWN


# ---------------------------------------------------------------------------
# Cohort inventory
# ---------------------------------------------------------------------------


def _participants(*subjects):
    return [{"participant_id": subject, "group": "control"} for subject in subjects]


def _identity(subject, session, status="approved", **extra):
    record = {"subject": subject, "session": session, "status": status}
    record.update(extra)
    return record


def test_cohort_includes_approved_two_session_subjects(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[
            _identity("sub-001", "ses-01"),
            _identity("sub-001", "ses-02"),
        ],
    )
    assert inventory.session_keys() == (
        ("sub-001", "ses-01"),
        ("sub-001", "ses-02"),
    )
    assert inventory.refusals == ()


def test_cohort_entries_record_bids_path_and_group(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=[{"participant_id": "001", "group": "intervention"}],
        identity_records=[
            _identity("sub-001", "ses-01"),
            _identity("sub-001", "ses-02"),
        ],
    )
    entry = inventory.included[0]
    assert entry.bids_path == "sub-001/ses-01"
    assert entry.group == "intervention"
    assert entry.present_on_disk is True


def test_cohort_refuses_an_absent_session(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01",)})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=[
            {"participant_id": "001", "session": "ses-01"},
            {"participant_id": "001", "session": "ses-02"},
        ],
        identity_records=[_identity("sub-001", "ses-01")],
        require_two_sessions=False,
    )
    assert "cohort_session_absent" in {refusal.code for refusal in inventory.refusals}
    assert inventory.session_keys() == (("sub-001", "ses-01"),)


def test_cohort_refuses_an_excluded_subject(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        exclusions=["sub-001"],
        identity_records=[
            _identity("sub-001", "ses-01"),
            _identity("sub-001", "ses-02"),
        ],
    )
    assert inventory.included == ()
    assert {refusal.code for refusal in inventory.refusals} == {
        "cohort_subject_excluded"
    }


def test_cohort_refuses_an_excluded_session_only(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        exclusions=["sub-001/ses-02"],
        identity_records=[
            _identity("sub-001", "ses-01"),
            _identity("sub-001", "ses-02"),
        ],
    )
    assert inventory.session_keys() == (("sub-001", "ses-01"),)


def test_cohort_refuses_a_review_required_session(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[
            _identity("sub-001", "ses-01", status="review_required"),
            _identity("sub-001", "ses-02"),
        ],
    )
    assert inventory.session_keys() == (("sub-001", "ses-02"),)
    assert "cohort_identity_review_required" in {
        refusal.code for refusal in inventory.refusals
    }


def test_cohort_refuses_a_session_without_an_identity_record(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[_identity("sub-001", "ses-01")],
    )
    assert inventory.session_keys() == (("sub-001", "ses-01"),)
    assert "cohort_identity_status_missing" in {
        refusal.code for refusal in inventory.refusals
    }


def test_cohort_refuses_an_approved_session_that_still_carries_flags(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[
            _identity("sub-001", "ses-01", flags=["possible_swap"]),
            _identity("sub-001", "ses-02"),
        ],
    )
    assert inventory.session_keys() == (("sub-001", "ses-02"),)


@pytest.mark.parametrize("spelling", ["rejected", "REJECTED", "Reject", " reject "])
def test_cohort_rejected_aliases_are_never_overridden_by_a_pilot(tmp_path, spelling):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[
            _identity("sub-001", "ses-01", status=spelling),
            _identity("sub-001", "ses-02"),
        ],
        pilot_includes=[
            {
                "subject": "sub-001",
                "session": "ses-01",
                "approval_id": "pilot-1",
                "reason": "operator asked for it",
            }
        ],
    )
    assert ("sub-001", "ses-01") not in inventory.session_keys()
    assert "cohort_identity_rejected" in {
        refusal.code for refusal in inventory.refusals
    }


def test_subject_level_rejected_overrides_a_session_level_approved(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[
            _identity("sub-001", "ses-01", status="approved"),
            _identity("sub-001", "ses-02", status="approved"),
            {"subject": "sub-001", "status": "rejected"},
        ],
        pilot_includes=[
            {
                "subject": "sub-001",
                "session": "ses-01",
                "approval_id": "pilot-1",
                "reason": "try anyway",
            }
        ],
    )
    assert inventory.included == ()
    assert "cohort_identity_rejected" in {
        refusal.code for refusal in inventory.refusals
    }


def test_conflicting_statuses_are_not_overridable(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[
            _identity("sub-001", "ses-01", status="approved"),
            _identity("sub-001", "ses-01", status="review_required"),
            _identity("sub-001", "ses-02"),
        ],
        pilot_includes=[
            {
                "subject": "sub-001",
                "session": "ses-01",
                "approval_id": "pilot-1",
                "reason": "try anyway",
            }
        ],
    )
    assert ("sub-001", "ses-01") not in inventory.session_keys()
    assert "cohort_identity_conflict" in {
        refusal.code for refusal in inventory.refusals
    }


def test_an_unknown_status_is_not_overridable(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[
            _identity("sub-001", "ses-01", status="maybe"),
            _identity("sub-001", "ses-02"),
        ],
        pilot_includes=[
            {
                "subject": "sub-001",
                "session": "ses-01",
                "approval_id": "pilot-1",
                "reason": "try anyway",
            }
        ],
    )
    assert ("sub-001", "ses-01") not in inventory.session_keys()
    assert "cohort_identity_unknown" in {
        refusal.code for refusal in inventory.refusals
    }


def test_a_single_clean_review_required_is_overridable(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[
            _identity("sub-001", "ses-01", status="needs_review"),
            _identity("sub-001", "ses-02"),
        ],
        pilot_includes=[
            {
                "subject": "sub-001",
                "session": "ses-01",
                "approval_id": "pilot-1",
                "reason": "documented pilot case",
            }
        ],
    )
    assert ("sub-001", "ses-01") in inventory.session_keys()


def test_cohort_pilot_overrides_a_review_required_session(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[
            _identity("sub-001", "ses-01", status="review_required"),
            _identity("sub-001", "ses-02"),
        ],
        pilot_includes=[
            {
                "subject": "sub-001",
                "session": "ses-01",
                "approval_id": "pilot-1",
                "reason": "documented pilot case",
            }
        ],
    )
    overridden = [
        refusal
        for refusal in inventory.refusals
        if refusal.details.get("overridden_by_pilot") == "pilot-1"
    ]
    assert overridden


def test_cohort_pilot_entry_requires_an_approval_id(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[
            _identity("sub-001", "ses-01", status="review_required"),
            _identity("sub-001", "ses-02"),
        ],
        pilot_includes=[
            {"subject": "sub-001", "session": "ses-01", "reason": "no approval"}
        ],
    )
    assert ("sub-001", "ses-01") not in inventory.session_keys()
    assert "cohort_pilot_approval_missing" in {
        refusal.code for refusal in inventory.refusals
    }


def test_cohort_pilot_entry_requires_a_reason(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[
            _identity("sub-001", "ses-01", status="review_required"),
            _identity("sub-001", "ses-02"),
        ],
        pilot_includes=[
            {"subject": "sub-001", "session": "ses-01", "approval_id": "pilot-1"}
        ],
    )
    assert ("sub-001", "ses-01") not in inventory.session_keys()


def test_cohort_excludes_a_single_session_subject_by_default(tmp_path):
    make_bids_tree(tmp_path, {"sub-002": ("ses-01",)})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("002"),
        identity_records=[_identity("sub-002", "ses-01")],
    )
    assert inventory.included == ()
    assert "cohort_single_session_unapproved" in {
        refusal.code for refusal in inventory.refusals
    }


def test_cohort_single_session_subject_needs_a_pilot_approval(tmp_path):
    make_bids_tree(tmp_path, {"sub-002": ("ses-01",)})
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("002"),
        identity_records=[_identity("sub-002", "ses-01")],
        pilot_includes=[
            {
                "subject": "sub-002",
                "session": "ses-01",
                "approval_id": "pilot-2",
                "reason": "single-session pilot",
            }
        ],
    )
    assert inventory.session_keys() == (("sub-002", "ses-01"),)


def test_cohort_reads_a_csv_participants_table(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    table = tmp_path / "participants.csv"
    with table.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["participant_id", "group"])
        writer.writerow(["001", "control"])
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=table,
        identity_records=[
            _identity("sub-001", "ses-01"),
            _identity("sub-001", "ses-02"),
        ],
    )
    assert inventory.session_keys() == (
        ("sub-001", "ses-01"),
        ("sub-001", "ses-02"),
    )


def test_cohort_refuses_an_unreadable_csv(tmp_path):
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.build_cohort_inventory(
            bids_root=tmp_path, participants=tmp_path / "missing.csv"
        )
    assert "cohort_participants_unreadable" in _codes(excinfo.value)


def test_cohort_refuses_a_row_without_a_subject(tmp_path):
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.build_cohort_inventory(bids_root=tmp_path, participants=[{"group": "x"}])
    assert "cohort_row_invalid" in _codes(excinfo.value)


def test_cohort_roster_comes_only_from_the_supplied_table(tmp_path):
    make_bids_tree(
        tmp_path, {"sub-001": ("ses-01", "ses-02"), "sub-002": ("ses-01", "ses-02")}
    )
    inventory = wf.build_cohort_inventory(
        bids_root=tmp_path,
        participants=_participants("001"),
        identity_records=[
            _identity("sub-001", "ses-01"),
            _identity("sub-001", "ses-02"),
        ],
    )
    assert all(entry.subject == "sub-001" for entry in inventory.entries)


def test_cohort_refuses_a_non_mapping_row(tmp_path):
    with pytest.raises(wf.WorkflowRefused) as excinfo:
        wf.build_cohort_inventory(bids_root=tmp_path, participants=["sub-001"])
    assert "cohort_row_invalid" in _codes(excinfo.value)


def test_inventory_hash_is_stable_and_roster_specific(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01", "ses-02")})
    records = [_identity("sub-001", "ses-01"), _identity("sub-001", "ses-02")]
    first = wf.build_cohort_inventory(
        bids_root=tmp_path, participants=_participants("001"), identity_records=records
    )
    second = wf.build_cohort_inventory(
        bids_root=tmp_path, participants=_participants("001"), identity_records=records
    )
    assert first.inventory_hash == second.inventory_hash
    assert len(first.inventory_hash) == 64


# ---------------------------------------------------------------------------
# Spec wrapper and roster precheck
# ---------------------------------------------------------------------------


def test_build_spec_projects_the_pinned_image_path():
    spec = adaptive_spec()
    assert spec.remote.image_path.endswith(".sif")
    assert spec.image.reference == spec.remote.image_path


def test_build_spec_uses_the_preparation_bids_root():
    spec = adaptive_spec()
    assert spec.remote.bids_root == SYNTH_PREP_BIDS_ROOT
    assert not spec.remote.bids_root.startswith("/srv/synthetic/project/bids")


def test_build_spec_uses_the_pin_version():
    spec = adaptive_spec()
    assert spec.pipeline_version == spec.image.image_version == "2.6.1"


def test_build_spec_keeps_the_legacy_config_untouched():
    config = adaptive_config()
    before = json.dumps(config, sort_keys=True)
    adaptive_spec(config=config)
    assert json.dumps(config, sort_keys=True) == before


def test_roster_session_keys_are_sorted():
    spec = adaptive_spec()
    assert wf.roster_session_keys(spec) == tuple(
        sorted(session.session_id for session in spec.sessions)
    )


def test_assert_same_roster_passes_for_the_same_roster():
    spec = adaptive_spec()
    wf.assert_same_roster(
        spec=spec,
        expected_batch_hash=spec.batch_hash,
        expected_session_keys=wf.roster_session_keys(spec),
    )


def test_assert_same_roster_names_an_added_session():
    spec = adaptive_spec()
    with pytest.raises(SpecRefused) as excinfo:
        wf.assert_same_roster(
            spec=spec, expected_session_keys=["sub-001/ses-01", "sub-009/ses-01"]
        )
    refusal = excinfo.value.refusals[0]
    assert refusal.code == "spec_hash_mismatch"
    assert "immutable" in refusal.message
    assert refusal.details["added"] == ["sub-002/ses-01"]
    assert refusal.details["removed"] == ["sub-009/ses-01"]


def test_assert_same_roster_detects_a_batch_hash_change():
    spec = adaptive_spec()
    with pytest.raises(SpecRefused) as excinfo:
        wf.assert_same_roster(spec=spec, expected_batch_hash="0" * 64)
    assert excinfo.value.codes == ("spec_hash_mismatch",)
    assert "stale_state" not in excinfo.value.codes


def test_roster_change_changes_the_batch_hash():
    one = adaptive_spec(sessions=adaptive_sessions(("sub-001",)))
    two = adaptive_spec(sessions=adaptive_sessions(("sub-001", "sub-002")))
    assert one.batch_hash != two.batch_hash


def test_adding_a_session_never_moves_an_existing_session_root():
    one = adaptive_spec(sessions=adaptive_sessions(("sub-001",)))
    two = adaptive_spec(sessions=adaptive_sessions(("sub-001", "sub-002")))
    assert one.sessions[0].session_hash == two.sessions[0].session_hash


def test_facade_reexports_the_focused_modules():
    assert wf.T1_PREP_METHOD == "fsl_flirt_fslmerge_mean"
    assert wf.HSVS_FINAL_FILES
    assert wf.build_t1_prep_plan is not None
    assert wf.evaluate_fastsurfer_qc is not None
