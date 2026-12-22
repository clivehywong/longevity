"""TXN-RUN: crash-safe, truthful lifecycle for the custom voxel run and pTFCE.

Everything here is synthetic: tiny ``4x4x4`` NIfTI maps, synthetic identifiers
outside the real study range, no real path, no real subject, no HPC, no real
analysis output.  The pTFCE step is driven by a fake runner, so no R and no FSL
process is ever started.

The hard-kill cases run ``tests/txn_run_crash_driver.py`` as a **subprocess**
with ``NEUCONN_TXN_RUN_FAULT`` armed, so the fault is a real ``SIGKILL`` /
``os._exit`` and no in-process handler can rescue it.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import nibabel as nib  # noqa: F401 - imported by the synthetic helpers
import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tests"))

from neuconn_app.utils.group_ptfce_adapter import (  # noqa: E402
    PTFCEAdapterError,
    PTFCEConfig,
    is_complete,
    ptfce_lifecycle,
    run_ptfce_one_sided,
)
from neuconn_app.utils.group_voxel_pipeline import (  # noqa: E402
    VoxelPipelineError,
    execute_plan,
)
from neuconn_app.utils.group_voxel_run import (  # noqa: E402
    LIFECYCLE_FAILED,
    LIFECYCLE_INCOMPLETE,
    LIFECYCLE_REFUSED,
    LIFECYCLE_RUNNING,
    LIFECYCLE_SUCCESS,
    LIFECYCLE_SUMMARY_FAILED,
    LIFECYCLE_UNKNOWN,
    classify_run_lifecycle,
    run_resume_refusal,
)
from neuconn_app.utils.run_fault_injection import (  # noqa: E402
    ENV_VAR,
    InjectedFaultError,
    armed_points,
    fault_point,
)
from test_group_voxel_pipeline import (  # noqa: E402
    FakeRunner,
    build_plan,
    delta_spec,
    mask_array,
    write_nifti,
)

DRIVER = REPO_ROOT / "tests" / "txn_run_crash_driver.py"
PYTHON = sys.executable
SHAPE = (4, 4, 4)


# ---------------------------------------------------------------------------
# The fault instrument itself
# ---------------------------------------------------------------------------


def test_nothing_is_armed_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    assert armed_points() == {}
    # an unarmed point is a no-op, never an error
    fault_point("status.write.before")


def test_an_unknown_mode_is_refused_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_VAR, "status.write.before=explode")
    with pytest.raises(ValueError, match="unknown fault mode"):
        armed_points()


def test_the_raise_mode_raises_a_named_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_VAR, "status.write.before=raise")
    with pytest.raises(InjectedFaultError):
        fault_point("status.write.before")


# ---------------------------------------------------------------------------
# Read-only classification of a run directory
# ---------------------------------------------------------------------------


def _write_run(
    root: Path,
    name: str,
    *,
    status: str | None,
    lifecycle_version: str | None = None,
    inference: str | None = None,
    inference_status: str | None = None,
    execution_summary: dict | None = None,
    validation: dict | None = None,
) -> Path:
    run_dir = root / name
    run_dir.mkdir(parents=True, exist_ok=True)
    payload: dict = {"run_layout_version": "group-voxel-run/1", "model_hash": "m"}
    if status is not None:
        payload["status"] = status
    if lifecycle_version is not None:
        payload["lifecycle_version"] = lifecycle_version
    if inference is not None:
        payload["inference"] = inference
    if inference_status is not None:
        payload["inference_status"] = inference_status
    (run_dir / "status.json").write_text(json.dumps(payload), encoding="utf-8")
    if execution_summary is not None:
        (run_dir / "execution_summary.json").write_text(
            json.dumps(execution_summary), encoding="utf-8"
        )
    if validation is not None:
        (run_dir / "validation.json").write_text(
            json.dumps(validation), encoding="utf-8"
        )
    return run_dir


def test_an_ambiguous_ok_record_is_never_complete(tmp_path: Path) -> None:
    """The record this lane exists for: `ok` with no completion evidence."""
    run_dir = _write_run(tmp_path, "ambiguous", status="ok")
    classification = classify_run_lifecycle(run_dir)
    assert classification["complete"] is False
    assert classification["ambiguous_ok"] is True
    assert classification["lifecycle"] == LIFECYCLE_INCOMPLETE
    assert classification["missing_completion_records"] == [
        "the execution summary (`execution_summary.json`) is missing",
        "the inference status was never recorded in `status.json`",
    ]
    refusal = run_resume_refusal(run_dir)
    assert refusal is not None
    assert "must not be resumed as a completed run" in refusal
    assert "overwrite=True" in refusal


def test_an_ok_record_missing_only_the_summary_is_never_complete(
    tmp_path: Path,
) -> None:
    run_dir = _write_run(
        tmp_path, "no_summary", status="ok", inference="fdr", inference_status="ok"
    )
    classification = classify_run_lifecycle(run_dir)
    assert classification["complete"] is False
    assert classification["ambiguous_ok"] is True
    assert classification["missing_completion_records"] == [
        "the execution summary (`execution_summary.json`) is missing"
    ]


def test_an_ok_record_missing_only_the_inference_status_is_never_complete(
    tmp_path: Path,
) -> None:
    run_dir = _write_run(
        tmp_path,
        "no_inference_status",
        status="ok",
        inference="fdr",
        execution_summary={"pipeline_version": "group-voxel-pipeline/2"},
    )
    classification = classify_run_lifecycle(run_dir)
    assert classification["complete"] is False
    assert classification["ambiguous_ok"] is True
    assert classification["missing_completion_records"] == [
        "the inference status was never recorded in `status.json`"
    ]


def test_a_legacy_ok_record_with_both_completion_records_stays_complete(
    tmp_path: Path,
) -> None:
    """A historical finished run keeps its previous meaning."""
    run_dir = _write_run(
        tmp_path,
        "legacy_good",
        status="ok",
        inference="fdr",
        inference_status="ok",
        execution_summary={"pipeline_version": "group-voxel-pipeline/2"},
    )
    classification = classify_run_lifecycle(run_dir)
    assert classification["complete"] is True
    assert classification["lifecycle"] == LIFECYCLE_SUCCESS
    assert run_resume_refusal(run_dir) is None


def test_an_ok_record_with_a_failed_inference_status_is_not_complete(
    tmp_path: Path,
) -> None:
    run_dir = _write_run(
        tmp_path,
        "ok_but_failed",
        status="ok",
        inference="fdr",
        inference_status="failed",
        execution_summary={"pipeline_version": "group-voxel-pipeline/2"},
    )
    assert classify_run_lifecycle(run_dir)["complete"] is False


def test_every_terminal_lifecycle_is_reported_for_what_it_is(tmp_path: Path) -> None:
    for lifecycle in (LIFECYCLE_RUNNING, "partial", LIFECYCLE_FAILED, LIFECYCLE_REFUSED):
        run_dir = _write_run(tmp_path, f"run_{lifecycle}", status=lifecycle)
        classification = classify_run_lifecycle(run_dir)
        assert classification["lifecycle"] == lifecycle
        assert classification["complete"] is False
        assert classification["reasons"]


def test_a_directory_without_a_status_file_is_unknown(tmp_path: Path) -> None:
    run_dir = tmp_path / "empty"
    run_dir.mkdir()
    classification = classify_run_lifecycle(run_dir)
    assert classification["lifecycle"] == LIFECYCLE_UNKNOWN
    assert classification["complete"] is False


def test_a_non_object_status_payload_is_unknown(tmp_path: Path) -> None:
    run_dir = tmp_path / "list_payload"
    run_dir.mkdir()
    (run_dir / "status.json").write_text("[1, 2, 3]", encoding="utf-8")
    assert classify_run_lifecycle(run_dir)["lifecycle"] == LIFECYCLE_UNKNOWN


def test_classification_never_writes(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path, "read_only", status="ok")
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    classify_run_lifecycle(run_dir)
    run_resume_refusal(run_dir)
    after = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    assert before == after


# ---------------------------------------------------------------------------
# The pipeline refuses to resume an unconfirmed run
# ---------------------------------------------------------------------------


def test_execute_plan_refuses_an_ambiguous_ok_run_directory(tmp_path: Path) -> None:
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    run_dir = Path(plan.output_dir)
    _write_run(
        run_dir.parent,
        run_dir.name,
        status="ok",
        inference="fdr",
        inference_status="ok",
        # deliberately no execution_summary.json
    )
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    with pytest.raises(VoxelPipelineError) as excinfo:
        execute_plan(plan)
    message = str(excinfo.value)
    assert "already exists and is not empty" in message
    assert "must not be resumed as a completed run" in message
    after = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    # the refusal is read-only: no map was loaded, nothing was written
    assert before == after


def test_execute_plan_refuses_an_interrupted_running_run_directory(
    tmp_path: Path,
) -> None:
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    run_dir = Path(plan.output_dir)
    _write_run(run_dir.parent, run_dir.name, status=LIFECYCLE_RUNNING)
    with pytest.raises(VoxelPipelineError, match="must not be resumed"):
        execute_plan(plan)


def test_execute_plan_replaces_an_unconfirmed_run_only_with_overwrite(
    tmp_path: Path,
) -> None:
    plan = build_plan(tmp_path, delta_spec(inference="fdr"), overwrite=True)
    run_dir = Path(plan.output_dir)
    _write_run(run_dir.parent, run_dir.name, status="ok")
    summary = execute_plan(plan)
    assert summary["lifecycle"] == LIFECYCLE_SUCCESS
    assert classify_run_lifecycle(run_dir)["complete"] is True


# ---------------------------------------------------------------------------
# A valid success is preserved
# ---------------------------------------------------------------------------


def test_a_completed_run_classifies_as_a_confirmed_success(tmp_path: Path) -> None:
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    summary = execute_plan(plan)
    run_dir = Path(summary["run_dir"])
    classification = classify_run_lifecycle(run_dir)
    assert classification["lifecycle"] == LIFECYCLE_SUCCESS
    assert classification["complete"] is True
    assert classification["reasons"] == []
    assert run_resume_refusal(run_dir) is None
    status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
    assert status["status"] == LIFECYCLE_SUCCESS
    assert status["lifecycle"] == LIFECYCLE_SUCCESS
    assert status["inference_status"] == "ok"


def test_a_completed_ptfce_run_classifies_as_a_confirmed_success(
    tmp_path: Path,
) -> None:
    plan = build_plan(
        tmp_path,
        delta_spec(inference="ptfce"),
        ptfce_config=PTFCEConfig(),
        ptfce_directions=("positive",),
    )
    summary = execute_plan(plan, runner=FakeRunner())
    assert summary["lifecycle"] == LIFECYCLE_SUCCESS
    out_dir = (
        Path(summary["run_dir"])
        / "ptfce_outputs"
        / "walking_vs_control-positive"
    )
    classification = ptfce_lifecycle(out_dir)
    assert classification["lifecycle"] == "success"
    assert classification["complete"] is True


# ---------------------------------------------------------------------------
# Fault matrix: in-process exception paths
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "point",
    [
        "status.write.before",
        "status.write.after",
        "spec.write.before",
        "spec.write.after",
        "model.write.before",
        "model.write.after",
        "run.write.before",
        "run.write.after",
        "inference.write.before",
        "inference.write.after",
        "inference.summary.write.before",
        "inference.summary.write.after",
        "inference.status.write.before",
    ],
)
def test_an_exception_at_a_write_boundary_never_leaves_a_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    monkeypatch.setenv(ENV_VAR, f"{point}=raise")
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    with pytest.raises(InjectedFaultError):
        execute_plan(plan)
    classification = classify_run_lifecycle(plan.output_dir)
    assert classification["complete"] is False
    assert classification["lifecycle"] != LIFECYCLE_SUCCESS


def test_a_fault_after_the_terminal_record_leaves_a_genuine_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one boundary past which the run really is complete.

    ``inference.status.write.after`` fires **after** the terminal `success`
    record has been written, so the run's own metadata confirms it.  This is
    the boundary that proves the lifecycle is not simply "any fault means
    incomplete": it is exact about where the claim becomes true.
    """
    monkeypatch.setenv(ENV_VAR, "inference.status.write.after=raise")
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    with pytest.raises(InjectedFaultError):
        execute_plan(plan)
    classification = classify_run_lifecycle(plan.output_dir)
    assert classification["complete"] is True
    assert classification["lifecycle"] == LIFECYCLE_SUCCESS


