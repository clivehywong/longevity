"""Cross-module integration tests for the FastSurfer stage-2a chain.

Every test here chains the **real** functions end to end --
:func:`utils.fastsurfer_hpc_adapter.submit_action` ->
:func:`utils.fastsurfer_transfer.download_and_verify` ->
:func:`utils.fastsurfer_transfer.cleanup_staging` -- over a
:class:`tests.fastsurfer_adapter_fixtures.FakeConnection` and temporary
directories.  Nothing is mocked out: no real cluster, no real transport, no real
data, no real path.  Every refusal is asserted to leave **zero** ``rm`` behind.
"""

from __future__ import annotations

import json
import posixpath
import shlex
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import fastsurfer_hpc_adapter as ad  # noqa: E402
from neuconn_app.utils import fastsurfer_qc as qc  # noqa: E402
from neuconn_app.utils import fastsurfer_transfer as tr  # noqa: E402
from neuconn_app.utils.fastsurfer_scheduler import (  # noqa: E402
    ObservedTask,
    plan_submissions,
)
from neuconn_app.utils.fastsurfer_slurm import (  # noqa: E402
    AttemptRecord,
    build_stage_manifest,
    manifest_expected_fields,
)
from neuconn_app.utils.fastsurfer_spec import hash_payload  # noqa: E402
from neuconn_app.utils.fastsurfer_state import (  # noqa: E402
    ReconcileEvidence,
    SchedulerState,
    SubmissionRecord,
    TaskRecord,
    apply_decision,
    load_state,
    new_state,
    reconcile_unconfirmed,
    save_state,
)
from neuconn_app.utils.fastsurfer_t1 import PREP_DIR_NAME, prep_work_dir  # noqa: E402
from tests.fastsurfer_adapter_fixtures import (  # noqa: E402
    SYNTH_ATTEMPT_ID,
    SYNTH_HOSTNAME,
    SYNTH_WORK_ROOT,
    FakeConnection,
    adaptive_dag,
    adaptive_sessions,
    adaptive_snapshot,
    adaptive_spec,
    first_action,
)

SESSION_ONE = "sub-001/ses-01"
SESSION_TWO = "sub-002/ses-01"


def _codes(exc) -> set:
    return set(exc.codes)


def _atomic_command(target: str, sentinel: str) -> str:
    """The exact atomic command the execute path must run."""

    return f"test ! -e {shlex.quote(sentinel)} && rm -rf -- {shlex.quote(target)}"


def _rm_calls(conn) -> list:
    """Every executed command that could remove a whole directory tree.

    The atomic cleanup command carries ``rm -rf --`` in its **second** half, so
    a substring match is required: a prefix match would silently accept a
    compound command that was really executed.
    """

    return [command for command in conn.calls if "rm -rf" in command]


def _staging_dir(spec) -> str:
    return f"{SYNTH_WORK_ROOT}/fastsurfer/staging/{spec.spec_hash}"


def _t1prep_dir(spec, session_id: str) -> str:
    subject, session = session_id.split("/")
    return prep_work_dir(
        prep_bids_root=spec.remote.bids_root, subject=subject, session=session
    )


def _copy_runner(connection):
    """A local download runner that copies the FakeConnection's remote files."""

    calls: list = []

    def runner(local_dest, remote_root, relative_names):
        calls.append((local_dest, remote_root, list(relative_names)))
        for name in relative_names:
            source = f"{posixpath.normpath(remote_root)}/{name}"
            content = connection.remote_files.get(source)
            if content is None:
                raise AssertionError(f"the remote file {source} does not exist")
            path = Path(local_dest) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        return ("", "", 0)

    runner.calls = calls  # type: ignore[attr-defined]
    return runner


def _submit(spec, dag, tmp_path, *, action=None, job_id="4242", sequence=1):
    """Run the real ``submit_action`` and return ``(outcome, connection, state)``."""

    conn = FakeConnection(responses=[(f"Submitted batch job {job_id}\n", "", 0)])
    outcome = ad.submit_action(
        conn,
        state_path=tmp_path / "state.json",
        action=action if action is not None else first_action(spec, dag),
        spec=spec,
        dag=dag,
        sequence=sequence,
        work_root=SYNTH_WORK_ROOT,
        approval_id="appr-1",
        hostname=SYNTH_HOSTNAME,
        now="2026-12-23T23:59:00",
    )
    return outcome, conn, load_state(tmp_path / "state.json")


