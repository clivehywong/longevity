"""EXECUTING end-to-end tests for the rendered FastSurfer scripts.

These tests **actually run** rendered scripts in a sandbox with a stub
``singularity`` and a stub ``nvidia-smi`` on ``PATH``.  No real container, no
real GPU, no cluster, no real data: the stubs record the command line they were
given and create the subject directory FastSurfer would have created.

They exist because a rendering-only test cannot catch a runtime defect in the
embedded ``python3`` helpers -- the F1 defect (the manifest writer parsed a file
*path* as JSON) only appears after FastSurfer has already finished.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import fastsurfer_slurm as sl  # noqa: E402
from neuconn_app.utils.fastsurfer_spec import STAGE_SEG, STAGE_SURF  # noqa: E402
from tests.fastsurfer_backend_fixtures import (  # noqa: E402
    SYNTH_GPU_MODEL_A,
    synthetic_config,
    synthetic_evidence,
    synthetic_pin,
    synthetic_pools,
    synthetic_session,
)
from neuconn_app.utils.fastsurfer_spec import build_spec  # noqa: E402

GPU_PARTITION = "synth_pool_gpu_a"
CPU_PARTITION = "synth_pool_cpu_a"

_SINGULARITY_STUB = """#!/bin/bash
sd=""
sid=""
stage_flag=""
t1=""
while [ $# -gt 0 ]; do
    case "$1" in
        --sd) sd="$2"; shift 2 ;;
        --sid) sid="$2"; shift 2 ;;
        --t1) t1="$2"; shift 2 ;;
        --seg_only|--surf_only) stage_flag="$1"; shift ;;
        *) shift ;;
    esac
done
mkdir -p "$sd/$sid"
{
    echo "sd=$sd"
    echo "sid=$sid"
    echo "flag=$stage_flag"
    echo "t1=$t1"
} >> "$FS_STUB_LOG"
exit 0
"""

_NVIDIA_SMI_STUB = """#!/bin/bash
case "$*" in
    *--query-gpu=name*)
        printf '%s\\n' "$FS_STUB_GPU_MODELS"
        ;;
    *--query-gpu=driver_version*)
        printf '%s\\n' "$FS_STUB_GPU_DRIVER"
        ;;
    *)
        exit 1
        ;;
