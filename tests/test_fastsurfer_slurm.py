"""Focused, synthetic-only tests for ``neuconn_app.utils.fastsurfer_slurm``.

No cluster, no container, no submission: every script is rendered from
synthetic fixtures and checked with ``bash -n`` through a subprocess, and every
embedded Python heredoc is compiled.  Nothing here executes a SLURM command.
"""

from __future__ import annotations

import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import fastsurfer_slurm as sl  # noqa: E402
from neuconn_app.utils.fastsurfer_spec import (  # noqa: E402
    DEVICE_CLASS_CPU,
    DEVICE_CLASS_GPU,
    STAGE_SEG,
    STAGE_SURF,
    SpecRefused,
)
from tests.fastsurfer_backend_fixtures import (  # noqa: E402
    SYNTH_CPU_A,
    SYNTH_GPU_A,
    SYNTH_GPU_B,
    SYNTH_GPU_MODEL_A,
    synthetic_config,
    synthetic_evidence,
    synthetic_pools,
    synthetic_session,
    synthetic_spec,
)

GPU_PARTITION = SYNTH_GPU_A
CPU_PARTITION = SYNTH_CPU_A


def _codes(exc: SpecRefused):
    return set(exc.codes)


def _dag(**kwargs):
    params = {
        "spec": synthetic_spec(),
        "pools": synthetic_pools(),
        "evidence": synthetic_evidence(),
        "attempts": {},
        "default_attempt": sl.AttemptRecord(attempt_id="a01"),
    }
    params.update(kwargs)
    return sl.build_stage_dag(**params)


def _render(spec, task, *, partition=None, gres=None):
    if partition is None:
        partition = GPU_PARTITION if task.stage == STAGE_SEG else CPU_PARTITION
    if gres is None:
        gres = "gpu:1" if task.stage == STAGE_SEG else ""
    return sl.render_stage_script(
        spec=spec,
        task=task,
        partition=partition,
        pool=partition,
        gres=gres,
        expected_gpu_models=(SYNTH_GPU_MODEL_A,) if task.stage == STAGE_SEG else (),
    )