def _download(spec, task, *, connection, local_root, attempt_id,
              session_input=None, log_names=("manifest.json", "slurm-1.out")):
    """Build a real download request, fetch and verify it."""

    document = build_stage_manifest(
        spec=spec, task=task, partition="synth_pool_gpu_a",
        pool="synth_pool_gpu_a", gres="gpu:1",
        t1=session_input,
    )
    connection.remote_files[task.manifest_path] = json.dumps(document)
    for name in log_names:
        connection.remote_files.setdefault(
            f"{task.log_dir}/{name}", f"log-of-{name}"
        )
    required = (
        qc.HSVS_FINAL_FILES if task.stage in ("surf", "final")
        else qc.SEG_INTERMEDIATE_FILES
    )
    for name in required:
        connection.remote_files.setdefault(
            f"{task.subject_dir}/{name}", f"content-of-{name}"
        )
    report = qc.evaluate_fastsurfer_qc(
        stage=task.stage, present_files=list(required), surf_complete=True
    )
    session = session_input if session_input is not None else spec.session_for(
        task.subject, task.session
    )
    request = tr.build_download_request(
        spec=spec,
        task=task,
        session_input=session,
        local_root=local_root,
        qc_report=report,
        attempt_id=attempt_id,
        now="2026-12-23T00:00:00Z",
    )
    result = tr.download_and_verify(connection, request, _copy_runner(connection))
    return result, request, document


def _idle_state(spec) -> SchedulerState:
    """A state in which every session of the spec has only terminal records."""

    tasks = tuple(
        TaskRecord(
            task_key=f"{session.session_id}/seg",
            attempt_id=SYNTH_ATTEMPT_ID,
            stage="seg",
            status="completed",
        )
        for session in spec.sessions
    )
    return SchedulerState(
        schema_version=2,
        spec_hash=spec.spec_hash,
        config_hash=spec.config_hash,
        last_sequence=1,
        last_snapshot_hash="",
        submissions=(),
        tasks=tasks,
    )


def _state_with_active(spec, session_id: str) -> SchedulerState:
    return SchedulerState(
        schema_version=2,
        spec_hash=spec.spec_hash,
        config_hash=spec.config_hash,
        last_sequence=1,
        last_snapshot_hash="",
        submissions=(
            SubmissionRecord(
                submission_key=f"{session_id}/seg|{SYNTH_ATTEMPT_ID}",
                task_key=f"{session_id}/seg",
                attempt_id=SYNTH_ATTEMPT_ID,
                stage="seg",
                pool="synth_pool_gpu_a",
                partition="synth_pool_gpu_a",
                action_key="a",
                sequence=1,
                phase="submitted",
                job_id="4242",
            ),
        ),
    )


def _cleanup_request(spec, *, target, session_id, verified_path, marker_path,
                     state, attempt_id=SYNTH_ATTEMPT_ID, cleanup_id="run-01",
                     dry_run=False):
    return tr.CleanupRequest(
        spec=spec,
        work_root=SYNTH_WORK_ROOT,
        target=target,
        cleanup_id=cleanup_id,
        attempt_id=attempt_id,
        session_id=session_id,
        download_verified_path=verified_path,
        local_marker_path=marker_path,
        token=f"CLEANUP {cleanup_id}",
        approval_id="cleanup-1",
        state=state,
        now="2026-12-23T01:00:00Z",
        dry_run=dry_run,
    )


# ---------------------------------------------------------------------------
# (a) submit -> download -> cleanup on the shared per-spec staging directory
# ---------------------------------------------------------------------------


