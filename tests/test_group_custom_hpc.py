"""Focused tests for the custom-voxel HPC **dry-run planner** (Stage 3B).

Every test is dry-run only: the tests inspect the exact commands and assert
that **no** job is submitted, **no** connection is opened, **no** upload
happens and **no** log or script is written.  A sentinel connection and
monkeypatched preflight/upload seams prove that the research gate and the
dry-run-only refusal run **before** anything could touch the cluster.

No live test, no real data, no real path: only synthetic ``tmp_path`` fixtures.
"""

from __future__ import annotations

import importlib.util
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import group_custom_hpc as planner  # noqa: E402
from neuconn_app.utils.group_custom_hpc import (  # noqa: E402
    CUSTOM_VOXEL_KIND,
    OPTIONAL_UPLOAD_KEYS,
    REQUIRED_UPLOAD_KEYS,
    CustomVoxelHPCError,
    build_backend_command,
    build_preflight_commands,
    build_upload_plan,
    enforce_research_gate,
    generate_slurm_script,
    prepare_custom_voxel_submission,
    remote_capability_preflight,
    submission_to_json,
    upload_required_inputs,
    validate_output_paths,
)
from neuconn_app.utils.group_ptfce_adapter import PINNED_PTFCE_VERSION  # noqa: E402

WRAPPER = REPO_ROOT / "script" / "hpc_submit_group_level.py"
BACKEND = REPO_ROOT / "script" / "group_custom_voxel_stats.py"

PRE, POST = "ses-01", "ses-02"
REMOTE_DIR = "/remote/uploads"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


backend = _load_module("group_custom_voxel_stats_planner_tests", BACKEND)
wrapper = _load_module("hpc_submit_group_level_planner_tests", WRAPPER)


# ---------------------------------------------------------------------------
# Synthetic fixtures
# ---------------------------------------------------------------------------


def pooled_spec_payload(**kwargs) -> dict:
    payload = {
        "schema_version": "group-model-spec/1",
        "response_unit": "delta",
        "estimator": "pooled_delta_t",
        "inference": "none",
        "alpha": 0.05,
        "identifiers": {
            "subject": "participant_id",
            "session": "session_id",
            "map_id": "map_id",
            "session_pair": [PRE, POST],
        },
        "grouping": {
            "variable": "group",
            "levels": ["Control", "Walking"],
            "reference": "Control",
        },
        "main_effects": ["group"],
        "contrasts": [
            {
                "name": "walking_vs_control",
                "kind": "group",
                "cells": [
                    {"levels": [["group", "Walking"]], "weight": 1.0},
                    {"levels": [["group", "Control"]], "weight": -1.0},
                ],
            }
        ],
    }
    payload.update(kwargs)
    return payload


def mixedlm_spec_payload(**kwargs) -> dict:
    payload = pooled_spec_payload(
        response_unit="session",
        estimator="mixedlm",
        main_effects=["group", "session_id"],
        random_intercept={"grouping": "participant_id"},
        contrasts=[
            {
                "name": "walking_vs_control",
                "kind": "group",
                "cells": [
                    {"levels": [["group", "Walking"]], "weight": 1.0},
                    {"levels": [["group", "Control"]], "weight": -1.0},
                ],
            },
            {
                "name": "post_vs_pre",
                "kind": "session",
                "cells": [
                    {"levels": [["session_id", POST]], "weight": 1.0},
                    {"levels": [["session_id", PRE]], "weight": -1.0},
                ],
            },
        ],
    )
    payload.update(kwargs)
    return payload


def make_inputs(tmp_path: Path, *, spec: dict | None = None) -> dict[str, str]:
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(
        json.dumps(spec if spec is not None else pooled_spec_payload()),
        encoding="utf-8",
    )
    manifest = tmp_path / "manifest.tsv"
    manifest.write_text("participant_id\tsession_id\tmap_id\tpath\n", encoding="utf-8")
    participants = tmp_path / "participants.tsv"
    participants.write_text("participant_id\tgroup\n", encoding="utf-8")
    mask = tmp_path / "mask.nii.gz"
    mask.write_bytes(b"\x1f\x8b\x08\x00binary-mask-bytes")
    return {
        "spec": str(spec_file),
        "map_manifest": str(manifest),
        "participants": str(participants),
        "mask": str(mask),
        "output": "/remote/derivatives/connectivity/custom/run",
        "allowed_derivatives_root": "/remote/derivatives",
    }


def base_options(tmp_path: Path, *, spec: dict | None = None, **overrides) -> dict:
    options = make_inputs(tmp_path, spec=spec)
    options.update(overrides)
    return options


def mixedlm_options(tmp_path: Path, *, inference: str = "none", **kwargs) -> dict:
    options = base_options(tmp_path, spec=mixedlm_spec_payload(inference=inference))
    options.update(kwargs)
    return options