def _bash_n(script: str, tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    path.write_text(script, encoding="utf-8")
    result = subprocess.run(
        ["bash", "-n", str(path)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def _exec_tokens(script: str):
    """Return the token list of the rendered ``singularity exec`` line."""

    for line in script.splitlines():
        if line.startswith("singularity exec "):
            return shlex.split(line)
    raise AssertionError("no singularity exec line was rendered")


def _heredoc_bodies(script: str):
    return re.findall(r"<<'(\w+)'\n(.*?)\n\1\n", script, re.S)


# ---------------------------------------------------------------------------
# The stage DAG
# ---------------------------------------------------------------------------


def test_dag_has_a_gpu_seg_then_a_cpu_surf_per_session():
    dag = _dag()
    assert [task.stage for task in dag.tasks] == [
        STAGE_SEG,
        STAGE_SURF,
        STAGE_SEG,
        STAGE_SURF,
    ]
    assert dag.by_stage(STAGE_SEG)[0].device_class == DEVICE_CLASS_GPU
    assert dag.by_stage(STAGE_SURF)[0].device_class == DEVICE_CLASS_CPU
    assert dag.by_stage(STAGE_SEG)[0].device == "cuda"
    assert dag.by_stage(STAGE_SURF)[0].device == "cpu"


def test_independent_sessions_fan_out():
    dag = _dag()
    assert len({task.task_key for task in dag.tasks}) == 4
    assert len(dag.by_stage(STAGE_SEG)) == 2


def test_both_stages_share_the_same_subjects_root_and_sid():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    seg = dag.by_stage(STAGE_SEG)[0]
    surf = dag.by_stage(STAGE_SURF)[0]
    assert seg.subjects_root == surf.subjects_root
    assert seg.sid == surf.sid
    assert seg.subject_dir == surf.subject_dir
    assert seg.subject_dir == f"{seg.subjects_root}/{seg.sid}"


def test_per_stage_logs_and_manifests_live_outside_subjects_root():
    dag = _dag()
    for task in dag.tasks:
        assert not task.stage_dir.startswith(task.subjects_root)
        assert not task.manifest_path.startswith(task.subjects_root)
        assert task.output_root.endswith(f"/{task.stage}")
        assert task.stage_dir == f"{task.output_root}/logs"
        assert task.manifest_path == f"{task.stage_dir}/manifest.json"


def test_both_stages_use_the_same_pinned_image():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    for task in dag.tasks:
        manifest = sl.build_stage_manifest(
            spec=spec, task=task, partition="p", pool="p", gres="gpu:1"
        )
        assert manifest["image_reference"] == spec.image.reference
        assert manifest["sif_sha256"] == spec.image.sif_sha256


def test_unverified_second_gpu_pool_is_excluded_and_recorded():
    dag = _dag(pools=synthetic_pools(gpu_b_verified=False))
    assert dag.partitions_by_stage[STAGE_SEG] == (SYNTH_GPU_A,)
    assert "pool_unverified" in {item.code for item in dag.pool_exclusions}


def test_verified_second_gpu_pool_joins_the_candidates():
    dag = _dag(pools=synthetic_pools(gpu_b_verified=True))
    assert dag.partitions_by_stage[STAGE_SEG] == (SYNTH_GPU_A, SYNTH_GPU_B)
    assert dag.pool_exclusions == ()


def test_surf_stage_never_uses_a_gpu_pool():
    dag = _dag(pools=synthetic_pools(gpu_b_verified=True))
    assert dag.partitions_by_stage[STAGE_SURF] == (SYNTH_CPU_A,)


def test_no_gpu_pool_refuses_the_dag_without_a_cpu_fallback():
    pools = tuple(
        pool for pool in synthetic_pools() if pool.device_class == DEVICE_CLASS_CPU
    )
    with pytest.raises(SpecRefused) as excinfo:
        _dag(pools=pools)
    assert "pool_no_eligible_nodes" in _codes(excinfo.value)


def test_time_limit_mismatch_excludes_the_pool_by_default():
    pools = synthetic_pools(gpu_a_time="00:30:00", gpu_b_time="1-00:00:00",
                            gpu_b_verified=True)
    dag = _dag(pools=pools)
    assert dag.partitions_by_stage[STAGE_SEG] == (SYNTH_GPU_B,)
    assert "pool_time_limit_exceeded" in {item.code for item in dag.pool_exclusions}


def test_strict_time_limits_refuse_the_whole_dag_with_exclusion_details():
    pools = synthetic_pools(gpu_a_time="00:30:00", gpu_b_time="1-00:00:00",
                            gpu_b_verified=True)
    with pytest.raises(SpecRefused) as excinfo:
        _dag(pools=pools, strict_pool_time_limits=True)
    assert "pool_time_limit_exceeded" in _codes(excinfo.value)


def test_unverified_capability_refuses_the_dag():
    with pytest.raises(SpecRefused) as excinfo:
        _dag(evidence=synthetic_evidence(include_gpu=False))
    assert "capability_unverified" in _codes(excinfo.value)


def test_missing_surface_capability_refuses_the_dag():
    with pytest.raises(SpecRefused) as excinfo:
        _dag(evidence=synthetic_evidence(surfaces_supported=False))
    assert "capability_surfaces_unsupported" in _codes(excinfo.value)


def test_missing_nv_capability_refuses_the_dag():
    with pytest.raises(SpecRefused) as excinfo:
        _dag(evidence=synthetic_evidence(supports_nv=False))
    assert "capability_nv_unsupported" in _codes(excinfo.value)


def test_image_reference_must_match_the_configured_image():
    config = synthetic_config()
    config["hpc"]["singularity_images"]["fastsurfer"] = "/srv/synthetic/software/other.sif"
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(config=config)
    assert "image_reference_invalid" in _codes(excinfo.value)


def test_existing_task_output_root_is_never_overwritten():
    spec = synthetic_spec()
    root = sl.resolve_task_output_root(spec, spec.sessions[0], "a01", STAGE_SEG)
    with pytest.raises(SpecRefused) as excinfo:
        _dag(spec=spec, existing_roots=[root])
    assert "root_exists_requires_attempt" in _codes(excinfo.value)


def test_a_new_attempt_id_gets_a_new_root():
    spec = synthetic_spec()
    session = spec.sessions[0]
    old_root = sl.resolve_attempt_root(spec, session, "a01")
    retry = sl.AttemptRecord(attempt_id="a02", reason="retry", approval_id="approval-1")
    dag = _dag(
        spec=spec,
        existing_roots=[old_root],
        attempts={
            "sub-001/ses-01/seg": retry,
            "sub-001/ses-01/surf": retry,
        },
    )
    first = dag.by_stage(STAGE_SEG)[0]
    assert first.task_key == "sub-001/ses-01/seg"
    assert first.attempt.attempt_id == "a02"
    assert not first.stage_dir.startswith(old_root)


def test_adding_a_session_never_moves_an_existing_session_root():
    one = synthetic_spec(sessions=(synthetic_session(subject="sub-001"),))
    two = synthetic_spec(
        sessions=(
            synthetic_session(subject="sub-001"),
            synthetic_session(subject="sub-002"),
        )
    )
    assert sl.resolve_attempt_root(
        one, one.sessions[0], "a01"
    ) == sl.resolve_attempt_root(two, two.session_for("sub-001", "ses-01"), "a01")


def test_attempt_root_carries_version_stream_session_hash_and_attempt():
    spec = synthetic_spec()
    session = spec.sessions[0]
    root = sl.resolve_attempt_root(spec, session, "a01")
    assert root.endswith(f"/{spec.pipeline_version}/{spec.stream}/{session.session_hash}/a01")
    assert root.startswith(spec.remote.output_root)


@pytest.mark.parametrize("attempt_id", ["", "a/b", "..", "a b", "../x"])
def test_attempt_id_is_validated_before_any_path_is_derived(attempt_id: str):
    spec = synthetic_spec()
    with pytest.raises(SpecRefused) as excinfo:
        sl.resolve_attempt_root(spec, spec.sessions[0], attempt_id)
    assert "attempt_id_invalid" in _codes(excinfo.value)


def test_retry_attempt_requires_an_approval_id():
    with pytest.raises(SpecRefused) as excinfo:
        sl.AttemptRecord(attempt_id="a02", reason="retry")
    assert "retry_requires_approval" in _codes(excinfo.value)


def test_unknown_attempt_reason_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        sl.AttemptRecord(attempt_id="a02", reason="automatic")
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_dag_binds_its_hashes():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    assert dag.spec_hash == spec.spec_hash
    assert dag.batch_hash == spec.batch_hash
    assert dag.config_hash == spec.config_hash


# ---------------------------------------------------------------------------
# Manifests
# ---------------------------------------------------------------------------


def test_gpu_manifest_records_image_hashes_t1_hashes_and_gpu_block():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    manifest = sl.build_stage_manifest(
        spec=spec,
        task=dag.by_stage(STAGE_SEG)[0],
        partition=GPU_PARTITION,
        pool=GPU_PARTITION,
        gres="gpu:1",
        expected_gpu_models=(SYNTH_GPU_MODEL_A,),
    )
    assert manifest["spec_hash"] == spec.spec_hash
    assert manifest["batch_hash"] == spec.batch_hash
    assert manifest["session_hash"]
    assert manifest["config_hash"] == spec.config_hash
    assert manifest["sif_sha256"] == spec.image.sif_sha256
    assert manifest["image_sha256"] == spec.image.image_sha256
    assert manifest["t1_source_hashes"]
    assert manifest["t1_input_sha256"]
    assert manifest["subject_dir"].endswith(manifest["sid"])
    assert manifest["gpu"]["expected_models"] == [SYNTH_GPU_MODEL_A]
    assert manifest["gpu"]["observed_models"] == []


def test_cpu_manifest_records_no_gpu_block():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    manifest = sl.build_stage_manifest(
        spec=spec, task=dag.by_stage(STAGE_SURF)[0], partition=CPU_PARTITION,
        pool=CPU_PARTITION, gres="",
    )
    assert "gpu" not in manifest


def test_expected_fields_are_exact_key_values():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    manifest = sl.build_stage_manifest(
        spec=spec, task=dag.by_stage(STAGE_SEG)[0], partition=GPU_PARTITION,
        pool=GPU_PARTITION, gres="gpu:1",
    )
    expected = sl.manifest_expected_fields(manifest)
    assert expected["spec_hash"] == spec.spec_hash
    assert expected["t1_source_hashes"] == manifest["t1_source_hashes"]
    assert "node" not in expected
    assert "gpu" not in expected


def test_verify_manifest_document_accepts_the_matching_manifest():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    manifest = sl.build_stage_manifest(
        spec=spec, task=dag.by_stage(STAGE_SEG)[0], partition=GPU_PARTITION,
        pool=GPU_PARTITION, gres="gpu:1",
    )
    expected = sl.manifest_expected_fields(manifest)
    assert sl.verify_manifest_document(manifest, expected) == ()


def test_verify_manifest_document_detects_a_tampered_field():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    manifest = sl.build_stage_manifest(
        spec=spec, task=dag.by_stage(STAGE_SEG)[0], partition=GPU_PARTITION,
        pool=GPU_PARTITION, gres="gpu:1",
    )
    expected = sl.manifest_expected_fields(manifest)
    tampered = dict(manifest)
    tampered["spec_hash"] = "0" * 64
    refusals = sl.verify_manifest_document(tampered, expected)
    assert refusals
    assert refusals[0].code == "manifest_verification_failed"


def test_surf_dependency_names_the_declared_upstream_attempt():
    dag = _dag()
    surf = dag.by_stage(STAGE_SURF)[0]
    assert surf.dependency is not None
    assert surf.dependency.upstream_task_key.endswith(STAGE_SEG)
    assert surf.dependency.upstream_attempt_id == "a01"
    assert surf.dependency.expected_fields
    assert surf.dependency.upstream_manifest_path.endswith("/seg/logs/manifest.json")


def test_a_dependency_without_expectations_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        sl.StageDependency(
            upstream_task_key="x",
            upstream_attempt_id="a01",
            upstream_manifest_path="/m.json",
            expected_fields={},
        )
    assert "manifest_verification_failed" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# Rendered commands: the exact upstream contract
# ---------------------------------------------------------------------------


def test_seg_command_uses_the_exact_upstream_flags():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    task = dag.by_stage(STAGE_SEG)[0]
    tokens = _exec_tokens(_render(spec, task))
    assert tokens[0:2] == ["singularity", "exec"]
    assert "--nv" in tokens
    assert "--sd" in tokens and tokens[tokens.index("--sd") + 1] == task.subjects_root
    assert "--sid" in tokens and tokens[tokens.index("--sid") + 1] == task.sid
    assert (
        "--fs_license" in tokens
        and tokens[tokens.index("--fs_license") + 1] == spec.remote.license_path
    )
    assert "--t1" in tokens and tokens[tokens.index("--t1") + 1] == task.t1_remote_path
    assert "--seg_only" in tokens
    assert "--surf_only" not in tokens
    assert tokens[tokens.index("--device") + 1] == "cuda"
    assert tokens[-2:] == ["--threads", "8"]


def test_surf_command_uses_surf_only_and_no_t1():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    task = dag.by_stage(STAGE_SURF)[0]
    tokens = _exec_tokens(_render(spec, task))
    assert "--surf_only" in tokens
    assert "--seg_only" not in tokens
    assert "--t1" not in tokens
    assert "--nv" not in tokens
    assert tokens[tokens.index("--device") + 1] == "cpu"
    assert tokens[tokens.index("--sd") + 1] == task.subjects_root
    assert tokens[tokens.index("--sid") + 1] == task.sid


def test_no_invented_flag_appears_in_any_rendered_command():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    for task in dag.tasks:
        tokens = _exec_tokens(_render(spec, task))
        for invented in sl.INVENTED_FLAGS:
            assert invented not in tokens


def test_assert_no_invented_flags_refuses_a_poisoned_command():
    with pytest.raises(SpecRefused) as excinfo:
        sl.assert_no_invented_flags(["run_fastsurfer.sh", "--surf"])
    assert "stage_command_invalid" in _codes(excinfo.value)


def test_a_configured_reserved_flag_is_refused_at_render_time():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    task = dag.by_stage(STAGE_SEG)[0]
    poisoned = sl.StageTask(**{**task.__dict__, "stage": STAGE_SEG})
    spec_stages = dict(spec.stages)
    spec_stages[STAGE_SEG] = type(spec.stages[STAGE_SEG])(
        **{**spec.stages[STAGE_SEG].__dict__, "extra_args": ("--device", "cpu")}
    )
    from neuconn_app.utils.fastsurfer_spec import FastSurferSpec

    poisoned_spec = FastSurferSpec(
        **{**spec.__dict__, "stages": spec_stages}
    )
    with pytest.raises(SpecRefused) as excinfo:
        _render(poisoned_spec, poisoned)
    assert "stage_command_invalid" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# Rendered scripts
# ---------------------------------------------------------------------------


def test_gpu_script_carries_only_gpu_flags():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    script = _render(spec, dag.by_stage(STAGE_SEG)[0])
    assert "#SBATCH --gres=gpu:1" in script
    assert "--nv" in script
    assert "--device cuda" in script
    assert "module load singularity" in script
    assert "module load cuda" in script


def test_cpu_script_carries_no_gpu_flags():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    script = _render(spec, dag.by_stage(STAGE_SURF)[0])
    assert "--nv" not in script
    assert "#SBATCH --gres" not in script
    assert "--device cpu" in script
    assert "module load cuda" not in script


def test_script_states_account_umask_profile_and_full_logs():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    script = _render(spec, dag.by_stage(STAGE_SEG)[0])
    assert f"#SBATCH --account={spec.account}" in script
    assert "umask 002" in script
    assert "source /etc/profile" in script
    assert "#SBATCH --output=" in script and "job_%j.out" in script
    assert "#SBATCH --error=" in script and "job_%j.err" in script


def test_script_uses_exactly_the_given_partition_and_no_array_or_dependency():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    script = _render(spec, dag.by_stage(STAGE_SEG)[0], partition=SYNTH_GPU_B)
    assert f"#SBATCH --partition={SYNTH_GPU_B}" in script
    assert SYNTH_GPU_A not in script
    assert "--array" not in script
    assert "--dependency" not in script
    assert "afterok" not in script


def test_script_never_pins_a_node():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    for task in dag.tasks:
        script = _render(spec, task)
        assert "--nodelist" not in script
        assert "--node-list" not in script


def test_assert_no_nodelist_refuses_a_poisoned_script():
    with pytest.raises(SpecRefused) as excinfo:
        sl.assert_no_nodelist("#SBATCH --nodelist=node-01\n")
    assert "nodelist_forbidden" in _codes(excinfo.value)


def test_seg_script_has_no_dead_verifier_definition():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    script = _render(spec, dag.by_stage(STAGE_SEG)[0])
    assert "fs_verify_manifest() {" not in script
    assert "FS_UPSTREAM_MANIFEST=" not in script


def test_seg_script_guards_the_t1_input_but_surf_script_does_not():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    seg_script = _render(spec, dag.by_stage(STAGE_SEG)[0])
    surf_script = _render(spec, dag.by_stage(STAGE_SURF)[0])
    assert 'if [ ! -f "$FS_T1_PATH" ]; then' in seg_script
    assert 'if [ ! -f "$FS_T1_PATH" ]; then' not in surf_script


def test_surf_script_verifies_the_upstream_manifest_with_a_json_reader():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    script = _render(spec, dag.by_stage(STAGE_SURF)[0])
    assert "fs_verify_manifest() {" in script
    assert "json.load" in script
    assert "grep -Fq" not in script
    assert "FS_UPSTREAM_MANIFEST=" in script


def test_gpu_probe_is_written_to_a_file_and_parsed_without_a_pipe():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    script = _render(spec, dag.by_stage(STAGE_SEG)[0])
    assert '> "$FS_GPU_PROBE"' in script
    assert "nvidia-smi --query-gpu=name --format=csv,noheader" in script
    assert "nvidia-smi --query-gpu=driver_version --format=csv,noheader" in script
    assert "nvidia-smi --query-gpu=name --format=csv,noheader | " not in script
    assert "nvidia-smi --query-gpu=name,driver_version" not in script


def test_gpu_qc_failure_marks_the_manifest_and_fails_the_job():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    script = _render(spec, dag.by_stage(STAGE_SEG)[0])
    assert 'if [ "$FS_QC_STATUS" != "pass" ]; then' in script
    assert "fs_write_manifest" in script
    assert "GPU QC failed" in script
    assert "exit 1" in script


def test_manifest_is_written_by_a_json_writer_not_a_heredoc_of_json():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    script = _render(spec, dag.by_stage(STAGE_SEG)[0])
    assert "json.dump" in script
    assert "FS_MANIFEST_STATIC=" in script


def test_a_malformed_partition_label_is_refused_at_render_time():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    with pytest.raises(SpecRefused) as excinfo:
        _render(spec, dag.by_stage(STAGE_SEG)[0], partition="bad partition")
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_a_missing_gpu_gres_is_refused_at_render_time():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    with pytest.raises(SpecRefused) as excinfo:
        _render(spec, dag.by_stage(STAGE_SEG)[0], gres="")
    assert "pool_gres_missing" in _codes(excinfo.value)


def test_a_malformed_gpu_gres_is_refused_at_render_time():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    with pytest.raises(SpecRefused) as excinfo:
        _render(spec, dag.by_stage(STAGE_SEG)[0], gres="gpu")
    assert "pool_gres_invalid" in _codes(excinfo.value)


def test_a_malformed_memory_is_refused_at_render_time():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    task = dag.by_stage(STAGE_SEG)[0]
    broken = sl.StageTask(**{**task.__dict__, "memory": "32X"})
    with pytest.raises(SpecRefused) as excinfo:
        _render(spec, broken)
    assert "stage_resource_invalid" in _codes(excinfo.value)


def test_a_device_class_mismatch_is_refused():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    task = dag.by_stage(STAGE_SEG)[0]
    broken = sl.StageTask(**{**task.__dict__, "device_class": DEVICE_CLASS_CPU, "device": "cpu"})
    with pytest.raises(SpecRefused) as excinfo:
        _render(spec, broken)
    assert "stage_device_mismatch" in _codes(excinfo.value)


def test_a_task_whose_output_escapes_the_root_is_refused():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    task = dag.by_stage(STAGE_SEG)[0]
    broken = sl.StageTask(**{**task.__dict__, "subjects_root": "/somewhere/else"})
    with pytest.raises(SpecRefused) as excinfo:
        _render(spec, broken)
    assert "root_confinement_violation" in _codes(excinfo.value)


def test_script_records_the_spec_batch_and_session_hash():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    script = _render(spec, dag.by_stage(STAGE_SEG)[0])
    assert spec.spec_hash in script
    assert spec.config_hash in script
    assert spec.batch_hash in script
    assert dag.by_stage(STAGE_SEG)[0].session_hash in script


# ---------------------------------------------------------------------------
# bash -n and embedded Python
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stage", [STAGE_SEG, STAGE_SURF])
def test_every_rendered_script_is_bash_n_clean(stage: str, tmp_path: Path):
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    script = _render(spec, dag.by_stage(stage)[0])
    _bash_n(script, tmp_path, f"{stage}.sh")


def test_retry_dag_scripts_are_bash_n_clean(tmp_path: Path):
    spec = synthetic_spec()
    retry = sl.AttemptRecord(attempt_id="a02", reason="retry", approval_id="approval-1")
    dag = _dag(
        spec=spec,
        attempts={
            "sub-001/ses-01/seg": retry,
            "sub-001/ses-01/surf": retry,
        },
    )
    for task in dag.tasks:
        _bash_n(_render(spec, task), tmp_path, f"retry-{task.task_key.replace('/', '_')}.sh")


def test_multi_pool_scripts_are_bash_n_clean(tmp_path: Path):
    spec = synthetic_spec()
    dag = _dag(spec=spec, pools=synthetic_pools(gpu_b_verified=True))
    for task in dag.tasks:
        partition = SYNTH_GPU_B if task.stage == STAGE_SEG else CPU_PARTITION
        _bash_n(
            _render(spec, task, partition=partition),
            tmp_path,
            f"multipool-{task.task_key.replace('/', '_')}.sh",
        )


def test_every_embedded_python_heredoc_compiles():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    for task in dag.tasks:
        script = _render(spec, task)
        bodies = _heredoc_bodies(script)
        assert bodies, task.task_key
        for name, body in bodies:
            compile(body, name, "exec")


def test_dag_serialises_for_inspection():
    dag = _dag()
    payload = dag.to_dict()
    assert payload["tasks"]
    assert payload["partitions_by_stage"][STAGE_SEG] == [SYNTH_GPU_A]
    assert payload["partitions_by_stage"][STAGE_SURF] == [SYNTH_CPU_A]


# ---------------------------------------------------------------------------
# Surface ``--sd`` comes from the DECLARED upstream segmentation task
# ---------------------------------------------------------------------------


def _mixed_attempt_dag(*, seg_attempt, surf_attempt):
    spec = synthetic_spec()
    return build_stage_dag_with_attempts(spec, seg_attempt=seg_attempt, surf_attempt=surf_attempt)


def build_stage_dag_with_attempts(*, spec, seg_attempt, surf_attempt):
    attempts = {
        "sub-001/ses-01/seg": seg_attempt,
        "sub-001/ses-01/surf": surf_attempt,
    }
    return _dag(spec=spec, attempts=attempts)


def test_surf_sd_is_the_declared_upstream_seg_subjects_root():
    spec = synthetic_spec()
    dag = build_stage_dag_with_attempts(
        spec=spec,
        seg_attempt=sl.AttemptRecord(
            attempt_id="a02", reason="retry", approval_id="approval-1"
        ),
        surf_attempt=sl.AttemptRecord(attempt_id="a01"),
    )
    seg = [t for t in dag.by_stage(STAGE_SEG) if t.subject == "sub-001"][0]
    surf = [t for t in dag.by_stage(STAGE_SURF) if t.subject == "sub-001"][0]
    assert seg.attempt.attempt_id == "a02"
    assert surf.attempt.attempt_id == "a01"
    # The surface stage reads the upstream attempt's subjects root ...
    assert surf.subjects_root == seg.subjects_root
    assert surf.subject_dir == seg.subject_dir
    # ... while its own logs and manifest live under its own output root.
    assert surf.output_root != seg.output_root
    assert surf.stage_dir.startswith(surf.output_root)
    assert not surf.stage_dir.startswith(surf.subjects_root)


def test_surf_sd_is_never_derived_from_the_surf_attempt_id():
    spec = synthetic_spec()
    dag = build_stage_dag_with_attempts(
        spec=spec,
        seg_attempt=sl.AttemptRecord(attempt_id="a01"),
        surf_attempt=sl.AttemptRecord(
            attempt_id="a02", reason="retry", approval_id="approval-1"
        ),
    )
    seg = [t for t in dag.by_stage(STAGE_SEG) if t.subject == "sub-001"][0]
    surf = [t for t in dag.by_stage(STAGE_SURF) if t.subject == "sub-001"][0]
    assert surf.subjects_root == seg.subjects_root
    assert "/a02/subjects" not in surf.subjects_root
    assert surf.output_root.endswith("/a02/surf")


def test_rendered_surf_command_uses_the_upstream_sd():
    spec = synthetic_spec()
    dag = build_stage_dag_with_attempts(
        spec=spec,
        seg_attempt=sl.AttemptRecord(
            attempt_id="a02", reason="retry", approval_id="approval-1"
        ),
        surf_attempt=sl.AttemptRecord(attempt_id="a01"),
    )
    seg = [t for t in dag.by_stage(STAGE_SEG) if t.subject == "sub-001"][0]
    surf = [t for t in dag.by_stage(STAGE_SURF) if t.subject == "sub-001"][0]
    tokens = _exec_tokens(_render(spec, surf))
    assert tokens[tokens.index("--sd") + 1] == seg.subjects_root


# ---------------------------------------------------------------------------
# Second-poll root guard
# ---------------------------------------------------------------------------


def test_a_second_poll_does_not_refuse_a_task_that_already_ran():
    spec = synthetic_spec()
    first = _dag(spec=spec)
    seg = first.by_stage(STAGE_SEG)[0]
    surf = first.by_stage(STAGE_SURF)[0]

    # The second poll sees the segmentation root the first poll created; the
    # surface root does not exist yet, and the segmentation task is protected by
    # its submission record.
    second = _dag(
        spec=spec,
        existing_roots=[seg.output_root],
        protected_submission_keys=[seg.submission_key],
    )
    assert second.by_stage(STAGE_SEG)[0].submission_key == seg.submission_key
    assert second.by_stage(STAGE_SURF)[0].submission_key == surf.submission_key


def test_the_root_guard_still_applies_to_a_task_with_no_record():
    spec = synthetic_spec()
    first = _dag(spec=spec)
    surf = first.by_stage(STAGE_SURF)[0]
    with pytest.raises(SpecRefused) as excinfo:
        _dag(spec=spec, existing_roots=[surf.output_root])
    assert "root_exists_requires_attempt" in _codes(excinfo.value)


def test_the_root_guard_ignores_the_shared_subjects_root():
    spec = synthetic_spec()
    first = _dag(spec=spec)
    seg = first.by_stage(STAGE_SEG)[0]
    # The shared subjects root is never the guarded quantity: both stages of one
    # attempt legitimately write into it.
    second = _dag(spec=spec, existing_roots=[seg.subjects_root])
    assert second.by_stage(STAGE_SURF)[0].subjects_root == seg.subjects_root


# ---------------------------------------------------------------------------
# Memory forms accepted from real configuration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("memory", ["32G", "48GB", "32GiB", "512M", "1T", "2KiB"])
def test_accepted_memory_forms(memory: str):
    config = synthetic_config(seg_mem=memory)
    spec = synthetic_spec(config=config)
    assert spec.stage(STAGE_SEG).memory == memory


@pytest.mark.parametrize("memory", ["32", "32X", "G", "32 GB", "3.5G"])
def test_rejected_memory_forms(memory: str):
    config = synthetic_config(seg_mem=memory)
    with pytest.raises(SpecRefused) as excinfo:
        synthetic_spec(config=config)
    assert "stage_resource_invalid" in _codes(excinfo.value)


def test_the_shipped_workload_memory_values_are_accepted():
    from neuconn_app.utils.fastsurfer_spec import MEMORY_RE

    assert MEMORY_RE.match("32G")
    assert MEMORY_RE.match("48GB")