def test_staged_script_directory_is_the_removable_cleanup_target(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    outcome, conn, _state = _submit(spec, dag, tmp_path)

    # The real submit wrote the script inside the cleanup-allowed prefix.
    assert outcome.script_path == f"{_staging_dir(spec)}/{outcome.action_key}.sh"
    assert outcome.script_path in conn.files
    assert _staging_dir(spec).startswith(f"{SYNTH_WORK_ROOT}/fastsurfer/staging/")
    assert _rm_calls(conn) == []

    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec, task, connection=conn, local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )

    dry = tr.cleanup_staging(
        FakeConnection(),
        _cleanup_request(
            spec,
            target=_staging_dir(spec),
            session_id=SESSION_ONE,
            verified_path=result.verified_path,
            marker_path=tmp_path / "CLEANED.json",
            state=_idle_state(spec),
            dry_run=True,
        ),
    )
    assert dry.dry_run is True
    assert dry.command == _atomic_command(
        _staging_dir(spec), f"{_staging_dir(spec)}/lock"
    )

    execute_conn = FakeConnection()
    done = tr.cleanup_staging(
        execute_conn,
        _cleanup_request(
            spec,
            target=_staging_dir(spec),
            session_id=SESSION_ONE,
            verified_path=result.verified_path,
            marker_path=tmp_path / "CLEANED.json",
            state=_idle_state(spec),
        ),
    )
    assert done.marker_status == "CLEANED"
    assert execute_conn.removed == [_staging_dir(spec)]
    assert json.loads((tmp_path / "CLEANED.json").read_text(encoding="utf-8"))[
        "status"
    ] == "CLEANED"


def test_staging_cleanup_refuses_when_the_staging_lock_is_present(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    _outcome, conn, _state = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec, task, connection=conn, local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )
    cleanup_conn = FakeConnection()
    cleanup_conn.dirs.append(f"{_staging_dir(spec)}/lock")
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=_idle_state(spec),
            ),
        )
    assert "adapter_cleanup_lock_present" in _codes(excinfo.value)
    assert cleanup_conn.removed == []
    assert _rm_calls(cleanup_conn) == []
    assert not (tmp_path / "CLEANED.json").exists()


def test_cleanup_is_refused_while_another_session_of_the_spec_is_active(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    outcome, conn, _state = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec, task, connection=conn, local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )

    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=_state_with_active(spec, SESSION_TWO),
            ),
        )
    assert "adapter_cleanup_session_active" in _codes(excinfo.value)
    assert cleanup_conn.removed == []
    assert _rm_calls(cleanup_conn) == []
    assert not (tmp_path / "CLEANED.json").exists()


def test_cleanup_is_refused_while_the_persisted_submit_state_is_active(tmp_path):
    """The state the real submit persisted still holds a submitted record."""

    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    _outcome, conn, persisted = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec, task, connection=conn, local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )

    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=persisted,
            ),
        )
    assert "adapter_cleanup_session_active" in _codes(excinfo.value)
    assert cleanup_conn.removed == []


def test_cleanup_refuses_a_staging_directory_of_another_spec(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    _outcome, conn, _state = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec, task, connection=conn, local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )
    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=f"{SYNTH_WORK_ROOT}/fastsurfer/staging/{'0' * 64}",
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=_idle_state(spec),
            ),
        )
    assert "adapter_cleanup_target_refused" in _codes(excinfo.value)
    assert cleanup_conn.removed == []


# ---------------------------------------------------------------------------
# (b) session gate and marker binding
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("session_id", ["", "ses-01", "034", "sub-999/ses-01"])
def test_cleanup_refuses_a_non_canonical_session_id_with_active_jobs(
    tmp_path, session_id
):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    _outcome, conn, _state = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec, task, connection=conn, local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )
    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=session_id,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                # real sessions really do have active jobs
                state=_state_with_active(spec, SESSION_ONE),
            ),
        )
    assert "adapter_cleanup_session_invalid" in _codes(excinfo.value)
    assert cleanup_conn.removed == []
    assert _rm_calls(cleanup_conn) == []


def test_cleanup_refuses_a_mismatched_state_spec_hash(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    _outcome, conn, _state = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec, task, connection=conn, local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )
    foreign = new_state(spec_hash="0" * 64, config_hash=spec.config_hash)
    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=foreign,
            ),
        )
    assert "adapter_state_spec_mismatch" in _codes(excinfo.value)
    assert cleanup_conn.removed == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("attempt_id", "attempt-99"),
        ("session_hash", "0" * 64),
        ("task_key", "sub-002/ses-01/seg"),
    ],
)
def test_cleanup_refuses_a_tampered_marker_field(tmp_path, field, value):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    _outcome, conn, _state = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec, task, connection=conn, local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )
    marker_path = Path(result.verified_path)
    document = json.loads(marker_path.read_text(encoding="utf-8"))
    document[field] = value
    document["verification_hash"] = hash_payload(
        {k: v for k, v in document.items() if k != "verification_hash"}
    )
    marker_path.write_text(json.dumps(document), encoding="utf-8")

    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=_idle_state(spec),
            ),
        )
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert cleanup_conn.removed == []