class SentinelConnection:
    """Records (and refuses) every transport call."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def _record(self, name: str, *_args, **_kwargs):
        self.calls.append(name)
        raise AssertionError(f"the planner must never use the connection: {name}")

    def execute(self, command, timeout=60):  # pragma: no cover - must never run
        return self._record("execute", command)

    def mkdir_p(self, path):  # pragma: no cover - must never run
        return self._record("mkdir_p", path)

    def upload_file(self, local, remote):  # pragma: no cover - must never run
        return self._record("upload_file", local, remote)

    def write_file(self, content, remote):  # pragma: no cover - must never run
        return self._record("write_file", content, remote)

    def connect(self):  # pragma: no cover - must never run
        return self._record("connect")

    def disconnect(self):  # pragma: no cover - must never run
        return self._record("disconnect")


def _sentinel_seams(monkeypatch) -> None:
    """Make every cluster-touching seam explode if it is reached."""

    def boom(*_args, **_kwargs):  # pragma: no cover - must never run
        raise AssertionError("a cluster-touching seam was reached")

    monkeypatch.setattr(planner, "remote_capability_preflight", boom)
    monkeypatch.setattr(planner, "upload_required_inputs", boom)
    monkeypatch.setattr(planner, "build_preflight_commands", boom)


# ---------------------------------------------------------------------------
# Upload plan
# ---------------------------------------------------------------------------


def test_every_required_upload_is_listed(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    uploads = build_upload_plan(options, REMOTE_DIR)
    assert tuple(upload.key for upload in uploads) == REQUIRED_UPLOAD_KEYS
    for upload in uploads:
        assert upload.remote_path.startswith(f"{REMOTE_DIR}/")
        assert Path(upload.local_path).is_file()


def test_a_missing_required_upload_blocks(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    options["spec"] = str(tmp_path / "missing.json")
    with pytest.raises(CustomVoxelHPCError, match="does not exist locally"):
        build_upload_plan(options, REMOTE_DIR)


def test_an_absent_required_option_blocks(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    options.pop("mask")
    with pytest.raises(CustomVoxelHPCError, match="requires --mask"):
        build_upload_plan(options, REMOTE_DIR)


def _colliding_options(tmp_path: Path) -> dict:
    """A valid spec plus two inputs that share a basename on the remote."""
    shared = tmp_path / "a"
    shared.mkdir()
    (shared / "data.json").write_text("{}", encoding="utf-8")
    options = base_options(tmp_path)
    options["participants"] = str(shared / "data.json")
    options["mask"] = str(shared / "data.json")
    return options


def test_duplicate_basenames_are_refused_before_any_upload(tmp_path: Path) -> None:
    with pytest.raises(CustomVoxelHPCError, match="collide on the remote target"):
        build_upload_plan(_colliding_options(tmp_path), REMOTE_DIR)


def test_duplicate_basenames_block_the_whole_submission(tmp_path: Path) -> None:
    connection = SentinelConnection()
    with pytest.raises(CustomVoxelHPCError, match="collide on the remote target"):
        prepare_custom_voxel_submission(
            _colliding_options(tmp_path),
            remote_dir=REMOTE_DIR,
            backend_script="script/group_custom_voxel_stats.py",
            rscript="Rscript",
            smoothest="smoothest",
            connection=connection,
            dry_run=True,
        )
    assert connection.calls == []


def test_duplicate_basenames_make_a_dry_run_write_nothing(tmp_path: Path) -> None:
    options = _colliding_options(tmp_path)
    before = sorted(str(p) for p in tmp_path.rglob("*"))
    with pytest.raises(CustomVoxelHPCError, match="collide on the remote target"):
        prepare_custom_voxel_submission(
            options,
            remote_dir=REMOTE_DIR,
            backend_script="script/group_custom_voxel_stats.py",
            rscript="Rscript",
            smoothest="smoothest",
            dry_run=True,
        )
    assert sorted(str(p) for p in tmp_path.rglob("*")) == before


def test_an_empty_remote_dir_blocks(tmp_path: Path) -> None:
    with pytest.raises(CustomVoxelHPCError, match="remote upload directory"):
        build_upload_plan(base_options(tmp_path), "")


# ---------------------------------------------------------------------------
# Optional uploads (session metadata / external tool config)
# ---------------------------------------------------------------------------


def test_optional_uploads_are_listed_only_when_supplied(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    assert tuple(u.key for u in build_upload_plan(options, REMOTE_DIR)) == (
        REQUIRED_UPLOAD_KEYS
    )

    session_meta = tmp_path / "session_meta.tsv"
    session_meta.write_text("participant_id\tsession_id\n", encoding="utf-8")
    tools = tmp_path / "tools.json"
    tools.write_text(json.dumps({"rscript": "Rscript"}), encoding="utf-8")
    options["session_metadata"] = str(session_meta)
    options["external_tool_config"] = str(tools)

    uploads = build_upload_plan(options, REMOTE_DIR)
    assert tuple(u.key for u in uploads) == REQUIRED_UPLOAD_KEYS + OPTIONAL_UPLOAD_KEYS
    assert all(u.remote_path.startswith(f"{REMOTE_DIR}/") for u in uploads)


def test_a_missing_optional_upload_blocks(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    options["session_metadata"] = str(tmp_path / "nope.tsv")
    with pytest.raises(CustomVoxelHPCError, match="does not exist locally"):
        build_upload_plan(options, REMOTE_DIR)


def test_an_optional_upload_colliding_with_a_required_one_blocks(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    # same basename as the required participants table
    session_meta = tmp_path / "b" / "participants.tsv"
    session_meta.parent.mkdir()
    session_meta.write_text("participant_id\tsession_id\n", encoding="utf-8")
    options["session_metadata"] = str(session_meta)
    with pytest.raises(CustomVoxelHPCError, match="collide on the remote target"):
        build_upload_plan(options, REMOTE_DIR)


def test_a_local_optional_path_is_never_forwarded(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    tools = tmp_path / "tools.json"
    tools.write_text(json.dumps({"rscript": "Rscript"}), encoding="utf-8")
    options["external_tool_config"] = str(tools)
    remote_paths = {
        upload.key: upload.remote_path
        for upload in build_upload_plan(options, REMOTE_DIR)
    }
    command = build_backend_command(
        options,
        remote_paths=remote_paths,
        backend_script="script/group_custom_voxel_stats.py",
    )
    assert str(tmp_path) not in command
    assert f"{REMOTE_DIR}/tools.json" in command

    # without a resolved remote path the local path is refused, never forwarded
    without_remote = {k: v for k, v in remote_paths.items() if k != "external_tool_config"}
    with pytest.raises(CustomVoxelHPCError, match="never forwarded"):
        build_backend_command(
            options,
            remote_paths=without_remote,
            backend_script="script/group_custom_voxel_stats.py",
        )


# ---------------------------------------------------------------------------
# Backend command
# ---------------------------------------------------------------------------


def test_backend_command_uses_remote_paths_only(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    uploads = build_upload_plan(options, REMOTE_DIR)
    remote_paths = {upload.key: upload.remote_path for upload in uploads}
    command = build_backend_command(
        options,
        remote_paths=remote_paths,
        backend_script="script/group_custom_voxel_stats.py",
    )
    assert "script/group_custom_voxel_stats.py" in command
    assert f"{REMOTE_DIR}/spec.json" in command
    assert f"{REMOTE_DIR}/manifest.tsv" in command
    assert str(tmp_path) not in command
    assert "--allowed-derivatives-root /remote/derivatives" in command


def test_backend_command_never_contains_a_randomise_call(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    command = build_backend_command(
        options,
        remote_paths={
            u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
        },
        backend_script="script/group_custom_voxel_stats.py",
    )
    assert "randomise" not in command.lower()


def test_backend_command_tokens_are_exact(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path)
    session_meta = tmp_path / "session_meta.tsv"
    session_meta.write_text("participant_id\tsession_id\n", encoding="utf-8")
    tools = tmp_path / "tools.json"
    tools.write_text(json.dumps({"rscript": "Rscript"}), encoding="utf-8")
    options.update(
        {
            "session_metadata": str(session_meta),
            "external_tool_config": str(tools),
            "nonfinite_policy": "mask",
            "chunk_size": 1000,
            "ptfce_directions": "positive",
            "mixedlm_methods": "lbfgs,powell",
            "mixedlm_maxiter": 120,
            "mixedlm_reml": False,
            "research_acknowledgement": True,
            "overwrite": True,
        }
    )
    remote = {
        upload.key: upload.remote_path
        for upload in build_upload_plan(options, REMOTE_DIR)
    }
    command = build_backend_command(
        options,
        remote_paths=remote,
        backend_script="script/group_custom_voxel_stats.py",
    )
    assert shlex.split(command) == [
        "python3",
        "script/group_custom_voxel_stats.py",
        "--spec", remote["spec"],
        "--map-manifest", remote["map_manifest"],
        "--participants", remote["participants"],
        "--session-metadata", remote["session_metadata"],
        "--mask", remote["mask"],
        "--output", "/remote/derivatives/connectivity/custom/run",
        "--allowed-derivatives-root", "/remote/derivatives",
        "--external-tool-config", remote["external_tool_config"],
        "--nonfinite-policy", "mask",
        "--chunk-size", "1000",
        "--ptfce-directions", "positive",
        "--mixedlm-methods", "lbfgs,powell",
        "--mixedlm-maxiter", "120",
        "--no-mixedlm-reml",
        "--research-acknowledgement",
        "--overwrite",
    ]
    assert str(tmp_path) not in command


def test_reml_true_is_forwarded_as_the_positive_flag(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path, mixedlm_reml=True)
    command = build_backend_command(
        options,
        remote_paths={
            u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
        },
        backend_script="script/group_custom_voxel_stats.py",
    )
    assert "--mixedlm-reml" in shlex.split(command)
    assert "--no-mixedlm-reml" not in shlex.split(command)


def test_an_absent_reml_forwards_no_reml_flag(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path)
    assert options.get("mixedlm_reml") is None
    tokens = shlex.split(
        build_backend_command(
            options,
            remote_paths={
                u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
            },
            backend_script="script/group_custom_voxel_stats.py",
        )
    )
    assert "--mixedlm-reml" not in tokens
    assert "--no-mixedlm-reml" not in tokens


def test_a_non_boolean_reml_is_refused(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path, mixedlm_reml="yes")
    with pytest.raises(CustomVoxelHPCError, match="mixedlm_reml must be a boolean"):
        build_backend_command(
            options,
            remote_paths={
                u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
            },
            backend_script="script/group_custom_voxel_stats.py",
        )


def test_no_acknowledgement_flag_is_emitted_when_false_or_absent(tmp_path: Path) -> None:
    for value in (False, None):
        options = base_options(tmp_path)
        options["research_acknowledgement"] = value
        tokens = shlex.split(
            build_backend_command(
                options,
                remote_paths={
                    u.key: u.remote_path
                    for u in build_upload_plan(options, REMOTE_DIR)
                },
                backend_script="script/group_custom_voxel_stats.py",
            )
        )
        assert "--research-acknowledgement" not in tokens


def test_the_backend_parser_accepts_the_forwarded_tokens(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path, inference="fdr")
    options.update(
        {
            "mixedlm_methods": "bfgs,powell,nm",
            "mixedlm_maxiter": 150,
            "mixedlm_reml": False,
            "research_acknowledgement": True,
        }
    )
    remote = {
        upload.key: upload.remote_path
        for upload in build_upload_plan(options, REMOTE_DIR)
    }
    tokens = shlex.split(
        build_backend_command(
            options,
            remote_paths=remote,
            backend_script="script/group_custom_voxel_stats.py",
        )
    )
    parsed = backend.build_parser().parse_args(tokens[2:])
    assert parsed.mixedlm_methods == "bfgs,powell,nm"
    assert parsed.mixedlm_maxiter == 150
    assert parsed.mixedlm_reml is False
    assert parsed.research_acknowledgement is True
    assert parsed.session_metadata is None


# ---------------------------------------------------------------------------
# Research gate (runs before anything else)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("inference", ["none", "fdr", "ptfce"])
def test_an_unacknowledged_mixedlm_is_refused_before_any_seam(
    tmp_path: Path, monkeypatch, inference: str
) -> None:
    _sentinel_seams(monkeypatch)
    connection = SentinelConnection()
    options = mixedlm_options(tmp_path, inference=inference)
    with pytest.raises(CustomVoxelHPCError) as excinfo:
        prepare_custom_voxel_submission(
            options,
            remote_dir=REMOTE_DIR,
            backend_script="script/group_custom_voxel_stats.py",
            rscript="Rscript",
            smoothest="smoothest",
            connection=connection,
            dry_run=False,
        )
    message = str(excinfo.value)
    assert "RESEARCH ONLY" in message and "NOT CALIBRATED" in message
    assert connection.calls == []


def test_an_invalid_spec_is_refused_before_any_seam(tmp_path: Path, monkeypatch) -> None:
    _sentinel_seams(monkeypatch)
    connection = SentinelConnection()
    options = base_options(tmp_path)
    Path(options["spec"]).write_text(json.dumps({"schema_version": "nope"}), "utf-8")
    with pytest.raises(CustomVoxelHPCError, match="invalid model spec"):
        prepare_custom_voxel_submission(
            options,
            remote_dir=REMOTE_DIR,
            backend_script="script/group_custom_voxel_stats.py",
            rscript="Rscript",
            smoothest="smoothest",
            connection=connection,
            dry_run=False,
        )
    assert connection.calls == []


@pytest.mark.parametrize("value", ["true", "yes", 1, 1.0, ["x"]])
def test_a_non_boolean_acknowledgement_is_refused(tmp_path: Path, value) -> None:
    options = mixedlm_options(tmp_path, research_acknowledgement=value)
    with pytest.raises(CustomVoxelHPCError, match="literal boolean"):
        prepare_custom_voxel_submission(
            options,
            remote_dir=REMOTE_DIR,
            backend_script="script/group_custom_voxel_stats.py",
            rscript="Rscript",
            smoothest="smoothest",
            dry_run=True,
        )


def test_a_non_boolean_acknowledgement_is_refused_even_when_ungated(
    tmp_path: Path,
) -> None:
    options = base_options(tmp_path, research_acknowledgement="true")
    with pytest.raises(CustomVoxelHPCError, match="literal boolean"):
        enforce_research_gate(
            spec_path=options["spec"], acknowledged=options["research_acknowledgement"]
        )


def test_an_acknowledged_mixedlm_dry_run_succeeds_without_any_call(
    tmp_path: Path, monkeypatch
) -> None:
    connection = SentinelConnection()
    options = mixedlm_options(
        tmp_path, inference="fdr", research_acknowledgement=True
    )
    submission = prepare_custom_voxel_submission(
        options,
        remote_dir=REMOTE_DIR,
        backend_script="script/group_custom_voxel_stats.py",
        rscript="Rscript",
        smoothest="smoothest",
        connection=connection,
        dry_run=True,
    )
    assert submission.dry_run is True
    assert submission.estimator == "mixedlm"
    assert submission.inference == "fdr"
    assert submission.research_acknowledged is True
    assert submission.gated_combination is True
    assert "--research-acknowledgement" in submission.backend_command_tokens
    assert connection.calls == []


def test_an_ungated_pooled_dry_run_needs_no_acknowledgement(tmp_path: Path) -> None:
    submission = prepare_custom_voxel_submission(
        base_options(tmp_path),
        remote_dir=REMOTE_DIR,
        backend_script="script/group_custom_voxel_stats.py",
        rscript="Rscript",
        smoothest="smoothest",
        dry_run=True,
    )
    assert submission.estimator == "pooled_delta_t"
    assert submission.gated_combination is False
    assert submission.research_acknowledged is False
    assert "--research-acknowledgement" not in submission.backend_command_tokens


def test_the_gate_helper_refuses_an_unacknowledged_mixedlm(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path)
    with pytest.raises(CustomVoxelHPCError, match="acknowledgement"):
        enforce_research_gate(spec_path=options["spec"], acknowledged=False)
    gate = enforce_research_gate(spec_path=options["spec"], acknowledged=True)
    assert gate.estimator == "mixedlm"
    assert gate.gated is True
    assert gate.spec_hash and gate.statistical_hash
    assert gate.calibration["calibration_status"] == "NOT CALIBRATED"


def test_the_gate_helper_requires_a_spec(tmp_path: Path) -> None:
    with pytest.raises(CustomVoxelHPCError, match="requires --spec"):
        enforce_research_gate(spec_path=None, acknowledged=True)


# ---------------------------------------------------------------------------
# Dry-run only: execution is disabled
# ---------------------------------------------------------------------------


def test_a_non_dry_run_is_refused_and_touches_nothing(
    tmp_path: Path, monkeypatch
) -> None:
    _sentinel_seams(monkeypatch)
    connection = SentinelConnection()
    options = base_options(tmp_path)
    before = sorted(str(p) for p in tmp_path.rglob("*"))
    with pytest.raises(CustomVoxelHPCError) as excinfo:
        prepare_custom_voxel_submission(
            options,
            remote_dir=REMOTE_DIR,
            backend_script="script/group_custom_voxel_stats.py",
            rscript="Rscript",
            smoothest="smoothest",
            connection=connection,
            dry_run=False,
        )
    assert "DRY-RUN PLANNER ONLY" in str(excinfo.value)
    assert connection.calls == []
    assert sorted(str(p) for p in tmp_path.rglob("*")) == before


def test_a_truthy_non_boolean_dry_run_is_refused(tmp_path: Path) -> None:
    with pytest.raises(CustomVoxelHPCError, match="DRY-RUN PLANNER ONLY"):
        prepare_custom_voxel_submission(
            base_options(tmp_path),
            remote_dir=REMOTE_DIR,
            backend_script="script/group_custom_voxel_stats.py",
            rscript="Rscript",
            smoothest="smoothest",
            dry_run="yes",
        )


def test_a_dry_run_submission_touches_nothing(tmp_path: Path) -> None:
    submission = prepare_custom_voxel_submission(
        base_options(tmp_path),
        remote_dir=REMOTE_DIR,
        backend_script="script/group_custom_voxel_stats.py",
        rscript="/opt/R/bin/Rscript",
        smoothest="/opt/fsl/bin/smoothest",
        r_library="/opt/Rlibs",
        dry_run=True,
    )
    assert submission.dry_run is True
    assert submission.kind == CUSTOM_VOXEL_KIND
    assert submission.preflight_commands
    assert "custom voxelwise group model" in submission.slurm_script
    assert submission.backend_command in submission.slurm_script
    assert submission.preflight_result == {}


# ---------------------------------------------------------------------------
# Dry-run JSON payload
# ---------------------------------------------------------------------------


def test_the_dry_run_payload_exposes_the_gate_and_the_exact_flags(
    tmp_path: Path,
) -> None:
    submission = prepare_custom_voxel_submission(
        mixedlm_options(
            tmp_path,
            inference="fdr",
            research_acknowledgement=True,
            mixedlm_methods="bfgs,powell",
            mixedlm_maxiter=77,
            mixedlm_reml=False,
        ),
        remote_dir=REMOTE_DIR,
        backend_script="script/group_custom_voxel_stats.py",
        rscript="Rscript",
        smoothest="smoothest",
        dry_run=True,
    )
    payload = json.loads(submission_to_json(submission))
    assert payload["dry_run"] is True
    assert payload["estimator"] == "mixedlm"
    assert payload["inference"] == "fdr"
    assert payload["spec_hash"] and payload["statistical_hash"]
    assert payload["research_acknowledged"] is True
    assert payload["gated_combination"] is True
    assert payload["calibration"]["calibration_status"] == "NOT CALIBRATED"
    assert payload["backend_command_tokens"] == list(shlex.split(payload["backend_command"]))
    assert "--no-mixedlm-reml" in payload["backend_command_tokens"]
    assert payload["uploads"] and payload["preflight_commands"] and payload["slurm_script"]
    assert payload["execution"].startswith("disabled")
    # no secret-shaped key anywhere in the payload
    assert not [
        key
        for key in payload
        if any(word in key.lower() for word in ("password", "secret", "credential"))
        or key.lower() == "token"
        or key.lower().endswith("_token")
    ]


# ---------------------------------------------------------------------------
# Optimizer parity with the builder
# ---------------------------------------------------------------------------


def test_the_forwarded_flags_resolve_to_the_builder_policy(tmp_path: Path) -> None:
    import pandas as pd

    from neuconn_app.utils.group_voxel_builder_ui import build_plan, default_state
    from neuconn_app.utils.group_voxel_model_engine import (
        DEFAULT_MIXEDLM_METHODS,
        MixedLMPolicy,
    )

    state = default_state()
    state.update(
        {
            "response_unit": "session",
            "estimator": "mixedlm",
            "inference": "none",
            "random_intercept": True,
            "research_acknowledged": True,
            "main_effects": ["group", "session_id"],
            "mixedlm_methods": ["lbfgs", "powell"],
            "mixedlm_maxiter": 111,
            "mixedlm_reml": False,
            "contrasts": [
                {
                    "name": "walking_vs_control",
                    "kind": "group",
                    "variable": "group",
                    "target": "Walking",
                    "reference": "Control",
                }
            ],
        }
    )
    rows = []
    for index, subject in enumerate(["sub-901", "sub-902", "sub-903", "sub-904"]):
        for session in (PRE, POST):
            rows.append(
                {
                    "participant_id": subject,
                    "session_id": session,
                    "map_id": f"{subject}_{session}",
                    "path": f"/synthetic/{subject}_{session}.nii.gz",
                    "group": "Control" if index < 2 else "Walking",
                }
            )
    plan = build_plan(
        state,
        manifest=pd.DataFrame(rows),
        participants=None,
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
    )
    builder_policy = plan.mixedlm_policy
    assert builder_policy is not None

    options = mixedlm_options(
        tmp_path,
        research_acknowledgement=True,
        mixedlm_methods="lbfgs,powell",
        mixedlm_maxiter=111,
        mixedlm_reml=False,
    )
    tokens = shlex.split(
        build_backend_command(
            options,
            remote_paths={
                u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
            },
            backend_script="script/group_custom_voxel_stats.py",
        )
    )
    args = backend.build_parser().parse_args(tokens[2:])
    # the backend resolves the flags; this mirrors its two branches only
    if args.mixedlm_single_method:
        backend_policy = MixedLMPolicy.single_method(
            str(args.mixedlm_single_method),
            reml=bool(args.mixedlm_reml),
            maxiter=int(args.mixedlm_maxiter),
        )
    else:
        chain = tuple(
            item.strip()
            for item in str(args.mixedlm_methods).split(",")
            if item.strip()
        )
        backend_policy = MixedLMPolicy(
            reml=bool(args.mixedlm_reml),
            methods=chain or DEFAULT_MIXEDLM_METHODS,
            maxiter=int(args.mixedlm_maxiter),
        )
    assert backend_policy == builder_policy


# ---------------------------------------------------------------------------
# Preflight (produced for inspection; never executed by the planner)
# ---------------------------------------------------------------------------


def test_preflight_commands_are_config_driven() -> None:
    commands = build_preflight_commands(
        rscript="/opt/R/bin/Rscript",
        r_library="/opt/Rlibs",
        smoothest="/opt/fsl/bin/smoothest",
    )
    joined = "\n".join(commands)
    assert "/opt/R/bin/Rscript" in joined
    assert "/opt/fsl/bin/smoothest" in joined
    assert "/opt/Rlibs" in joined
    assert "pTFCE" in joined
    assert "oro.nifti" in joined
    assert "mmand" in joined


def test_preflight_requires_config_driven_paths() -> None:
    with pytest.raises(CustomVoxelHPCError, match="Rscript path"):
        build_preflight_commands(rscript="", r_library=None, smoothest="smoothest")
    with pytest.raises(CustomVoxelHPCError, match="smoothest path"):
        build_preflight_commands(rscript="Rscript", r_library=None, smoothest=" ")


class FakeConnection:
    def __init__(self, responses: dict[str, tuple[str, str, int]]) -> None:
        self.responses = responses
        self.commands: list[str] = []
        self.uploads: list[tuple[str, str]] = []
        self.directories: list[str] = []

    def execute(self, command: str, timeout: int = 60):
        self.commands.append(command)
        for needle, response in self.responses.items():
            if needle in command:
                return response
        return ("", "", 0)

    def mkdir_p(self, path: str) -> None:
        self.directories.append(path)

    def upload_file(self, local: str, remote: str) -> None:
        self.uploads.append((local, remote))

    def write_file(self, content: str, remote: str) -> None:  # pragma: no cover
        raise AssertionError("a binary upload must not use the text writer")


def _ok_responses(version: str = PINNED_PTFCE_VERSION) -> dict:
    r_output = (
        "R version 4.4.1\n"
        f"pTFCE={version}\n"
        "oro.nifti=0.11.4\n"
        "mmand=1.7.0\n"
    )
    return {"Rscript": (r_output, "", 0), "smoothest": ("/opt/fsl/bin/smoothest", "", 0)}


def test_preflight_accepts_the_pinned_version() -> None:
    connection = FakeConnection(_ok_responses())
    result = remote_capability_preflight(connection, ("Rscript -e x", "smoothest"))
    assert result["ok"] is True
    assert result["ptfce_version"] == PINNED_PTFCE_VERSION


def test_preflight_blocks_on_a_version_mismatch() -> None:
    connection = FakeConnection(_ok_responses("0.1.0"))
    with pytest.raises(CustomVoxelHPCError, match="does not match the pin"):
        remote_capability_preflight(connection, ("Rscript -e x",))


def test_preflight_blocks_on_a_missing_dependency() -> None:
    responses = _ok_responses()
    responses["Rscript"] = (
        "R version 4.4.1\n"
        f"pTFCE={PINNED_PTFCE_VERSION}\n"
        "oro.nifti=MISSING\n"
        "mmand=1.7.0\n",
        "",
        0,
    )
    connection = FakeConnection(responses)
    with pytest.raises(CustomVoxelHPCError, match="oro.nifti"):
        remote_capability_preflight(connection, ("Rscript -e x",))


def test_preflight_blocks_on_a_non_zero_exit() -> None:
    connection = FakeConnection({"Rscript": ("", "Rscript: not found", 127)})
    with pytest.raises(CustomVoxelHPCError, match="preflight failed"):
        remote_capability_preflight(connection, ("Rscript -e x",))


# ---------------------------------------------------------------------------
# Upload helper (shape only; the planner never calls it)
# ---------------------------------------------------------------------------


def test_upload_uses_the_binary_uploader(tmp_path: Path) -> None:
    uploads = build_upload_plan(base_options(tmp_path), REMOTE_DIR)
    connection = FakeConnection({})
    upload_required_inputs(connection, uploads)
    assert len(connection.uploads) == len(uploads)
    assert all(remote.startswith(f"{REMOTE_DIR}/") for _local, remote in connection.uploads)


def test_upload_failure_blocks(tmp_path: Path) -> None:
    uploads = build_upload_plan(base_options(tmp_path), REMOTE_DIR)

    class Broken(FakeConnection):
        def upload_file(self, local: str, remote: str) -> None:
            raise OSError("sftp closed")

    connection = Broken({})
    with pytest.raises(CustomVoxelHPCError, match="upload of 'spec'"):
        upload_required_inputs(connection, uploads)


def test_binary_upload_without_a_binary_uploader_is_refused(tmp_path: Path) -> None:
    uploads = build_upload_plan(base_options(tmp_path), REMOTE_DIR)

    class TextOnly:
        def __init__(self) -> None:
            self.written: list[str] = []

        def mkdir_p(self, path: str) -> None:
            pass

        def write_file(self, content: str, remote: str) -> None:
            self.written.append(remote)

    connection = TextOnly()
    with pytest.raises(CustomVoxelHPCError, match="binary"):
        upload_required_inputs(connection, uploads)
    assert connection.written
    assert not any(path.endswith("mask.nii.gz") for path in connection.written)


def test_slurm_script_is_a_single_non_array_job() -> None:
    script = generate_slurm_script(
        backend_command="python3 script/group_custom_voxel_stats.py --spec x",
        job_name="group_custom_voxel",
        log_dir="logs",
        time_limit="02:00:00",
        memory="8G",
        cpus=2,
        partition="shared_cpu",
    )
    assert "#SBATCH --array" not in script
    assert "#SBATCH --job-name=group_custom_voxel" in script
    assert "python3 script/group_custom_voxel_stats.py --spec x" in script


# ---------------------------------------------------------------------------
# Wrapper CLI
# ---------------------------------------------------------------------------


def _wrapper_argv(options: dict, config: Path, *extra: str) -> list[str]:
    return [
        sys.executable,
        str(WRAPPER),
        "--kind", "custom_voxel",
        "--custom-voxel-config", str(config),
        "--spec", options["spec"],
        "--map-manifest", options["map_manifest"],
        "--participants", options["participants"],
        "--mask", options["mask"],
        "--output", options["output"],
        "--allowed-derivatives-root", options["allowed_derivatives_root"],
        *extra,
    ]


def _write_config(tmp_path: Path) -> Path:
    config = tmp_path / "custom_voxel.yaml"
    config.write_text(
        "\n".join(
            [
                "remote_dir: /remote/uploads",
                "backend_script: script/group_custom_voxel_stats.py",
                "rscript: /opt/R/bin/Rscript",
                "r_library: /opt/Rlibs",
                "smoothest: /opt/fsl/bin/smoothest",
                "log_dir: logs",
                "job_name: group_custom_voxel",
            ]
        ),
        encoding="utf-8",
    )
    return config


def test_wrapper_dry_run_prints_the_plan_and_submits_nothing(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    completed = subprocess.run(
        _wrapper_argv(options, _write_config(tmp_path), "--dry-run"),
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 0, completed.stderr
    assert "DRY RUN" in completed.stdout
    assert "nothing uploaded, no job" in completed.stdout
    assert "Submitted custom voxel group job" not in completed.stdout
    payload = json.loads(completed.stdout.split("=" * 70)[2].strip())
    assert payload["dry_run"] is True
    assert payload["kind"] == CUSTOM_VOXEL_KIND
    assert payload["uploads"]
    assert payload["preflight_commands"]
    assert payload["estimator"] == "pooled_delta_t"
    assert payload["spec_hash"]


def test_wrapper_refuses_a_missing_config_driven_path(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    completed = subprocess.run(
        [
            sys.executable,
            str(WRAPPER),
            "--kind", "custom_voxel",
            "--spec", options["spec"],
            "--map-manifest", options["map_manifest"],
            "--participants", options["participants"],
            "--mask", options["mask"],
            "--output", options["output"],
            "--allowed-derivatives-root", options["allowed_derivatives_root"],
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 1
    assert "config-driven" in completed.stderr


def test_wrapper_refuses_an_unacknowledged_mixedlm_before_the_config(
    tmp_path: Path,
) -> None:
    options = mixedlm_options(tmp_path, inference="fdr")
    missing_config = tmp_path / "absent.yaml"
    completed = subprocess.run(
        _wrapper_argv(options, missing_config, "--dry-run"),
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 1
    assert "RESEARCH ONLY" in completed.stderr
    assert "config not found" not in completed.stderr
    assert "DRY RUN" not in completed.stdout


def test_wrapper_refuses_a_non_dry_run_before_the_config(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    missing_config = tmp_path / "absent.yaml"
    completed = subprocess.run(
        _wrapper_argv(options, missing_config),
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 1
    assert "DRY-RUN PLANNER ONLY" in completed.stderr
    assert "config not found" not in completed.stderr
    assert "DRY RUN" not in completed.stdout


def test_wrapper_forwards_the_optimizer_and_session_options(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path, inference="fdr")
    session_meta = tmp_path / "session_meta.tsv"
    session_meta.write_text("participant_id\tsession_id\n", encoding="utf-8")
    completed = subprocess.run(
        _wrapper_argv(
            options,
            _write_config(tmp_path),
            "--session-metadata", str(session_meta),
            "--mixedlm-methods", "lbfgs,powell",
            "--mixedlm-maxiter", "33",
            "--no-mixedlm-reml",
            "--research-acknowledgement",
            "--dry-run",
        ),
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.split("=" * 70)[2].strip())
    tokens = payload["backend_command_tokens"]
    assert "--session-metadata" in tokens
    assert tokens[tokens.index("--mixedlm-methods") + 1] == "lbfgs,powell"
    assert tokens[tokens.index("--mixedlm-maxiter") + 1] == "33"
    assert "--no-mixedlm-reml" in tokens
    assert "--research-acknowledgement" in tokens
    assert payload["research_acknowledged"] is True
    # the session table is uploaded and referenced remotely, never locally
    assert str(tmp_path) not in payload["backend_command"]
    assert any(u["key"] == "session_metadata" for u in payload["uploads"])


def _wrapper_namespace(tmp_path: Path, options: dict, **overrides):
    import argparse

    values = {
        "kind": CUSTOM_VOXEL_KIND,
        "custom_voxel_config": str(tmp_path / "absent.yaml"),
        "spec": options["spec"],
        "dry_run": True,
        "research_acknowledgement": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_wrapper_in_process_gate_precedes_every_sentinel(tmp_path: Path, monkeypatch) -> None:
    options = mixedlm_options(tmp_path, inference="ptfce")
    calls: list[str] = []

    def boom(*_args, **_kwargs):  # pragma: no cover - must never run
        calls.append("config")
        raise AssertionError("the config must not be loaded before the gate")

    monkeypatch.setattr(wrapper, "_load_custom_voxel_config", boom)
    monkeypatch.setattr(wrapper, "_custom_voxel_options", boom)
    monkeypatch.setattr(wrapper.subprocess, "run", boom)

    class Poison:
        def __getattr__(self, name):  # pragma: no cover - must never run
            calls.append(name)
            raise AssertionError(f"a live HPC module was imported: {name}")

    monkeypatch.setitem(sys.modules, "neuconn_app.utils.hpc", Poison())
    monkeypatch.setitem(sys.modules, "neuconn_app.utils.config", Poison())

    args = _wrapper_namespace(tmp_path, options, dry_run=False)
    assert wrapper._submit_custom_voxel(args) == 1
    assert calls == []


def test_wrapper_in_process_non_dry_run_is_disabled(tmp_path: Path, monkeypatch) -> None:
    options = base_options(tmp_path)
    calls: list[str] = []

    def boom(*_args, **_kwargs):  # pragma: no cover - must never run
        calls.append("config")
        raise AssertionError("a non-dry run must be refused before the config")

    monkeypatch.setattr(wrapper, "_load_custom_voxel_config", boom)
    monkeypatch.setattr(wrapper, "_custom_voxel_options", boom)
    monkeypatch.setattr(wrapper.subprocess, "run", boom)

    args = _wrapper_namespace(tmp_path, options, dry_run=False)
    assert wrapper._submit_custom_voxel(args) == 1
    assert calls == []


def test_the_wrapper_custom_route_has_no_live_seam() -> None:
    import inspect

    source = inspect.getsource(wrapper._submit_custom_voxel)
    for forbidden in (
        "sbatch",
        "HPCConnection(",
        "load_config(",
        "connection.connect(",
        "connection.disconnect(",
    ):
        assert forbidden not in source, forbidden
    assert "enforce_research_gate" in source
    assert "DRY_RUN_ONLY_MESSAGE" in source


def test_existing_kind_routes_are_untouched() -> None:
    source = WRAPPER.read_text(encoding="utf-8")
    for kind in ("voxel", "matrix", "mixed_design"):
        assert f'"{kind}"' in source or f"'{kind}'" in source
    # the custom route is not smuggled into the XCP-D kind list
    assert "KIND_CHOICES = [\"voxel\", \"matrix\", \"mixed_design\", \"delta\"]" in source
    assert 'CUSTOM_VOXEL_KIND = "custom_voxel"' in source


# ---------------------------------------------------------------------------
# M6: an absent optimizer option emits no flag (never a literal "None")
# ---------------------------------------------------------------------------


def test_absent_optimizer_options_emit_no_flag_and_no_none_token(
    tmp_path: Path,
) -> None:
    options = mixedlm_options(tmp_path, research_acknowledgement=True)
    for key in (
        "mixedlm_methods",
        "mixedlm_single_method",
        "mixedlm_maxiter",
        "mixedlm_reml",
    ):
        options[key] = None
    remote = {
        upload.key: upload.remote_path
        for upload in build_upload_plan(options, REMOTE_DIR)
    }
    tokens = shlex.split(
        build_backend_command(
            options,
            remote_paths=remote,
            backend_script="script/group_custom_voxel_stats.py",
        )
    )
    assert not [token for token in tokens if token.startswith("--mixedlm-")]
    assert "None" not in tokens
    assert not [token for token in tokens if "None" in token]


def test_omitted_optimizer_keys_behave_like_none(tmp_path: Path) -> None:
    """A key that is not present at all is absent, not stringified."""
    options = mixedlm_options(tmp_path, research_acknowledgement=True)
    for key in (
        "mixedlm_methods",
        "mixedlm_single_method",
        "mixedlm_maxiter",
        "mixedlm_reml",
    ):
        options.pop(key, None)
    remote = {
        upload.key: upload.remote_path
        for upload in build_upload_plan(options, REMOTE_DIR)
    }
    tokens = shlex.split(
        build_backend_command(
            options,
            remote_paths=remote,
            backend_script="script/group_custom_voxel_stats.py",
        )
    )
    assert not [token for token in tokens if token.startswith("--mixedlm-")]
    assert "None" not in tokens


def test_a_non_string_optimizer_chain_is_refused(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path, mixedlm_methods=17)
    with pytest.raises(CustomVoxelHPCError, match="mixedlm_methods must be"):
        build_backend_command(
            options,
            remote_paths={
                u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
            },
            backend_script="script/group_custom_voxel_stats.py",
        )


_FLAG_TO_KEY = {
    "--spec": "spec",
    "--map-manifest": "map_manifest",
    "--participants": "participants",
    "--mask": "mask",
    "--output": "output",
    "--allowed-derivatives-root": "allowed_derivatives_root",
}


def _mixedlm_project(tmp_path: Path) -> dict[str, str]:
    """A synthetic local project the real backend CLI can dry-run."""
    import pandas as pd

    subjects = [f"sub-{900 + n:03d}" for n in range(1, 9)]
    groups = ["Control"] * 4 + ["Walking"] * 4
    rows = []
    for subject in subjects:
        for session in (PRE, POST):
            rows.append(
                {
                    "participant_id": subject,
                    "session_id": session,
                    "map_id": f"{subject}_{session}",
                    "path": f"/synthetic/{subject}_{session}.nii.gz",
                }
            )
    manifest = tmp_path / "manifest.tsv"
    pd.DataFrame(rows).to_csv(manifest, sep="\t", index=False)

    participants = tmp_path / "participants.tsv"
    pd.DataFrame(
        {"participant_id": subjects, "group": groups}
    ).to_csv(participants, sep="\t", index=False)

    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps(mixedlm_spec_payload()), encoding="utf-8")

    mask = tmp_path / "mask.nii.gz"
    mask.write_bytes(b"\x1f\x8b\x08\x00synthetic-mask")

    derivatives = tmp_path / "derivatives"
    derivatives.mkdir(exist_ok=True)
    return {
        "spec": str(spec),
        "map_manifest": str(manifest),
        "participants": str(participants),
        "mask": str(mask),
        "output": str(derivatives / "run"),
        "allowed_derivatives_root": str(derivatives),
    }


def test_the_real_backend_cli_keeps_its_defaults_for_a_default_plan(
    tmp_path: Path,
) -> None:
    """The planner's default plan must leave every backend default untouched."""
    from neuconn_app.utils.group_voxel_model_engine import (
        DEFAULT_MIXEDLM_METHODS,
        MixedLMPolicy,
    )

    options = _mixedlm_project(tmp_path)
    options["research_acknowledgement"] = True
    uploads = build_upload_plan(options, REMOTE_DIR)
    remote = {upload.key: upload.remote_path for upload in uploads}
    tokens = shlex.split(
        build_backend_command(
            options, remote_paths=remote, backend_script=str(BACKEND)
        )
    )
    assert not [token for token in tokens if token.startswith("--mixedlm-")]
    assert "None" not in tokens

    # the same flags, with the path values pointed at the local synthetic files
    local = {upload.key: upload.local_path for upload in uploads}
    local["output"] = options["output"]
    local["allowed_derivatives_root"] = options["allowed_derivatives_root"]
    argv = [sys.executable, str(BACKEND)]
    index = 2  # skip "python3" and the backend script token
    while index < len(tokens):
        token = tokens[index]
        if token in _FLAG_TO_KEY:
            argv += [token, local[_FLAG_TO_KEY[token]]]
            index += 2
            continue
        argv.append(token)
        index += 1
    argv.append("--dry-run")

    parsed = backend.build_parser().parse_args(argv[2:])
    assert parsed.mixedlm_methods == ",".join(DEFAULT_MIXEDLM_METHODS)
    assert parsed.mixedlm_single_method is None
    assert parsed.mixedlm_maxiter == 200
    assert parsed.mixedlm_reml is True
    plan = backend.build_plan(parsed)
    assert plan.mixedlm_policy == MixedLMPolicy()

    completed = subprocess.run(
        argv, capture_output=True, text=True, cwd=str(REPO_ROOT)
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["dry_run"] is True
    assert payload["preview"]["valid"] is True
    assert "None" not in completed.stdout


# ---------------------------------------------------------------------------
# M7: absolute, traversal-free and confined remote output paths
# ---------------------------------------------------------------------------


def test_a_relative_output_is_refused_before_planning(
    tmp_path: Path, monkeypatch
) -> None:
    def boom(*_args, **_kwargs):  # pragma: no cover - must never run
        raise AssertionError("nothing may be planned for an invalid output path")

    monkeypatch.setattr(planner, "build_upload_plan", boom)
    monkeypatch.setattr(planner, "build_backend_command", boom)
    options = base_options(tmp_path)
    options["output"] = "relative/run"
    with pytest.raises(CustomVoxelHPCError, match="must be an absolute remote path"):
        prepare_custom_voxel_submission(
            options,
            remote_dir=REMOTE_DIR,
            backend_script="script/group_custom_voxel_stats.py",
            rscript="Rscript",
            smoothest="smoothest",
            dry_run=True,
        )


def test_a_relative_allowed_root_is_refused(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    options["allowed_derivatives_root"] = "derivatives"
    with pytest.raises(CustomVoxelHPCError, match="must be an absolute remote path"):
        validate_output_paths(options)


def test_a_traversal_segment_is_refused(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    options["output"] = "/remote/derivatives/../elsewhere/run"
    with pytest.raises(CustomVoxelHPCError, match="traversal segment"):
        validate_output_paths(options)


def test_an_output_outside_the_allowed_root_is_refused(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    options["output"] = "/remote/elsewhere/run"
    with pytest.raises(CustomVoxelHPCError, match="outside the allowed derivatives"):
        validate_output_paths(options)


def test_an_output_equal_to_the_allowed_root_is_refused(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    options["output"] = options["allowed_derivatives_root"]
    with pytest.raises(CustomVoxelHPCError, match="allowed derivatives root itself"):
        validate_output_paths(options)


def test_a_confined_output_is_accepted_without_the_paths_existing(
    tmp_path: Path,
) -> None:
    options = base_options(tmp_path)
    options["output"] = "/remote/derivatives/connectivity/custom/run"
    options["allowed_derivatives_root"] = "/remote/derivatives"
    # neither path exists locally; containment is checked on resolved paths
    validate_output_paths(options)


def test_a_local_relative_output_cannot_leak_into_the_plan(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    options["output"] = str(Path("tmp") / "run")
    with pytest.raises(CustomVoxelHPCError, match="absolute remote path"):
        prepare_custom_voxel_submission(
            options,
            remote_dir=REMOTE_DIR,
            backend_script="script/group_custom_voxel_stats.py",
            rscript="Rscript",
            smoothest="smoothest",
            dry_run=True,
        )


# ---------------------------------------------------------------------------
# M8: overwrite is CLI-only
# ---------------------------------------------------------------------------


def test_a_config_overwrite_true_has_no_effect(tmp_path: Path) -> None:
    options = _custom_voxel_options_namespace(tmp_path)
    merged = wrapper._custom_voxel_options(options, {"overwrite": True})
    assert merged["overwrite"] is False


def _custom_voxel_options_namespace(tmp_path: Path, **overrides):
    import argparse

    values = {
        "spec": str(tmp_path / "spec.json"),
        "overwrite": False,
        "research_acknowledgement": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_the_wrapper_dry_run_never_forwards_a_config_overwrite(
    tmp_path: Path,
) -> None:
    options = base_options(tmp_path)
    config = _write_config(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8") + "\noverwrite: true\n", encoding="utf-8"
    )
    completed = subprocess.run(
        _wrapper_argv(options, config, "--dry-run"),
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.split("=" * 70)[2].strip())
    assert "--overwrite" not in payload["backend_command_tokens"]


def test_the_wrapper_forwards_an_explicit_cli_overwrite(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    completed = subprocess.run(
        _wrapper_argv(options, _write_config(tmp_path), "--overwrite", "--dry-run"),
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.split("=" * 70)[2].strip())
    assert "--overwrite" in payload["backend_command_tokens"]


# ---------------------------------------------------------------------------
# M9: --spec is required on the CLI and the gate runs before the config
# ---------------------------------------------------------------------------


def test_a_config_only_spec_is_refused(tmp_path: Path) -> None:
    options = base_options(tmp_path)
    config = _write_config(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8") + f"\nspec: {options['spec']}\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            sys.executable,
            str(WRAPPER),
            "--kind", "custom_voxel",
            "--custom-voxel-config", str(config),
            "--map-manifest", options["map_manifest"],
            "--participants", options["participants"],
            "--mask", options["mask"],
            "--output", options["output"],
            "--allowed-derivatives-root", options["allowed_derivatives_root"],
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 1
    assert "requires --spec" in completed.stderr
    assert "DRY RUN" not in completed.stdout


def test_the_spec_option_is_never_taken_from_the_config(tmp_path: Path) -> None:
    args = _custom_voxel_options_namespace(tmp_path, spec=None)
    merged = wrapper._custom_voxel_options(args, {"spec": str(tmp_path / "spec.json")})
    assert merged["spec"] is None


def test_the_cli_help_documents_the_required_spec_and_the_gate() -> None:
    completed = subprocess.run(
        [sys.executable, str(WRAPPER), "--help"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 0, completed.stderr
    # argparse may wrap "research-gated" across a line, so assert on the parts
    text = " ".join(completed.stdout.split())
    assert "REQUIRED for --kind custom_voxel" in text
    assert "BEFORE any configuration file is read" in text
    assert "CLI-only" in text
    assert "DRY-RUN PLANNER ONLY" in text


def test_the_module_docstring_documents_the_cli_contract() -> None:
    doc = " ".join((planner.__doc__ or "").split())
    assert "requires ``--spec`` on" in doc
    assert "any configuration file is read" in doc
    assert "enabled execution route" in doc


# ---------------------------------------------------------------------------
# Integer options: an invalid coercion is an actionable error, never a traceback
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["abc", "12x", [1], {"a": 1}, object()],
)
def test_an_invalid_maxiter_is_refused_without_a_traceback(
    tmp_path: Path, value
) -> None:
    options = mixedlm_options(tmp_path, mixedlm_maxiter=value)
    with pytest.raises(CustomVoxelHPCError) as excinfo:
        build_backend_command(
            options,
            remote_paths={
                u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
            },
            backend_script="script/group_custom_voxel_stats.py",
        )
    assert "mixedlm_maxiter must be an integer" in str(excinfo.value)
    # a bare ValueError / TypeError would escape as a traceback
    assert isinstance(excinfo.value, CustomVoxelHPCError)


def test_a_fractional_maxiter_is_refused(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path, mixedlm_maxiter=12.5)
    with pytest.raises(CustomVoxelHPCError, match="whole number"):
        build_backend_command(
            options,
            remote_paths={
                u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
            },
            backend_script="script/group_custom_voxel_stats.py",
        )


def test_a_boolean_maxiter_is_refused(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path, mixedlm_maxiter=True)
    with pytest.raises(CustomVoxelHPCError, match="not a boolean"):
        build_backend_command(
            options,
            remote_paths={
                u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
            },
            backend_script="script/group_custom_voxel_stats.py",
        )


def test_a_maxiter_below_one_is_refused(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path, mixedlm_maxiter=0)
    with pytest.raises(CustomVoxelHPCError, match="must be >= 1"):
        build_backend_command(
            options,
            remote_paths={
                u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
            },
            backend_script="script/group_custom_voxel_stats.py",
        )


def test_an_integer_string_maxiter_is_accepted(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path, mixedlm_maxiter="150")
    tokens = shlex.split(
        build_backend_command(
            options,
            remote_paths={
                u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
            },
            backend_script="script/group_custom_voxel_stats.py",
        )
    )
    assert tokens[tokens.index("--mixedlm-maxiter") + 1] == "150"


def test_an_invalid_chunk_size_is_refused_without_a_traceback(tmp_path: Path) -> None:
    options = mixedlm_options(tmp_path, chunk_size="not-a-number")
    with pytest.raises(CustomVoxelHPCError, match="chunk_size must be an integer"):
        build_backend_command(
            options,
            remote_paths={
                u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
            },
            backend_script="script/group_custom_voxel_stats.py",
        )


# ---------------------------------------------------------------------------
# remote_dir and backend_script
# ---------------------------------------------------------------------------


def test_a_relative_remote_dir_is_refused(tmp_path: Path) -> None:
    with pytest.raises(CustomVoxelHPCError, match="must be an absolute remote path"):
        build_upload_plan(base_options(tmp_path), "uploads")


def test_a_traversing_remote_dir_is_refused(tmp_path: Path) -> None:
    with pytest.raises(CustomVoxelHPCError, match="traversal segment"):
        build_upload_plan(base_options(tmp_path), "/remote/uploads/../elsewhere")


def test_an_empty_remote_dir_still_reports_the_config_driven_message(
    tmp_path: Path,
) -> None:
    with pytest.raises(CustomVoxelHPCError, match="remote upload directory"):
        build_upload_plan(base_options(tmp_path), "   ")


def test_the_remote_target_is_built_from_the_normalised_remote_dir(
    tmp_path: Path,
) -> None:
    uploads = build_upload_plan(base_options(tmp_path), "/remote/uploads/")
    assert all(
        upload.remote_path.startswith("/remote/uploads/")
        and "//" not in upload.remote_path
        for upload in uploads
    )
    assert {u.remote_path for u in uploads} == {
        "/remote/uploads/spec.json",
        "/remote/uploads/manifest.tsv",
        "/remote/uploads/participants.tsv",
        "/remote/uploads/mask.nii.gz",
    }


@pytest.mark.parametrize("value", ["", "   ", None])
def test_an_empty_backend_script_is_refused(tmp_path: Path, value) -> None:
    options = base_options(tmp_path)
    with pytest.raises(CustomVoxelHPCError) as excinfo:
        build_backend_command(
            options,
            remote_paths={
                u.key: u.remote_path for u in build_upload_plan(options, REMOTE_DIR)
            },
            backend_script=value,
        )
    assert "backend_script is required" in str(excinfo.value)


def test_an_empty_backend_script_is_refused_before_planning(
    tmp_path: Path, monkeypatch
) -> None:
    def boom(*_args, **_kwargs):  # pragma: no cover - must never run
        raise AssertionError("nothing may be planned without a backend script")

    monkeypatch.setattr(planner, "build_upload_plan", boom)
    monkeypatch.setattr(planner, "build_backend_command", boom)
    with pytest.raises(CustomVoxelHPCError, match="backend_script is required"):
        prepare_custom_voxel_submission(
            base_options(tmp_path),
            remote_dir=REMOTE_DIR,
            backend_script="",
            rscript="Rscript",
            smoothest="smoothest",
            dry_run=True,
        )


def test_a_relative_remote_dir_is_refused_before_planning(
    tmp_path: Path, monkeypatch
) -> None:
    def boom(*_args, **_kwargs):  # pragma: no cover - must never run
        raise AssertionError("nothing may be planned for an invalid remote dir")

    monkeypatch.setattr(planner, "build_upload_plan", boom)
    monkeypatch.setattr(planner, "build_backend_command", boom)
    with pytest.raises(CustomVoxelHPCError, match="absolute remote path"):
        prepare_custom_voxel_submission(
            base_options(tmp_path),
            remote_dir="uploads",
            backend_script="script/group_custom_voxel_stats.py",
            rscript="Rscript",
            smoothest="smoothest",
            dry_run=True,
        )


# ---------------------------------------------------------------------------
# Remote containment is lexical: a local symlink must not change the outcome
# ---------------------------------------------------------------------------


def test_a_local_symlink_cannot_make_a_remote_output_look_outside(
    tmp_path: Path,
) -> None:
    """A lexical remote path inside the root stays inside, symlink or not."""
    root = tmp_path / "root"
    root.mkdir()
    escape = tmp_path / "escape"
    escape.mkdir()
    (root / "link").symlink_to(escape, target_is_directory=True)

    options = base_options(tmp_path)
    options["allowed_derivatives_root"] = str(root)
    # lexically inside the root; Path.resolve() would follow the local symlink
    # into tmp_path/escape and wrongly refuse a *remote* path
    options["output"] = str(root / "link" / "run")
    validate_output_paths(options)


def test_a_local_symlink_cannot_make_a_remote_output_look_inside(
    tmp_path: Path,
) -> None:
    """A lexically outside remote path stays outside, symlink or not."""
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    # a symlink that would resolve "other" back inside the root
    (root / "other").symlink_to(root / "sub", target_is_directory=True)

    options = base_options(tmp_path)
    options["allowed_derivatives_root"] = str(root / "sub")
    options["output"] = str(root / "other" / "run")
    with pytest.raises(CustomVoxelHPCError, match="outside the allowed derivatives"):
        validate_output_paths(options)


def test_remote_validation_never_touches_the_local_filesystem(
    tmp_path: Path,
) -> None:
    """Neither path exists; validation is pure and must still be exact."""
    options = base_options(tmp_path)
    options["allowed_derivatives_root"] = "/nonexistent-remote/derivatives"
    options["output"] = "/nonexistent-remote/derivatives/./run/"
    validate_output_paths(options)

    options["output"] = "/nonexistent-remote/derivatives/../elsewhere/run"
    with pytest.raises(CustomVoxelHPCError, match="traversal segment"):
        validate_output_paths(options)


# ---------------------------------------------------------------------------
# M5: an invalid --custom-voxel-config is a normal actionable CLI error
# ---------------------------------------------------------------------------


def _assert_actionable(completed, needle: str) -> None:
    assert completed.returncode == 1, completed.stderr
    assert completed.stderr.startswith("Error:"), completed.stderr
    assert needle in completed.stderr
    # no traceback ever escapes the CLI
    assert "Traceback" not in completed.stderr
    assert "DRY RUN" not in completed.stdout


def _bad_config_run(tmp_path: Path, config: Path, *extra: str, spec=None):
    options = base_options(tmp_path, spec=spec)
    before = sorted(str(p) for p in tmp_path.rglob("*"))
    completed = subprocess.run(
        _wrapper_argv(options, config, "--dry-run", *extra),
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert sorted(str(p) for p in tmp_path.rglob("*")) == before
    return completed


def test_a_malformed_yaml_config_is_an_actionable_error(tmp_path: Path) -> None:
    config = tmp_path / "broken.yaml"
    config.write_text("remote_dir: [unclosed\n", encoding="utf-8")
    _assert_actionable(_bad_config_run(tmp_path, config), "invalid YAML")


def test_a_malformed_json_config_is_an_actionable_error(tmp_path: Path) -> None:
    config = tmp_path / "broken.json"
    config.write_text('{"remote_dir": ', encoding="utf-8")
    _assert_actionable(_bad_config_run(tmp_path, config), "invalid JSON")


def test_a_non_mapping_yaml_config_is_an_actionable_error(tmp_path: Path) -> None:
    config = tmp_path / "list.yaml"
    config.write_text("- remote_dir\n- backend_script\n", encoding="utf-8")
    _assert_actionable(_bad_config_run(tmp_path, config), "must be a mapping")


def test_a_non_mapping_json_config_is_an_actionable_error(tmp_path: Path) -> None:
    config = tmp_path / "scalar.json"
    config.write_text('"just a string"', encoding="utf-8")
    _assert_actionable(_bad_config_run(tmp_path, config), "must be a mapping")


def test_a_numeric_json_config_is_an_actionable_error(tmp_path: Path) -> None:
    config = tmp_path / "number.json"
    config.write_text("42", encoding="utf-8")
    _assert_actionable(_bad_config_run(tmp_path, config), "must be a mapping")


def test_a_directory_config_is_an_actionable_error(tmp_path: Path) -> None:
    config = tmp_path / "configdir"
    config.mkdir()
    _assert_actionable(_bad_config_run(tmp_path, config), "is not a file")


def test_an_unreadable_config_is_an_actionable_error(tmp_path: Path) -> None:
    config = tmp_path / "binary.yaml"
    config.write_bytes(b"\xff\xfe\x00\x80not-utf8")
    _assert_actionable(_bad_config_run(tmp_path, config), "cannot read")


def test_a_missing_config_is_an_actionable_error(tmp_path: Path) -> None:
    config = tmp_path / "absent.yaml"
    _assert_actionable(_bad_config_run(tmp_path, config), "config not found")


def test_the_research_gate_still_precedes_a_malformed_config(tmp_path: Path) -> None:
    config = tmp_path / "broken.yaml"
    config.write_text("remote_dir: [unclosed\n", encoding="utf-8")
    completed = _bad_config_run(
        tmp_path, config, spec=mixedlm_spec_payload(inference="fdr")
    )
    assert completed.returncode == 1
    assert "RESEARCH ONLY" in completed.stderr
    assert "invalid YAML" not in completed.stderr
    assert "Traceback" not in completed.stderr


def test_the_dry_run_only_refusal_still_precedes_a_malformed_config(
    tmp_path: Path,
) -> None:
    config = tmp_path / "broken.yaml"
    config.write_text("remote_dir: [unclosed\n", encoding="utf-8")
    options = base_options(tmp_path)
    completed = subprocess.run(
        _wrapper_argv(options, config),
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 1
    assert "DRY-RUN PLANNER ONLY" in completed.stderr
    assert "invalid YAML" not in completed.stderr
    assert "Traceback" not in completed.stderr


def test_a_malformed_config_never_reaches_a_subprocess_or_a_write(
    tmp_path: Path, monkeypatch
) -> None:
    config = tmp_path / "broken.yaml"
    config.write_text("remote_dir: [unclosed\n", encoding="utf-8")
    calls: list[str] = []

    def boom(*_args, **_kwargs):  # pragma: no cover - must never run
        calls.append("subprocess")
        raise AssertionError("a malformed config must stop before any subprocess")

    monkeypatch.setattr(wrapper.subprocess, "run", boom)
    options = base_options(tmp_path)
    args = _wrapper_namespace(tmp_path, options)
    args.custom_voxel_config = str(config)
    assert wrapper._submit_custom_voxel(args) == 1
    assert calls == []


def test_the_loader_wraps_every_expected_config_failure(tmp_path: Path) -> None:
    """The loader itself never raises a bare YAMLError / JSONDecodeError."""
    cases = {
        "broken.yaml": "remote_dir: [unclosed\n",
        "broken.json": '{"remote_dir": ',
        "list.yaml": "- a\n- b\n",
        "scalar.json": '"text"',
    }
    for name, text in cases.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        with pytest.raises(wrapper.CustomVoxelConfigError) as excinfo:
            wrapper._load_custom_voxel_config(str(path))
        assert isinstance(excinfo.value, ValueError)
        assert str(excinfo.value).strip()

    with pytest.raises(wrapper.CustomVoxelConfigError):
        wrapper._load_custom_voxel_config(str(tmp_path / "absent.yaml"))
    with pytest.raises(wrapper.CustomVoxelConfigError):
        wrapper._load_custom_voxel_config(str(tmp_path))


def test_an_empty_config_file_is_still_an_empty_mapping(tmp_path: Path) -> None:
    config = tmp_path / "empty.yaml"
    config.write_text("", encoding="utf-8")
    assert wrapper._load_custom_voxel_config(str(config)) == {}