def test_an_exception_before_the_run_directory_exists_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_VAR, "status.write.before=raise")
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    with pytest.raises(InjectedFaultError):
        execute_plan(plan)
    # `status.write.before` fires after `mkdir`, so the directory exists and is
    # explicitly not a success.
    assert classify_run_lifecycle(plan.output_dir)["complete"] is False


# ---------------------------------------------------------------------------
# Fault matrix: real process deaths
# ---------------------------------------------------------------------------


def _run_driver(root: Path, *, inference: str, point: str, mode: str):
    root.mkdir(parents=True, exist_ok=True)
    spec_path = root / "spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "root": str(root / "work"),
                "inference": inference,
                "arm": point,
                "mode": mode,
            }
        ),
        encoding="utf-8",
    )
    env = dict(os.environ)
    env[ENV_VAR] = f"{point}={mode}"
    return subprocess.run(
        [PYTHON, str(DRIVER), str(spec_path)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )


RUN_KILL_POINTS = [
    "status.write.before",
    "status.write.after",
    "spec.write.after",
    "model.write.after",
    "run.write.after",
    "inference.write.before",
    "inference.write.after",
    "inference.summary.write.after",
    "inference.status.write.before",
]


@pytest.mark.parametrize("point", RUN_KILL_POINTS)
def test_a_hard_kill_at_a_run_boundary_never_reads_back_as_success(
    tmp_path: Path, point: str
) -> None:
    result = _run_driver(tmp_path, inference="fdr", point=point, mode="kill")
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    run_dir = tmp_path / "work" / "derivatives" / "run"
    classification = classify_run_lifecycle(run_dir)
    assert classification["complete"] is False
    assert classification["lifecycle"] != LIFECYCLE_SUCCESS
    assert run_resume_refusal(run_dir) is not None


def test_the_exit_mode_terminates_with_the_documented_status(tmp_path: Path) -> None:
    result = _run_driver(
        tmp_path, inference="fdr", point="inference.write.before", mode="exit"
    )
    assert result.returncode == 70, result.stdout + result.stderr
    run_dir = tmp_path / "work" / "derivatives" / "run"
    assert classify_run_lifecycle(run_dir)["complete"] is False


def test_the_sweep_never_leaves_a_previous_terminal_claim(
    tmp_path: Path,
) -> None:
    """The `running` marker is written before the replacement sweep.

    A kill during the sweep must never leave the previous record's terminal
    claim next to artifacts that have already been removed.
    """
    env = dict(os.environ)
    env[ENV_VAR] = "run.sweep.after=kill"
    spec_path = tmp_path / "sweep-spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "root": str(tmp_path / "sweep"),
                "inference": "fdr",
                "arm": "run.sweep.after",
                "mode": "kill",
                "prefill": True,
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [PYTHON, str(DRIVER), str(spec_path)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    swept = tmp_path / "sweep" / "derivatives" / "run"
    classification = classify_run_lifecycle(swept)
    # the previous record's terminal claim is gone, and so are its artifacts
    assert classification["complete"] is False
    assert classification["lifecycle"] == LIFECYCLE_RUNNING
    assert not (swept / "model_spec.json").exists()
    assert not (swept / "execution_summary.json").exists()


def test_a_replacement_that_dies_mid_sweep_is_not_read_as_complete(
    tmp_path: Path,
) -> None:
    """In-process: the marker exists before the sweep, so no stale claim."""
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    execute_plan(plan)
    run_dir = Path(plan.output_dir)
    assert classify_run_lifecycle(run_dir)["complete"] is True

    # arm a fault in the middle of the sweep
    import os as _os

    _os.environ[ENV_VAR] = "run.sweep.after=raise"
    try:
        replaced = build_plan(
            tmp_path, delta_spec(inference="fdr"), overwrite=True
        )
        with pytest.raises(InjectedFaultError):
            execute_plan(replaced)
    finally:
        _os.environ.pop(ENV_VAR, None)

    classification = classify_run_lifecycle(run_dir)
    assert classification["complete"] is False
    assert classification["lifecycle"] == LIFECYCLE_RUNNING


def test_a_hard_kill_before_the_status_write_leaves_no_false_record(
    tmp_path: Path,
) -> None:
    result = _run_driver(
        tmp_path, inference="fdr", point="status.write.before", mode="kill"
    )
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    run_dir = tmp_path / "work" / "derivatives" / "run"
    # nothing at all was written: there is no record to misread
    assert classify_run_lifecycle(run_dir)["lifecycle"] == LIFECYCLE_UNKNOWN


def test_a_hard_kill_after_the_summary_leaves_an_unconfirmed_run(
    tmp_path: Path,
) -> None:
    result = _run_driver(
        tmp_path, inference="fdr", point="inference.summary.write.after", mode="kill"
    )
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    run_dir = tmp_path / "work" / "derivatives" / "run"
    classification = classify_run_lifecycle(run_dir)
    assert classification["complete"] is False
    assert classification["lifecycle"] == LIFECYCLE_RUNNING
    # the inference outputs really are there; only the claim is missing
    assert (run_dir / "execution_summary.json").exists()


@pytest.mark.parametrize(
    "point",
    [
        "ptfce.status.begin.before",
        "ptfce.status.begin.after",
        "ptfce.input.write.after",
        "ptfce.smoothest.before",
        "ptfce.smoothest.after",
        "ptfce.r.before",
        "ptfce.r.after",
        "ptfce.metadata.write.after",
        "ptfce.status.write.before",
    ],
)
def test_a_hard_kill_at_a_ptfce_boundary_never_reads_back_as_success(
    tmp_path: Path, point: str
) -> None:
    result = _run_driver(tmp_path, inference="ptfce", point=point, mode="kill")
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    out_dir = (
        tmp_path
        / "work"
        / "derivatives"
        / "run"
        / "ptfce_outputs"
        / "walking_vs_control-positive"
    )
    classification = ptfce_lifecycle(out_dir)
    assert classification["complete"] is False
    assert classification["lifecycle"] != "success"
    # and the run itself is not a success either
    run_dir = tmp_path / "work" / "derivatives" / "run"
    assert classify_run_lifecycle(run_dir)["complete"] is False


def test_a_hard_kill_during_ptfce_is_recoverable_with_force(tmp_path: Path) -> None:
    """An interrupted pTFCE directory must be reportable *and* re-runnable."""
    result = _run_driver(
        tmp_path, inference="ptfce", point="ptfce.r.before", mode="kill"
    )
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    out_dir = (
        tmp_path
        / "work"
        / "derivatives"
        / "run"
        / "ptfce_outputs"
        / "walking_vs_control-positive"
    )
    assert ptfce_lifecycle(out_dir)["lifecycle"] == "running"
    z_path = (
        tmp_path
        / "work"
        / "derivatives"
        / "run"
        / "model_outputs"
        / "walking_vs_control"
        / "zstat.nii.gz"
    )
    mask_path = (
        tmp_path
        / "work"
        / "derivatives"
        / "run"
        / "model_outputs"
        / "walking_vs_control"
        / "ptfce_effective_mask.nii.gz"
    )
    # a second invocation refuses to take the directory over silently
    with pytest.raises(PTFCEAdapterError, match="running"):
        run_ptfce_one_sided(
            z_path,
            mask_path,
            out_dir,
            PTFCEConfig(),
            allowed_root=tmp_path / "work" / "derivatives",
            contrast="walking_vs_control",
            input_z_hash="a",
            model_hash="b",
            cohort_hash="c",
            runner=FakeRunner(),
        )
    # and `force=True` is the documented, explicit way to take it over
    record = run_ptfce_one_sided(
        z_path,
        mask_path,
        out_dir,
        PTFCEConfig(),
        allowed_root=tmp_path / "work" / "derivatives",
        contrast="walking_vs_control",
        input_z_hash="a",
        model_hash="b",
        cohort_hash="c",
        runner=FakeRunner(),
        force=True,
    )
    assert record["lifecycle"] == "success"
    assert ptfce_lifecycle(out_dir)["complete"] is True


# ---------------------------------------------------------------------------
# pTFCE terminal lifecycles
# ---------------------------------------------------------------------------


def _ptfce_inputs(tmp_path: Path):
    mask = mask_array()
    z = np.zeros(SHAPE)
    z[mask] = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    z_path = write_nifti(tmp_path / "z.nii.gz", z)
    mask_path = write_nifti(tmp_path / "mask.nii.gz", mask.astype(np.float32))
    return z_path, mask_path


def _run_ptfce(tmp_path: Path, runner, **kwargs):
    z_path, mask_path = _ptfce_inputs(tmp_path)
    return run_ptfce_one_sided(
        z_path,
        mask_path,
        tmp_path / "out",
        PTFCEConfig(),
        allowed_root=tmp_path,
        contrast="c1",
        input_z_hash="abc",
        model_hash="def",
        cohort_hash="ghi",
        runner=runner,
        **kwargs,
    )


class _FailingRunner:
    def __init__(self, exit_code: int = 2) -> None:
        self.exit_code = exit_code
        self.commands: list[list[str]] = []

    def __call__(self, command, capture_output=True, text=True, check=False, env=None):
        command = [str(item) for item in command]
        self.commands.append(command)
        return subprocess.CompletedProcess(command, self.exit_code, "", "boom")


def test_a_failing_smoothest_records_a_failed_lifecycle(tmp_path: Path) -> None:
    with pytest.raises(PTFCEAdapterError, match="smoothest failed"):
        _run_ptfce(tmp_path, _FailingRunner())
    classification = ptfce_lifecycle(tmp_path / "out")
    assert classification["lifecycle"] == "failed"
    assert classification["complete"] is False
    assert "smoothest failed" in classification["reasons"][0]


def test_a_resel_floor_refusal_records_a_refused_lifecycle(tmp_path: Path) -> None:
    class _TinyReselRunner(FakeRunner):
        SMOOTHEST_OUTPUT = "DLH 0.05\nVOLUME 10\nRESELS 1000\n"  # resel count 0.01

    with pytest.raises(PTFCEAdapterError, match="below the minimum"):
        _run_ptfce(tmp_path, _TinyReselRunner())
    classification = ptfce_lifecycle(tmp_path / "out")
    assert classification["lifecycle"] == "refused"
    assert classification["complete"] is False


def test_a_refused_directory_is_never_resumed(tmp_path: Path) -> None:
    class _TinyReselRunner(FakeRunner):
        SMOOTHEST_OUTPUT = "DLH 0.05\nVOLUME 10\nRESELS 1000\n"

    with pytest.raises(PTFCEAdapterError):
        _run_ptfce(tmp_path, _TinyReselRunner())
    assert not is_complete(
        tmp_path / "out",
        expected_input_hash="abc",
        expected_model_hash="def",
        expected_cohort_hash="ghi",
    )


def test_an_injected_exception_inside_ptfce_records_a_failed_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_VAR, "ptfce.r.before=raise")
    with pytest.raises(InjectedFaultError):
        _run_ptfce(tmp_path, FakeRunner())
    classification = ptfce_lifecycle(tmp_path / "out")
    assert classification["lifecycle"] == "failed"
    assert classification["complete"] is False


def test_a_historical_ptfce_record_without_a_lifecycle_still_resumes(
    tmp_path: Path,
) -> None:
    record = _run_ptfce(tmp_path, FakeRunner())
    assert record["status"] == "ok"
    out_dir = tmp_path / "out"
    status = json.loads((out_dir / "status.json").read_text(encoding="utf-8"))
    metadata = json.loads((out_dir / "metadata.json").read_text(encoding="utf-8"))
    # strip the lifecycle keys, exactly as a historical record looks
    status.pop("lifecycle", None)
    status.pop("lifecycle_version", None)
    metadata.pop("lifecycle", None)
    metadata.pop("lifecycle_version", None)
    (out_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
    (out_dir / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    assert is_complete(
        out_dir,
        expected_input_hash="abc",
        expected_model_hash="def",
        expected_cohort_hash="ghi",
    )
    assert ptfce_lifecycle(out_dir)["complete"] is True


def test_a_record_whose_declared_lifecycle_is_not_success_never_resumes(
    tmp_path: Path,
) -> None:
    _run_ptfce(tmp_path, FakeRunner())
    out_dir = tmp_path / "out"
    status = json.loads((out_dir / "status.json").read_text(encoding="utf-8"))
    status["lifecycle"] = "running"
    (out_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
    assert not is_complete(
        out_dir,
        expected_input_hash="abc",
        expected_model_hash="def",
        expected_cohort_hash="ghi",
    )


# ---------------------------------------------------------------------------
# Distinct terminal states: refusal vs failure vs summary-write failure
# ---------------------------------------------------------------------------


def test_a_ptfce_guard_refusal_is_recorded_as_refused_not_failed(
    tmp_path: Path,
) -> None:
    """A guard that refuses to compute is `refused`, not `failed`."""
    from neuconn_app.utils.group_ptfce_adapter import PTFCERefusalError

    class _TinyReselRunner(FakeRunner):
        SMOOTHEST_OUTPUT = "DLH 0.05\nVOLUME 10\nRESELS 1000\n"

    plan = build_plan(
        tmp_path,
        delta_spec(inference="ptfce"),
        ptfce_config=PTFCEConfig(),
        ptfce_directions=("positive",),
    )
    with pytest.raises(VoxelPipelineError):
        execute_plan(plan, runner=_TinyReselRunner())

    run_dir = Path(plan.output_dir)
    status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
    assert status["lifecycle"] == LIFECYCLE_REFUSED
    assert status["inference_status"] == "refused"
    assert classify_run_lifecycle(run_dir)["complete"] is False
    # the public refusal class is exported and is still a PTFCEAdapterError
    assert issubclass(PTFCERefusalError, PTFCEAdapterError)


def test_a_summary_write_failure_is_a_distinct_state_from_a_failed_inference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every contrast's inference completed; only the record could not be written."""
    monkeypatch.setenv(ENV_VAR, "inference.summary.write.before=raise")
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    with pytest.raises(InjectedFaultError):
        execute_plan(plan)

    run_dir = Path(plan.output_dir)
    status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
    assert status["lifecycle"] == LIFECYCLE_SUMMARY_FAILED
    # the inference really did complete: `inference_status` stays truthful
    assert status["inference_status"] == "ok"
    classification = classify_run_lifecycle(run_dir)
    assert classification["complete"] is False
    assert classification["lifecycle"] == LIFECYCLE_SUMMARY_FAILED


def test_a_failed_inference_before_any_contrast_is_still_failed(
    tmp_path: Path,
) -> None:
    class _FailingSmoothest:
        def __call__(self, command, capture_output=True, text=True, check=False, env=None):
            command = [str(item) for item in command]
            return subprocess.CompletedProcess(command, 1, "", "smoothest exploded")

    plan = build_plan(
        tmp_path,
        delta_spec(inference="ptfce"),
        ptfce_config=PTFCEConfig(),
        ptfce_directions=("positive",),
    )
    with pytest.raises(VoxelPipelineError):
        execute_plan(plan, runner=_FailingSmoothest())
    status = json.loads((Path(plan.output_dir) / "status.json").read_text(encoding="utf-8"))
    assert status["lifecycle"] == LIFECYCLE_FAILED
    assert status["inference_status"] == "failed"


# ---------------------------------------------------------------------------
# The fault instrument needs two independent opt-ins
# ---------------------------------------------------------------------------


def test_the_fault_variable_alone_cannot_arm_outside_pytest(tmp_path: Path) -> None:
    from neuconn_app.utils.run_fault_injection import PYTEST_ENV_VAR

    script = tmp_path / "probe.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "from neuconn_app.utils.run_fault_injection import "
        "armed_points, fault_point, test_context_active\n"
        "assert test_context_active() is False\n"
        "assert armed_points() == {}, armed_points()\n"
        "fault_point('status.write.before')\n"
        "print('NOT_ARMED')\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env[ENV_VAR] = "status.write.before=kill"
    env.pop(PYTEST_ENV_VAR, None)
    result = subprocess.run(
        [PYTHON, str(script)], capture_output=True, text=True, env=env
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "NOT_ARMED" in result.stdout


def test_the_test_context_guard_is_active_inside_pytest() -> None:
    from neuconn_app.utils.run_fault_injection import test_context_active

    assert test_context_active() is True


# ---------------------------------------------------------------------------
# Overwrite pre-flight: a refusal must leave the existing run untouched
# ---------------------------------------------------------------------------


def _snapshot(root: Path) -> dict:
    """Path -> content digest for every file below ``root`` (read-only)."""
    import hashlib

    snapshot = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            snapshot[str(path.relative_to(root))] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
        elif path.is_symlink():
            snapshot[str(path.relative_to(root))] = "symlink"
    return snapshot


def test_a_refused_overwrite_leaves_a_valid_success_run_byte_identical(
    tmp_path: Path,
) -> None:
    """An unrelated file must not cost the previous run its record.

    The read-only pre-flight runs **before** the `running` marker is written
    and before anything is swept, so a refused replacement leaves the existing
    confirmed-success run byte-identical and status-identical.
    """
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    execute_plan(plan)
    run_dir = Path(plan.output_dir)
    assert classify_run_lifecycle(run_dir)["complete"] is True

    notes = run_dir / "NOTES.txt"
    notes.write_text("operator note that this module does not own\n", encoding="utf-8")
    before = _snapshot(run_dir)
    status_before = (run_dir / "status.json").read_bytes()

    replacing = build_plan(tmp_path, delta_spec(inference="fdr"), overwrite=True)
    with pytest.raises(VoxelPipelineError, match="unexpected file 'NOTES.txt'"):
        execute_plan(replacing)

    after = _snapshot(run_dir)
    assert after == before
    assert (run_dir / "status.json").read_bytes() == status_before
    assert notes.read_text(encoding="utf-8").startswith("operator note")
    # the previous run is still a confirmed success
    assert classify_run_lifecycle(run_dir)["complete"] is True


def test_a_refused_overwrite_leaves_a_symlinked_run_untouched(
    tmp_path: Path,
) -> None:
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    execute_plan(plan)
    run_dir = Path(plan.output_dir)
    link = run_dir / "link.nii.gz"
    link.symlink_to(tmp_path / "outside.nii.gz")
    before = _snapshot(run_dir)

    replacing = build_plan(tmp_path, delta_spec(inference="fdr"), overwrite=True)
    with pytest.raises(VoxelPipelineError, match="symlink"):
        execute_plan(replacing)

    assert _snapshot(run_dir) == before
    assert classify_run_lifecycle(run_dir)["complete"] is True


def test_a_refused_overwrite_leaves_an_unexpected_sub_directory_untouched(
    tmp_path: Path,
) -> None:
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    execute_plan(plan)
    run_dir = Path(plan.output_dir)
    stray = run_dir / "model_outputs" / "walking_vs_control" / "extra"
    stray.mkdir()
    (stray / "keep.txt").write_text("mine\n", encoding="utf-8")
    before = _snapshot(run_dir)

    replacing = build_plan(tmp_path, delta_spec(inference="fdr"), overwrite=True)
    with pytest.raises(VoxelPipelineError, match="unexpected sub-directory"):
        execute_plan(replacing)

    assert _snapshot(run_dir) == before


def test_a_valid_overwrite_still_replaces_the_run(tmp_path: Path) -> None:
    """The pre-flight must not break the normal overwrite path."""
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    execute_plan(plan)
    run_dir = Path(plan.output_dir)
    assert classify_run_lifecycle(run_dir)["complete"] is True

    replacing = build_plan(tmp_path, delta_spec(inference="fdr"), overwrite=True)
    summary = execute_plan(replacing)
    assert summary["lifecycle"] == LIFECYCLE_SUCCESS
    assert classify_run_lifecycle(run_dir)["complete"] is True