def test_cleanup_refuses_a_tampered_verification_hash(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    _outcome, conn, _state = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec, task, connection=conn, local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )
    marker_path = Path(result.verified_path)
    document = json.loads(marker_path.read_text(encoding="utf-8"))
    document["verification_hash"] = "0" * 64
    marker_path.write_text(json.dumps(document), encoding="utf-8")

    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=_idle_state(spec),
            ),
        )
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert cleanup_conn.removed == []


def test_cleanup_refuses_a_marker_whose_task_key_belongs_to_another_session(tmp_path):
    """A marker for sub-002 may never authorise cleaning sub-001's staging."""

    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    _outcome, conn, _state = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-002/ses-01/seg", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec, task, connection=conn, local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )
    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=_idle_state(spec),
            ),
        )
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert cleanup_conn.removed == []


# ---------------------------------------------------------------------------
# (c) T1 preparation cleanup shapes
# ---------------------------------------------------------------------------


def _t1prep_setup(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    _outcome, conn, _state = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec, task, connection=conn, local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )
    return spec, result


def test_t1prep_cleanup_accepts_the_exact_per_session_prep_directory(tmp_path):
    spec, result = _t1prep_setup(tmp_path)
    target = _t1prep_dir(spec, SESSION_ONE)
    assert target.endswith(f"/anat/{PREP_DIR_NAME}")
    cleanup_conn = FakeConnection()
    done = tr.cleanup_staging(
        cleanup_conn,
        _cleanup_request(
            spec,
            target=target,
            session_id=SESSION_ONE,
            verified_path=result.verified_path,
            marker_path=tmp_path / "CLEANED.json",
            state=_idle_state(spec),
        ),
    )
    assert done.marker_status == "CLEANED"
    assert cleanup_conn.removed == [target]


def test_t1prep_cleanup_refuses_while_the_prep_lock_is_present(tmp_path):
    spec, result = _t1prep_setup(tmp_path)
    target = _t1prep_dir(spec, SESSION_ONE)
    cleanup_conn = FakeConnection()
    cleanup_conn.dirs.append(f"{target}/.prep.lock")
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=target,
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=_idle_state(spec),
            ),
        )
    assert "adapter_cleanup_lock_present" in _codes(excinfo.value)
    assert cleanup_conn.removed == []
    assert _rm_calls(cleanup_conn) == []
    assert not (tmp_path / "CLEANED.json").exists()


@pytest.mark.parametrize("shape", ["inventory", "bids", "subject", "other_session"])
def test_t1prep_cleanup_refuses_a_shared_or_foreign_target(tmp_path, shape):
    spec, result = _t1prep_setup(tmp_path)
    bids = posixpath.dirname(spec.remote.bids_root)
    digest = posixpath.basename(bids)
    root = f"{SYNTH_WORK_ROOT}/fastsurfer/t1prep"
    targets = {
        "inventory": f"{root}/{digest}",
        "bids": f"{root}/{digest}/bids",
        "subject": f"{root}/{digest}/bids/sub-001",
        "other_session": _t1prep_dir(spec, SESSION_TWO),
    }
    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=targets[shape],
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=_idle_state(spec),
            ),
        )
    assert "adapter_cleanup_target_refused" in _codes(excinfo.value)
    assert cleanup_conn.removed == []


def test_t1prep_cleanup_is_refused_while_that_session_is_active(tmp_path):
    spec, result = _t1prep_setup(tmp_path)
    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_t1prep_dir(spec, SESSION_ONE),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=_state_with_active(spec, SESSION_ONE),
            ),
        )
    assert "adapter_cleanup_session_active" in _codes(excinfo.value)
    assert cleanup_conn.removed == []


# ---------------------------------------------------------------------------
# (d) build_download_request roots and the end-to-end verified download
# ---------------------------------------------------------------------------