esac
"""


def _sandbox(tmp_path: Path, *, gpu_models=("SynthGPU-A",), driver="999.99"):
    """Build a self-contained project tree plus stub binaries."""

    base = tmp_path / "project"
    (base / "software").mkdir(parents=True)
    (base / "bids" / "sub-001" / "ses-01" / "anat").mkdir(parents=True)

    image_path = base / "software" / "fastsurfer-synth.sif"
    license_path = base / "software" / "license.txt"
    image_path.write_text("synthetic image placeholder\n", encoding="utf-8")
    license_path.write_text("synthetic license placeholder\n", encoding="utf-8")
    t1_path = (
        base
        / "bids"
        / "sub-001"
        / "ses-01"
        / "anat"
        / "sub-001_ses-01_desc-unbiasedaverage_T1w.nii.gz"
    )
    t1_path.write_text("synthetic t1 placeholder\n", encoding="utf-8")

    config = synthetic_config(base=str(base))
    config["hpc"]["singularity_images"]["fastsurfer"] = str(image_path)
    config["hpc"]["singularity_images"]["freesurfer_license"] = str(license_path)

    spec = build_spec(
        config=config,
        stream="cross_sectional",
        pipeline_version="2.6.1",
        image=synthetic_pin(reference=str(image_path)),
        sessions=(synthetic_session(),),
        geometry_ledger_id="synthetic-geometry-ledger",
        identity_ledger_id="synthetic-identity-ledger",
    )
    dag = sl.build_stage_dag(
        spec=spec,
        pools=synthetic_pools(),
        evidence=synthetic_evidence(),
        attempts={},
        default_attempt=sl.AttemptRecord(attempt_id="a01"),
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("singularity", _SINGULARITY_STUB), ("nvidia-smi", _NVIDIA_SMI_STUB)):
        path = bin_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    init = tmp_path / "bash_init.sh"
    init.write_text("module() { :; }\n", encoding="utf-8")

    stub_log = tmp_path / "stub.log"
    return {
        "spec": spec,
        "dag": dag,
        "bin_dir": bin_dir,
        "init": init,
        "stub_log": stub_log,
        "tmp_path": tmp_path,
        "gpu_models": gpu_models,
        "driver": driver,
    }


def _run(sandbox, task, *, path_override=None, include_python=True, prepare=None):
    spec = sandbox["spec"]
    partition = GPU_PARTITION if task.stage == STAGE_SEG else CPU_PARTITION
    gres = "gpu:1" if task.stage == STAGE_SEG else ""
    script = sl.render_stage_script(
        spec=spec,
        task=task,
        partition=partition,
        pool=partition,
        gres=gres,
        expected_gpu_models=(SYNTH_GPU_MODEL_A,) if task.stage == STAGE_SEG else (),
    )
    script_path = sandbox["tmp_path"] / f"run-{task.stage}.sh"
    script_path.write_text(script, encoding="utf-8")

    if prepare is not None:
        prepare(task)

    env = os.environ.copy()
    if include_python:
        env["PATH"] = f"{sandbox['bin_dir']}:{env['PATH']}"
    else:
        # Minimal PATH: only the stubs and the two coreutils the script needs
        # before FastSurfer starts.  ``python3`` is deliberately absent.
        shim = sandbox["tmp_path"] / "shim"
        shim.mkdir(exist_ok=True)
        for tool in ("mkdir", "hostname"):
            target = shutil.which(tool)
            assert target, tool
            (shim / tool).symlink_to(target)
        for stub in ("singularity", "nvidia-smi"):
            (shim / stub).symlink_to(sandbox["bin_dir"] / stub)
        env["PATH"] = str(shim)

    env["BASH_ENV"] = str(sandbox["init"])
    env["FS_STUB_LOG"] = str(sandbox["stub_log"])
    env["FS_STUB_GPU_MODELS"] = "\n".join(sandbox["gpu_models"])
    env["FS_STUB_GPU_DRIVER"] = sandbox["driver"]

    return subprocess.run(
        ["/bin/bash", str(script_path)],
        env=env,
        cwd=str(sandbox["tmp_path"]),
        capture_output=True,
        text=True,
        check=False,
    )


def _manifest(task) -> dict:
    return json.loads(Path(task.manifest_path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_seg_script_runs_and_writes_a_valid_manifest(tmp_path: Path):
    sandbox = _sandbox(tmp_path)
    task = sandbox["dag"].by_stage(STAGE_SEG)[0]
    result = _run(sandbox, task)

    assert result.returncode == 0, result.stderr
    manifest = _manifest(task)
    assert manifest["qc"]["status"] == "pass"
    assert manifest["gpu"]["observed_models"] == ["SynthGPU-A"]
    assert manifest["gpu"]["model_match"] is True
    assert manifest["gpu"]["driver"] == "999.99"
    assert manifest["stage"] == "seg"
    assert manifest["device"] == "cuda"
    assert manifest["node"]


def test_the_written_manifest_passes_the_pure_verifier(tmp_path: Path):
    sandbox = _sandbox(tmp_path)
    task = sandbox["dag"].by_stage(STAGE_SEG)[0]
    assert _run(sandbox, task).returncode == 0

    expected = sl.manifest_expected_fields(
        sl.build_stage_manifest(
            spec=sandbox["spec"], task=task, partition=GPU_PARTITION,
            pool=GPU_PARTITION, gres="gpu:1",
        )
    )
    assert sl.verify_manifest_document(_manifest(task), expected) == ()


def test_the_runtime_command_carries_the_real_upstream_flags(tmp_path: Path):
    sandbox = _sandbox(tmp_path)
    task = sandbox["dag"].by_stage(STAGE_SEG)[0]
    assert _run(sandbox, task).returncode == 0

    log = sandbox["stub_log"].read_text(encoding="utf-8")
    assert "flag=--seg_only" in log
    assert f"sd={task.subjects_root}" in log
    assert f"sid={task.sid}" in log
    assert f"t1={task.t1_remote_path}" in log


def test_surf_runs_after_seg_and_verifies_the_upstream_manifest(tmp_path: Path):
    sandbox = _sandbox(tmp_path)
    seg = sandbox["dag"].by_stage(STAGE_SEG)[0]
    surf = sandbox["dag"].by_stage(STAGE_SURF)[0]
    assert _run(sandbox, seg).returncode == 0
    result = _run(sandbox, surf)

    assert result.returncode == 0, result.stderr
    manifest = _manifest(surf)
    assert manifest["stage"] == "surf"
    assert manifest["device"] == "cpu"
    assert "gpu" not in manifest

    log = sandbox["stub_log"].read_text(encoding="utf-8")
    assert "flag=--surf_only" in log
    # The surface stage reads the segmentation subject in the same root.
    assert f"sd={seg.subjects_root}" in log
    assert "t1=\n" in log  # the surface stage passes no --t1


def test_surf_refuses_when_the_upstream_manifest_is_missing(tmp_path: Path):
    sandbox = _sandbox(tmp_path)
    surf = sandbox["dag"].by_stage(STAGE_SURF)[0]
    result = _run(sandbox, surf)
    assert result.returncode != 0
    assert "upstream manifest verification failed" in result.stderr


def test_surf_refuses_when_the_upstream_manifest_is_tampered(tmp_path: Path):
    sandbox = _sandbox(tmp_path)
    seg = sandbox["dag"].by_stage(STAGE_SEG)[0]
    surf = sandbox["dag"].by_stage(STAGE_SURF)[0]
    assert _run(sandbox, seg).returncode == 0

    payload = _manifest(seg)
    payload["attempt_id"] = "tampered"
    Path(seg.manifest_path).write_text(json.dumps(payload), encoding="utf-8")

    result = _run(sandbox, surf)
    assert result.returncode != 0
    assert "upstream manifest mismatch" in result.stderr


# ---------------------------------------------------------------------------
# GPU QC
# ---------------------------------------------------------------------------


def test_an_out_of_list_gpu_model_writes_the_mismatch_and_fails(tmp_path: Path):
    sandbox = _sandbox(tmp_path, gpu_models=("OtherGPU-Z",))
    task = sandbox["dag"].by_stage(STAGE_SEG)[0]
    result = _run(sandbox, task)

    assert result.returncode == 1
    assert "GPU QC failed" in result.stderr
    manifest = _manifest(task)
    assert manifest["qc"]["status"] == "fail"
    assert manifest["gpu"]["model_match"] is False
    assert manifest["gpu"]["observed_models"] == ["OtherGPU-Z"]
    # FastSurfer must not have run.
    assert not sandbox["stub_log"].exists()


def test_gpu_model_matching_is_case_and_whitespace_insensitive(tmp_path: Path):
    sandbox = _sandbox(tmp_path, gpu_models=("  synthgpu-a  ",))
    task = sandbox["dag"].by_stage(STAGE_SEG)[0]
    result = _run(sandbox, task)
    assert result.returncode == 0, result.stderr
    assert _manifest(task)["gpu"]["model_match"] is True


def test_multiple_observed_gpus_must_all_be_verified(tmp_path: Path):
    sandbox = _sandbox(tmp_path, gpu_models=("SynthGPU-A", "OtherGPU-Z"))
    task = sandbox["dag"].by_stage(STAGE_SEG)[0]
    result = _run(sandbox, task)
    assert result.returncode == 1
    manifest = _manifest(task)
    assert manifest["gpu"]["observed_models"] == ["SynthGPU-A", "OtherGPU-Z"]
    assert manifest["gpu"]["model_match"] is False


def test_an_empty_gpu_probe_fails_qc(tmp_path: Path):
    sandbox = _sandbox(tmp_path, gpu_models=("",))
    task = sandbox["dag"].by_stage(STAGE_SEG)[0]
    result = _run(sandbox, task)
    assert result.returncode == 1
    assert _manifest(task)["qc"]["status"] == "fail"


# ---------------------------------------------------------------------------
# Runtime guards
# ---------------------------------------------------------------------------


def test_absent_python3_fails_before_fastsurfer_with_the_guard_code(tmp_path: Path):
    sandbox = _sandbox(tmp_path)
    task = sandbox["dag"].by_stage(STAGE_SEG)[0]
    result = _run(sandbox, task, include_python=False)

    assert result.returncode == 91, result.stderr
    assert "python3 is unavailable" in result.stderr
    # FastSurfer was never started.
    assert not sandbox["stub_log"].exists()
    assert not Path(task.manifest_path).exists()


def test_a_manifest_write_failure_exits_92(tmp_path: Path):
    sandbox = _sandbox(tmp_path)
    task = sandbox["dag"].by_stage(STAGE_SEG)[0]

    def _block_manifest(_task):
        # A directory at the manifest path makes the writer's open() fail.
        Path(task.manifest_path).mkdir(parents=True, exist_ok=True)

    result = _run(sandbox, task, prepare=_block_manifest)
    assert result.returncode == 92, result.stderr
    assert "manifest write failed" in result.stderr


def test_a_missing_image_fails_before_fastsurfer(tmp_path: Path):
    sandbox = _sandbox(tmp_path)
    task = sandbox["dag"].by_stage(STAGE_SEG)[0]
    Path(sandbox["spec"].remote.image_path).unlink()
    result = _run(sandbox, task)
    assert result.returncode == 1
    assert "container image" in result.stderr
    assert not sandbox["stub_log"].exists()


def test_a_missing_t1_fails_before_fastsurfer(tmp_path: Path):
    sandbox = _sandbox(tmp_path)
    task = sandbox["dag"].by_stage(STAGE_SEG)[0]
    Path(task.t1_remote_path).unlink()
    result = _run(sandbox, task)
    assert result.returncode == 1
    assert "T1 input" in result.stderr
    assert not sandbox["stub_log"].exists()


def test_surf_runs_when_the_t1_input_is_absent(tmp_path: Path):
    sandbox = _sandbox(tmp_path)
    seg = sandbox["dag"].by_stage(STAGE_SEG)[0]
    surf = sandbox["dag"].by_stage(STAGE_SURF)[0]
    assert _run(sandbox, seg).returncode == 0
    Path(seg.t1_remote_path).unlink()
    result = _run(sandbox, surf)
    assert result.returncode == 0, result.stderr
    assert _manifest(surf)["stage"] == "surf"


def test_the_module_system_guard_fires_without_the_module_function(tmp_path: Path):
    sandbox = _sandbox(tmp_path)
    sandbox["init"].write_text("# no module function here\n", encoding="utf-8")
    task = sandbox["dag"].by_stage(STAGE_SEG)[0]
    result = _run(sandbox, task)
    assert result.returncode == 1
    assert "environment module system is not available" in result.stderr