def test_build_download_request_uses_the_subject_dir_for_a_seg_task(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    session = spec.session_for(task.subject, task.session)
    document = build_stage_manifest(
        spec=spec, task=task, partition="", pool="", gres="", t1=session
    )
    request = tr.build_download_request(
        spec=spec,
        task=task,
        session_input=session,
        local_root=tmp_path / "download",
        qc_report=qc.evaluate_fastsurfer_qc(
            stage=task.stage,
            present_files=list(qc.SEG_INTERMEDIATE_FILES),
            surf_complete=True,
        ),
    )
    assert request.remote_root == posixpath.normpath(task.subject_dir)
    assert request.remote_root != posixpath.normpath(task.output_root)
    assert request.remote_root != posixpath.normpath(task.stage_dir)
    assert request.remote_root.startswith(
        posixpath.normpath(task.subjects_root) + "/"
    )
    assert request.remote_root.startswith(
        posixpath.normpath(spec.remote.output_root) + "/"
    )
    assert request.manifest_path == task.manifest_path
    assert request.manifest_expected == manifest_expected_fields(document)
    assert not any(
        key in request.manifest_expected for key in ("partition", "pool", "gres")
    )
    assert set(request.declared_files) == set(qc.SEG_INTERMEDIATE_FILES)
    assert request.attempt_id == SYNTH_ATTEMPT_ID


def test_build_download_request_uses_the_upstream_subject_dir_for_a_retried_seg(
    tmp_path,
):
    """seg runs under attempt-02 while surf runs under attempt-01."""

    spec = adaptive_spec()
    dag = adaptive_dag(
        spec,
        attempts={
            "sub-001/ses-01/seg": AttemptRecord(
                attempt_id="attempt-02", reason="retry", approval_id="retry-1"
            )
        },
    )
    seg = tr.find_dag_task(dag, "sub-001/ses-01/seg", "attempt-02")
    surf = tr.find_dag_task(dag, "sub-001/ses-01/surf", "attempt-01")
    assert seg.attempt.attempt_id == "attempt-02"
    assert surf.attempt.attempt_id == "attempt-01"
    # The surface stage reads the *upstream* segmentation subject directory.
    assert surf.subjects_root == seg.subjects_root
    assert surf.subject_dir == seg.subject_dir
    assert not surf.subject_dir.startswith(posixpath.normpath(surf.output_root) + "/")

    session = spec.session_for(surf.subject, surf.session)
    request = tr.build_download_request(
        spec=spec,
        task=surf,
        session_input=session,
        local_root=tmp_path / "download",
        qc_report=qc.evaluate_fastsurfer_qc(
            stage=surf.stage, present_files=list(qc.HSVS_FINAL_FILES),
            surf_complete=True,
        ),
    )
    assert request.remote_root == posixpath.normpath(surf.subject_dir)
    assert request.remote_root.startswith(
        posixpath.normpath(seg.subjects_root) + "/"
    )
    assert request.manifest_path == surf.manifest_path
    assert request.attempt_id == "attempt-01"


def test_find_dag_task_refuses_a_missing_or_wrong_attempt():
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.find_dag_task(dag, "sub-001/ses-01/seg", "attempt-99")
    assert "adapter_dag_task_missing" in _codes(excinfo.value)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.find_dag_task(dag, "sub-001/ses-01/nope", SYNTH_ATTEMPT_ID)
    assert "adapter_dag_task_missing" in _codes(excinfo.value)


def test_end_to_end_download_marker_is_accepted_by_cleanup(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    _outcome, conn, _state = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    local = tmp_path / "download"
    result, request, document = _download(
        spec, task, connection=conn, local_root=local,
        attempt_id=SYNTH_ATTEMPT_ID,
    )

    # the files really are where the subject directory says they are
    assert request.remote_root == posixpath.normpath(task.subject_dir)
    for name in qc.SEG_INTERMEDIATE_FILES:
        assert (local / name).is_file()
    for name in ("manifest.json", "slurm-1.out"):
        assert (local / tr.STAGE_LOGS_DIRNAME / name).is_file()

    marker = json.loads(Path(result.verified_path).read_text(encoding="utf-8"))
    assert marker["local"] and marker["remote"]
    assert set(marker["stage_logs"]) == {"manifest.json", "slurm-1.out"}
    assert not any(name.startswith("stage_logs/") for name in marker["local"])
    # the expected manifest really is the rendered manifest
    assert request.manifest_expected == manifest_expected_fields(document)

    cleanup_conn = FakeConnection()
    done = tr.cleanup_staging(
        cleanup_conn,
        _cleanup_request(
            spec,
            target=_staging_dir(spec),
            session_id=SESSION_ONE,
            verified_path=result.verified_path,
            marker_path=tmp_path / "CLEANED.json",
            state=_idle_state(spec),
        ),
    )
    assert done.marker_status == "CLEANED"
    assert cleanup_conn.removed == [_staging_dir(spec)]


def test_end_to_end_download_detects_a_tampered_stage_log(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    _outcome, conn, _state = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    local = tmp_path / "download"
    result, _request, _document = _download(
        spec, task, connection=conn, local_root=local,
        attempt_id=SYNTH_ATTEMPT_ID,
    )
    (local / tr.STAGE_LOGS_DIRNAME / "slurm-1.out").write_text(
        "tampered", encoding="utf-8"
    )
    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=_idle_state(spec),
            ),
        )
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert cleanup_conn.removed == []


def test_end_to_end_download_refuses_a_tampered_stage_log_before_the_marker(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    _outcome, conn, _state = _submit(spec, dag, tmp_path)
    task = tr.find_dag_task(dag, "sub-001/ses-01/seg", SYNTH_ATTEMPT_ID)
    local = tmp_path / "download"

    document = build_stage_manifest(
        spec=spec, task=task, partition="synth_pool_gpu_a",
        pool="synth_pool_gpu_a", gres="gpu:1",
    )
    conn.remote_files[task.manifest_path] = json.dumps(document)
    conn.remote_files[f"{task.log_dir}/slurm-1.out"] = "log"
    for name in qc.SEG_INTERMEDIATE_FILES:
        conn.remote_files[f"{task.subject_dir}/{name}"] = f"content-of-{name}"

    def corrupting_runner(local_dest, remote_root, relative_names):
        for name in relative_names:
            path = Path(local_dest) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("tampered", encoding="utf-8")
        return ("", "", 0)

    request = tr.build_download_request(
        spec=spec,
        task=task,
        session_input=spec.session_for(task.subject, task.session),
        local_root=local,
        qc_report=qc.evaluate_fastsurfer_qc(
            stage=task.stage, present_files=list(qc.SEG_INTERMEDIATE_FILES),
            surf_complete=True,
        ),
        attempt_id=SYNTH_ATTEMPT_ID,
    )
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(conn, request, corrupting_runner)
    assert "adapter_download_hash_mismatch" in _codes(excinfo.value)
    assert not (local / tr.DOWNLOAD_VERIFIED_FILENAME).exists()


# ---------------------------------------------------------------------------
# (e) the REAL persisted-state chain: submit -> observe -> download -> cleanup
# ---------------------------------------------------------------------------


def _observe_and_persist(spec, dag, state_path, *, observations, sequence):
    """Merge scheduler observations into the persisted state with the real CAS."""

    state = load_state(state_path)
    snapshot = adaptive_snapshot(spec, sequence=sequence, tasks=tuple(observations))
    decision = plan_submissions(snapshot=snapshot, dag=dag, state=state)
    result = apply_decision(
        state=state,
        decision=decision,
        snapshot=snapshot,
        expected_state_hash=state.state_hash,
    )
    save_state(
        path=state_path, state=result.state, expected_state_hash=state.state_hash
    )
    return load_state(state_path)


def _observed(task_key, status, *, job_id, manifest_verified=True):
    return ObservedTask(
        task_key=task_key,
        attempt_id=SYNTH_ATTEMPT_ID,
        stage=task_key.rsplit("/", 1)[-1],
        status=status,
        pool="synth_pool_gpu_a",
        manifest_verified=manifest_verified,
        job_id=job_id,
    )


def _real_chain(
    tmp_path, *, subjects=("sub-001",), surf_status="completed", observe_surf=True
):
    """Submit seg and surf for real, then observe completion through stage 1.

    Returns ``(spec, dag, loaded_state, download_result)``.  Every step uses the
    real stage-1 / stage-2a functions and the real on-disk state file; the state
    handed to cleanup is the one :func:`load_state` reads back from disk, never a
    substituted idle state.
    """

    spec = adaptive_spec(sessions=adaptive_sessions(subjects=subjects))
    dag = adaptive_dag(spec)
    state_path = tmp_path / "state.json"

    # 1. real submit of the segmentation action
    ad.submit_action(
        FakeConnection(responses=[("Submitted batch job 4242\n", "", 0)]),
        state_path=state_path,
        action=first_action(spec, dag),
        spec=spec,
        dag=dag,
        sequence=1,
        work_root=SYNTH_WORK_ROOT,
        approval_id="appr-1",
        hostname=SYNTH_HOSTNAME,
        now="2026-12-23T23:59:00",
    )
    after_seg = load_state(state_path)
    assert [record.phase for record in after_seg.submissions] == ["submitted"]
    assert after_seg.tasks == ()

    # 2. observe the segmentation completed and plan the surface stage for real
    seg_done = _observed(f"{SESSION_ONE}/seg", "completed", job_id="4242")
    plan = plan_submissions(
        snapshot=adaptive_snapshot(spec, sequence=2, tasks=(seg_done,)),
        dag=dag,
        state=after_seg,
    )
    surf_actions = [
        action for action in plan.actions if action.task_key == f"{SESSION_ONE}/surf"
    ]
    assert len(surf_actions) == 1, plan.blocked
    ad.submit_action(
        FakeConnection(responses=[("Submitted batch job 5353\n", "", 0)]),
        state_path=state_path,
        action=surf_actions[0],
        spec=spec,
        dag=dag,
        sequence=2,
        work_root=SYNTH_WORK_ROOT,
        approval_id="appr-2",
        hostname=SYNTH_HOSTNAME,
        now="2026-12-23T23:59:30",
    )
    after_surf = load_state(state_path)
    assert [record.phase for record in after_surf.submissions] == [
        "submitted",
        "submitted",
    ]
    assert after_surf.tasks == ()

    # 3. merge the completion observations through the real apply_decision + CAS
    observations = [seg_done]
    if observe_surf:
        observations.append(_observed(f"{SESSION_ONE}/surf", surf_status, job_id="5353"))
    loaded = _observe_and_persist(
        spec, dag, state_path, observations=observations, sequence=3
    )

    # 4. the real verified download of the surface stage
    task = tr.find_dag_task(dag, f"{SESSION_ONE}/surf", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec,
        task,
        connection=FakeConnection(),
        local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )
    return spec, dag, loaded, result


def test_real_persisted_state_allows_cleanup_once_every_task_is_completed(tmp_path):
    """The regression: a real ``submitted`` record must not block cleanup forever."""

    spec, _dag, loaded, result = _real_chain(tmp_path)

    # the state really is the one the real submits and the real observation wrote
    assert sorted(record.phase for record in loaded.submissions) == [
        "submitted",
        "submitted",
    ]
    assert sorted((record.task_key, record.status) for record in loaded.tasks) == [
        (f"{SESSION_ONE}/seg", "completed"),
        (f"{SESSION_ONE}/surf", "completed"),
    ]

    staging_conn = FakeConnection()
    done = tr.cleanup_staging(
        staging_conn,
        _cleanup_request(
            spec,
            target=_staging_dir(spec),
            session_id=SESSION_ONE,
            verified_path=result.verified_path,
            marker_path=tmp_path / "CLEANED-staging.json",
            state=loaded,
        ),
    )
    assert done.marker_status == "CLEANED"
    assert staging_conn.removed == [_staging_dir(spec)]
    assert done.command == _atomic_command(
        _staging_dir(spec), f"{_staging_dir(spec)}/lock"
    )

    prep_target = _t1prep_dir(spec, SESSION_ONE)
    prep_conn = FakeConnection()
    prep_done = tr.cleanup_staging(
        prep_conn,
        _cleanup_request(
            spec,
            target=prep_target,
            session_id=SESSION_ONE,
            verified_path=result.verified_path,
            marker_path=tmp_path / "CLEANED-prep.json",
            state=loaded,
            cleanup_id="run-02",
        ),
    )
    assert prep_done.marker_status == "CLEANED"
    assert prep_conn.removed == [prep_target]


def test_real_persisted_state_refuses_before_the_completion_observation(tmp_path):
    """A ``submitted`` record with no task observation is never idle."""

    spec = adaptive_spec(sessions=adaptive_sessions(subjects=("sub-001",)))
    dag = adaptive_dag(spec)
    state_path = tmp_path / "state.json"
    ad.submit_action(
        FakeConnection(responses=[("Submitted batch job 4242\n", "", 0)]),
        state_path=state_path,
        action=first_action(spec, dag),
        spec=spec,
        dag=dag,
        sequence=1,
        work_root=SYNTH_WORK_ROOT,
        approval_id="appr-1",
        hostname=SYNTH_HOSTNAME,
        now="2026-12-23T23:59:00",
    )
    persisted = load_state(state_path)
    assert persisted.tasks == ()
    assert [record.phase for record in persisted.submissions] == ["submitted"]

    task = tr.find_dag_task(dag, f"{SESSION_ONE}/seg", SYNTH_ATTEMPT_ID)
    result, _request, _document = _download(
        spec,
        task,
        connection=FakeConnection(),
        local_root=tmp_path / "download",
        attempt_id=SYNTH_ATTEMPT_ID,
    )

    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=persisted,
            ),
        )
    assert "adapter_cleanup_session_active" in _codes(excinfo.value)
    assert cleanup_conn.removed == []
    assert _rm_calls(cleanup_conn) == []
    assert not (tmp_path / "CLEANED.json").exists()


def test_real_persisted_state_refuses_while_a_task_is_still_running(tmp_path):
    spec, _dag, loaded, result = _real_chain(tmp_path, surf_status="running")
    assert any(record.status == "running" for record in loaded.tasks)

    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=loaded,
            ),
        )
    assert "adapter_cleanup_session_active" in _codes(excinfo.value)
    assert cleanup_conn.removed == []
    assert _rm_calls(cleanup_conn) == []
    assert not (tmp_path / "CLEANED.json").exists()


def test_real_persisted_state_refuses_a_submitted_record_with_no_task_record(tmp_path):
    """Only the segmentation was observed; the surface submission stays active."""

    spec, _dag, loaded, result = _real_chain(tmp_path, observe_surf=False)
    assert [record.task_key for record in loaded.tasks] == [f"{SESSION_ONE}/seg"]
    assert sorted(record.phase for record in loaded.submissions) == [
        "submitted",
        "submitted",
    ]

    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=loaded,
            ),
        )
    assert "adapter_cleanup_session_active" in _codes(excinfo.value)
    assert cleanup_conn.removed == []
    assert _rm_calls(cleanup_conn) == []
    assert not (tmp_path / "CLEANED.json").exists()


@pytest.mark.parametrize("phase", ["planned", "uncertain"])
def test_real_persisted_state_refuses_a_planned_or_uncertain_record(tmp_path, phase):
    """An unconfirmed submission blocks even when every task says completed.

    The planned record is not hand-built: the real
    :func:`fastsurfer_state.apply_decision` records it for the second session of
    the spec, and the uncertain variant comes from the real
    :func:`fastsurfer_state.reconcile_unconfirmed`.
    """

    spec, _dag, loaded, result = _real_chain(tmp_path, subjects=("sub-001", "sub-002"))
    state_path = tmp_path / "state.json"

    planned = [
        record
        for record in loaded.submissions
        if record.task_key == f"{SESSION_TWO}/seg"
    ]
    assert len(planned) == 1 and planned[0].phase == "planned"
    assert all(record.status == "completed" for record in loaded.tasks)

    current = loaded
    if phase == "uncertain":
        reconciled = reconcile_unconfirmed(
            state=current,
            submission_key=planned[0].submission_key,
            evidence=ReconcileEvidence(kind="unknown"),
            expected_state_hash=current.state_hash,
        )
        save_state(
            path=state_path,
            state=reconciled.state,
            expected_state_hash=current.state_hash,
        )
        current = load_state(state_path)

    recorded = current.submission(planned[0].submission_key)
    assert recorded is not None and recorded.phase == phase
    assert all(record.status == "completed" for record in current.tasks)

    cleanup_conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(
            cleanup_conn,
            _cleanup_request(
                spec,
                target=_staging_dir(spec),
                session_id=SESSION_ONE,
                verified_path=result.verified_path,
                marker_path=tmp_path / "CLEANED.json",
                state=current,
            ),
        )
    assert "adapter_cleanup_session_active" in _codes(excinfo.value)
    assert cleanup_conn.removed == []
    assert _rm_calls(cleanup_conn) == []
    assert not (tmp_path / "CLEANED.json").exists()
