"""Stage-2a tests for the FastSurfer HPC adapter.

Everything is synthetic and every remote effect goes through
:class:`tests.fastsurfer_adapter_fixtures.FakeConnection`.  No real SLURM
command, container, cluster, path or credential is used, and no test may open a
transport.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import fastsurfer_hpc_adapter as ad  # noqa: E402
from neuconn_app.utils.fastsurfer_scheduler import LimitSnapshot  # noqa: E402
from neuconn_app.utils.fastsurfer_slurm import build_stage_manifest  # noqa: E402
from neuconn_app.utils.fastsurfer_spec import SpecRefused  # noqa: E402
from neuconn_app.utils.fastsurfer_state import (  # noqa: E402
    SchedulerState,
    load_state,
    save_state,
)
from tests.fastsurfer_service_fixtures import RecordingFakeConnection  # noqa: E402
from tests.fastsurfer_adapter_fixtures import (  # noqa: E402
    SINFO_ROWS,
    SYNTH_ATTEMPT_ID,
    SYNTH_HOSTNAME,
    SYNTH_WORK_ROOT,
    FakeConnection,
    adaptive_dag,
    adaptive_pools,
    adaptive_spec,
    first_action,
    fresh_state,
)

NODE_MODELS = {
    "synth_pool_gpu_a": [
        {
            "name": "synth-gpu-01",
            "gpu_model": "SynthGPU-A",
            "gpu_count": 4,
            "driver_version": "999.99",
            "runtime_version": "12.9",
        }
    ],
    "synth_pool_cpu_a": [{"name": "synth-cpu-01"}],
}


def _inventory_conn(squeue: str = "", sacctmgr: str = "") -> FakeConnection:
    responses = [(SINFO_ROWS, "", 0), (squeue, "", 0)]
    if sacctmgr:
        responses.append((sacctmgr, "", 0))
    return FakeConnection(responses=responses)


def _codes(exc) -> set:
    return set(exc.codes)


def _lock_paths(spec):
    base = f"{SYNTH_WORK_ROOT}/fastsurfer/staging/{spec.spec_hash}"
    return f"{base}/lock", f"{base}/lock/owner.json"


# ---------------------------------------------------------------------------
# Module hygiene
# ---------------------------------------------------------------------------


def test_adapter_module_imports_no_transport():
    source = (
        REPO_ROOT / "neuconn_app" / "utils" / "fastsurfer_hpc_adapter.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source)
    forbidden = {"paramiko", "subprocess", "socket", "ssh", "hpc"}
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.add(node.module.split(".")[-1])
    assert forbidden.isdisjoint(imported), imported & forbidden


def test_transfer_module_imports_no_transport_at_module_level():
    source = (
        REPO_ROOT / "neuconn_app" / "utils" / "fastsurfer_transfer.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source)
    # only module-level statements: the factory imports subprocess inside a
    # function body on purpose.
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] != "subprocess"
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[-1] != "subprocess"


def test_adapter_namespace_has_no_transport_attribute():
    assert not hasattr(ad, "paramiko")
    assert not hasattr(ad, "subprocess")


def test_importing_the_adapter_does_not_load_paramiko():
    code = (
        "import sys; sys.path.insert(0, %r);"
        "import neuconn_app.utils.fastsurfer_hpc_adapter as a;"
        "import neuconn_app.utils.fastsurfer_transfer as t;"
        "print('paramiko' in sys.modules, 'subprocess' in sys.modules)"
    ) % str(REPO_ROOT)
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "False False"


def test_fake_connection_exposes_no_transport():
    conn = FakeConnection()
    assert not hasattr(conn, "ssh")
    assert not hasattr(conn, "sftp")


# ---------------------------------------------------------------------------
# Result normalisation
# ---------------------------------------------------------------------------


def test_normalize_accepts_the_real_tuple_result():
    result = ad.normalize_result("x", ("out", "err", 3))
    assert (result.stdout, result.stderr, result.exit_code) == ("out", "err", 3)
    assert result.ok is False


def test_normalize_accepts_a_mapping_result():
    result = ad.normalize_result("x", {"stdout": "o", "stderr": "e", "exit_code": 0})
    assert result.ok is True


def test_normalize_accepts_an_object_result():
    class Result:
        stdout = "o"
        stderr = "e"
        exit_code = 0

    assert ad.normalize_result("x", Result()).stdout == "o"


def test_normalize_refuses_an_unreadable_result():
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.normalize_result("x", "not a result")
    assert "adapter_output_malformed" in _codes(excinfo.value)


def test_normalize_refuses_a_non_integer_exit_code():
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.normalize_result("x", ("o", "e", "zero"))
    assert "adapter_output_malformed" in _codes(excinfo.value)


def test_connection_ops_refuses_a_run_sh_command():
    ops = ad.ConnectionOps(FakeConnection())
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ops.execute("./run.sh")
    assert "adapter_command_rejected" in _codes(excinfo.value)
    assert ops.evidence == []


def test_connection_ops_requires_a_connection():
    ops = ad.ConnectionOps(None)
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ops.execute("sinfo")
    assert "adapter_connection_missing" in _codes(excinfo.value)


def test_connection_ops_turns_a_transport_failure_into_a_transport_error():
    ops = ad.ConnectionOps(FakeConnection(responses=[TimeoutError("boom")]))
    with pytest.raises(ad.TransportError):
        ops.execute("squeue -h")


def test_connection_ops_records_read_write_and_mkdir_evidence():
    conn = FakeConnection()
    ops = ad.ConnectionOps(conn)
    ops.mkdir_p("/srv/x", operation="create root")
    ops.write_file("payload", "/srv/x/f", operation="write file")
    assert ops.read_file("/srv/x/f", operation="read file") == "payload"
    kinds = [item.kind for item in ops.evidence]
    assert kinds == ["mkdir_p", "write_file", "read_file"]
    assert all(item.operation for item in ops.evidence)
    assert all(item.path for item in ops.evidence)
    assert ops.evidence[1].result_sha256 == ad.sha256_text("payload")


def test_connection_ops_records_a_failed_read():
    conn = FakeConnection()
    ops = ad.ConnectionOps(conn)
    assert ops.read_file("/srv/absent", operation="read file") is None
    assert ops.evidence[-1].kind == "read_file"
    assert ops.evidence[-1].exit_code == 1


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def test_discover_inventory_runs_only_the_fixed_commands():
    conn = _inventory_conn()
    ad.discover_inventory(conn, verified_node_models=NODE_MODELS)
    assert conn.calls == [ad.SINFO_COMMAND, ad.SQUEUE_COMMAND]


def test_discover_inventory_builds_verified_pools():
    conn = _inventory_conn()
    inventory = ad.discover_inventory(
        conn, verified_node_models=NODE_MODELS, pool_gres={"synth_pool_gpu_a": "gpu:1"}
    )
    pools = {pool.partition: pool for pool in inventory.pools}
    assert pools["synth_pool_gpu_a"].device_class == "gpu"
    assert pools["synth_pool_gpu_a"].verified is True
    assert pools["synth_pool_gpu_a"].gres == "gpu:1"
    assert pools["synth_pool_gpu_a"].gpu_models == ("SynthGPU-A",)
    assert pools["synth_pool_cpu_a"].device_class == "cpu"


def test_discover_inventory_flags_a_pool_without_a_node_mapping():
    conn = _inventory_conn()
    inventory = ad.discover_inventory(conn, verified_node_models={})
    assert all(pool.verified is False for pool in inventory.pools)
    assert all(pool.gpu_models == () for pool in inventory.pools)


def test_discover_inventory_never_invents_a_gpu_model():
    conn = _inventory_conn()
    inventory = ad.discover_inventory(
        conn,
        verified_node_models={"synth_pool_cpu_a": [{"name": "cpu-1"}]},
        pool_gres={"synth_pool_gpu_a": "gpu:1"},
    )
    gpu_pool = next(
        pool for pool in inventory.pools if pool.partition == "synth_pool_gpu_a"
    )
    assert gpu_pool.gpu_models == ()
    assert gpu_pool.verified is False


def test_discover_inventory_never_uses_sinfo_gres_as_a_request():
    conn = _inventory_conn()
    inventory = ad.discover_inventory(conn, verified_node_models=NODE_MODELS)
    gpu_pool = next(
        pool for pool in inventory.pools if pool.partition == "synth_pool_gpu_a"
    )
    assert gpu_pool.gres == ""
    assert any("never used as a request" in note for note in gpu_pool.notes)


def test_discover_inventory_refuses_a_gres_on_a_cpu_pool():
    conn = _inventory_conn()
    with pytest.raises(SpecRefused) as excinfo:
        ad.discover_inventory(
            conn,
            verified_node_models=NODE_MODELS,
            pool_gres={"synth_pool_cpu_a": "gpu:1"},
        )
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_discover_inventory_refuses_a_malformed_gres():
    conn = _inventory_conn()
    with pytest.raises(SpecRefused) as excinfo:
        ad.discover_inventory(
            conn,
            verified_node_models=NODE_MODELS,
            pool_gres={"synth_pool_gpu_a": "gpu"},
        )
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_discover_inventory_records_command_evidence_hashes():
    conn = _inventory_conn()
    inventory = ad.discover_inventory(conn, verified_node_models=NODE_MODELS)
    assert len(inventory.evidence) == 2
    assert all(len(item.stdout_sha256) == 64 for item in inventory.evidence)
    assert inventory.inventory_hash


def test_discover_inventory_never_claims_free_capacity():
    conn = _inventory_conn()
    inventory = ad.discover_inventory(conn, verified_node_models=NODE_MODELS)
    for pool in inventory.pools:
        assert any("never claimed to be free capacity" in note for note in pool.notes)


def test_discover_inventory_queries_associations_only_with_a_user():
    conn = _inventory_conn(sacctmgr="synth_pool_gpu_a|normal|4|8|cpu=64\n")
    ad.discover_inventory(conn, verified_node_models=NODE_MODELS, user="synth_user")
    assert any(command.startswith("sacctmgr -nP show assoc") for command in conn.calls)


def test_discover_inventory_refuses_an_unsafe_user_token():
    conn = _inventory_conn()
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.discover_inventory(conn, verified_node_models=NODE_MODELS, user="a; rm -rf /")
    assert "adapter_command_rejected" in _codes(excinfo.value)


def test_discover_inventory_reads_a_qos_cap():
    conn = _inventory_conn(sacctmgr="synth_pool_gpu_a|normal|4|8|cpu=64\n")
    inventory = ad.discover_inventory(
        conn, verified_node_models=NODE_MODELS, user="synth_user"
    )
    assert inventory.limits.qos_max_running == 4
    assert inventory.limits.account_max_running is None


def test_discover_inventory_applies_partitionless_rows_to_the_account_cap():
    conn = _inventory_conn(sacctmgr="|normal|3|9|cpu=64\n")
    inventory = ad.discover_inventory(
        conn,
        verified_node_models=NODE_MODELS,
        user="synth_user",
        partitions=("synth_pool_gpu_a",),
    )
    assert inventory.limits.account_max_running == 3
    assert inventory.limits.qos_max_running is None


def test_discover_inventory_keeps_partitionless_rows_when_partitions_are_supplied():
    conn = _inventory_conn(
        sacctmgr="synth_pool_gpu_a|normal|4|8|cpu=64\n|normal|2|9|cpu=64\n"
    )
    inventory = ad.discover_inventory(
        conn,
        verified_node_models=NODE_MODELS,
        user="synth_user",
        partitions=("synth_pool_gpu_a",),
    )
    assert inventory.limits.qos_max_running == 4
    assert inventory.limits.account_max_running == 2


def test_discover_inventory_leaves_a_cap_unverified_when_absent():
    conn = _inventory_conn()
    inventory = ad.discover_inventory(conn, verified_node_models=NODE_MODELS)
    assert inventory.limits.qos_max_running is None
    assert inventory.limits.account_max_running is None
    assert inventory.limits.group_max_running is None


def test_discover_inventory_counts_external_occupancy_per_pool():
    conn = _inventory_conn(
        squeue="1001|RUNNING|other_job|synth_pool_gpu_a|someone\n"
        "1002|PENDING|other_job|synth_pool_cpu_a|someone\n"
    )
    inventory = ad.discover_inventory(conn, verified_node_models=NODE_MODELS)
    assert inventory.limits.external_pool_running == {"synth_pool_gpu_a": 1}
    assert inventory.limits.external_pool_pending == {"synth_pool_cpu_a": 1}


def test_discover_inventory_excludes_own_jobs_from_external_occupancy():
    conn = _inventory_conn(squeue="1001|RUNNING|fs_seg_x|synth_pool_gpu_a|me\n")
    inventory = ad.discover_inventory(
        conn, verified_node_models=NODE_MODELS, own_job_ids=("1001",)
    )
    assert inventory.limits.external_pool_running == {}


def test_discover_inventory_refuses_a_malformed_squeue_row():
    conn = _inventory_conn(squeue="1001|RUNNING|job|partition\n")
    with pytest.raises(SpecRefused) as excinfo:
        ad.discover_inventory(conn, verified_node_models=NODE_MODELS)
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_discover_inventory_refuses_an_unknown_scheduler_state():
    conn = _inventory_conn(squeue="1001|WARP_SPEED|job|synth_pool_gpu_a|me\n")
    with pytest.raises(SpecRefused) as excinfo:
        ad.discover_inventory(conn, verified_node_models=NODE_MODELS)
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_discover_inventory_refuses_a_failed_sinfo():
    conn = FakeConnection(responses=[("", "sinfo: error", 1)])
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.discover_inventory(conn, verified_node_models=NODE_MODELS)
    assert "adapter_command_failed" in _codes(excinfo.value)


def test_discover_inventory_refuses_an_empty_sinfo_answer():
    conn = FakeConnection(responses=[("   \n", "", 0)])
    with pytest.raises(SpecRefused) as excinfo:
        ad.discover_inventory(conn, verified_node_models=NODE_MODELS)
    assert "snapshot_invalid" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# Submission
# ---------------------------------------------------------------------------


def _submit(tmp_path, conn, **kwargs):
    spec = kwargs.pop("spec", None) or adaptive_spec()
    dag = kwargs.pop("dag", None) or adaptive_dag(spec)
    action = kwargs.pop("action", None) or first_action(spec, dag)
    kwargs.setdefault("approval_id", "appr-1")
    kwargs.setdefault("hostname", SYNTH_HOSTNAME)
    kwargs.setdefault("now", "2026-12-23T23:59:00")
    return ad.submit_action(
        conn,
        state_path=tmp_path / "state.json",
        action=action,
        spec=spec,
        dag=dag,
        sequence=1,
        work_root=SYNTH_WORK_ROOT,
        **kwargs,
    )


def test_submit_dry_run_makes_no_connection_calls(tmp_path):
    conn = FakeConnection()
    outcome = _submit(tmp_path, conn, dry_run=True)
    assert conn.calls == []
    assert outcome.dry_run is True
    assert outcome.phase == "dry_run"
    assert outcome.job_name.startswith("fs_seg_")
    assert not (tmp_path / "state.json").exists()


def test_submit_requires_an_approval_id(tmp_path):
    conn = FakeConnection()
    with pytest.raises(ad.AdapterRefused) as excinfo:
        _submit(tmp_path, conn, approval_id="")
    assert "adapter_submission_approval_missing" in _codes(excinfo.value)
    assert conn.calls == []


def test_submit_acquires_the_remote_lock_before_writing_state(tmp_path):
    spec = adaptive_spec()
    conn = FakeConnection(responses=[("Submitted batch job 4242\n", "", 0)])
    _submit(tmp_path, conn, spec=spec)
    lock_dir, owner_file = _lock_paths(spec)
    assert conn.calls[0] == f"mkdir -- {lock_dir}"
    assert any(path == owner_file for path, _content in conn.writes)


def test_submit_writes_an_owner_document_with_token_hostname_and_pid(tmp_path):
    spec = adaptive_spec()
    conn = FakeConnection(responses=[("Submitted batch job 4242\n", "", 0)])
    _submit(tmp_path, conn, spec=spec)
    _lock_dir, owner_file = _lock_paths(spec)
    payload = next(content for path, content in conn.writes if path == owner_file)
    owner = json.loads(payload)
    assert owner["hostname"] == SYNTH_HOSTNAME
    assert owner["owner_token"]
    assert isinstance(owner["pid"], int)
    assert owner["submission_key"].endswith("|" + SYNTH_ATTEMPT_ID)


def test_submit_verifies_the_owner_document_hash(tmp_path):
    spec = adaptive_spec()
    conn = FakeConnection(responses=[("Submitted batch job 4242\n", "", 0)])
    _submit(tmp_path, conn, spec=spec)
    _lock_dir, owner_file = _lock_paths(spec)
    assert any(command.startswith(f"sha256sum -- {owner_file}") for command in conn.calls)


def test_submit_confirms_the_job_id(tmp_path):
    conn = FakeConnection(responses=[("Submitted batch job 4242\n", "", 0)])
    outcome = _submit(tmp_path, conn)
    assert outcome.phase == "submitted"
    assert outcome.job_id == "4242"
    assert outcome.script_sha256


def test_submit_persists_the_planned_record_before_sbatch(tmp_path):
    conn = FakeConnection(responses=[("Submitted batch job 4242\n", "", 0)])
    _submit(tmp_path, conn)
    state = load_state(tmp_path / "state.json")
    assert state.submissions[0].phase == "submitted"
    assert any(command.startswith("sbatch ") for command in conn.calls)


def test_submit_verifies_the_remote_script_hash_before_sbatch(tmp_path):
    conn = FakeConnection(responses=[("Submitted batch job 4242\n", "", 0)])
    _submit(tmp_path, conn)
    sbatch_index = next(
        index for index, command in enumerate(conn.calls) if command.startswith("sbatch ")
    )
    sha_index = next(
        index
        for index, command in enumerate(conn.calls)
        if command.startswith("sha256sum -- ") and "staging" in command
    )
    assert sha_index < sbatch_index


def test_submit_voids_the_record_when_the_script_hash_mismatches(tmp_path):
    conn = FakeConnection(responses=[("Submitted batch job 4242\n", "", 0)])
    # ".sh" names only the staged action script: the run lock owner document now
    # also lives under .../fastsurfer/staging/<spec_hash>/, so "staging" would
    # corrupt the lock acquisition instead of the staged script.
    conn.corrupt_sha_substrings = [".sh"]
    with pytest.raises(ad.AdapterRefused) as excinfo:
        _submit(tmp_path, conn)
    assert "adapter_remote_hash_mismatch" in _codes(excinfo.value)
    assert not any(command.startswith("sbatch ") for command in conn.calls)
    state = load_state(tmp_path / "state.json")
    assert state.submissions[0].phase == "voided"


def test_a_voided_pre_sbatch_record_allows_a_new_attempt(tmp_path):
    conn = FakeConnection(responses=[("Submitted batch job 4242\n", "", 0)])
    # ".sh" names only the staged action script: the run lock owner document now
    # also lives under .../fastsurfer/staging/<spec_hash>/, so "staging" would
    # corrupt the lock acquisition instead of the staged script.
    conn.corrupt_sha_substrings = [".sh"]
    with pytest.raises(ad.AdapterRefused):
        _submit(tmp_path, conn)

    spec = adaptive_spec()
    dag2 = adaptive_dag(spec, attempt_id="attempt-02")
    retry = FakeConnection(responses=[("Submitted batch job 777\n", "", 0)])
    outcome = ad.submit_action(
        retry,
        state_path=tmp_path / "state.json",
        action=first_action(spec, dag2),
        spec=spec,
        dag=dag2,
        sequence=2,
        work_root=SYNTH_WORK_ROOT,
        approval_id="appr-2",
        hostname=SYNTH_HOSTNAME,
        now="2026-12-23T23:59:30",
    )
    assert outcome.job_id == "777"
    state = load_state(tmp_path / "state.json")
    phases = {record.submission_key: record.phase for record in state.submissions}
    assert phases["sub-001/ses-01/seg|attempt-01"] == "voided"
    assert phases["sub-001/ses-01/seg|attempt-02"] == "submitted"


def test_submit_records_uncertain_on_an_unparsable_sbatch(tmp_path):
    conn = FakeConnection(responses=[("something went wrong\n", "", 0)])
    with pytest.raises(ad.ReconciliationRequired) as excinfo:
        _submit(tmp_path, conn)
    assert excinfo.value.details["submission_key"]
    state = load_state(tmp_path / "state.json")
    assert state.submissions[0].phase == "uncertain"


def test_submit_records_uncertain_on_a_transport_timeout(tmp_path):
    conn = FakeConnection(responses=[TimeoutError("ssh timeout")])
    with pytest.raises(ad.ReconciliationRequired):
        _submit(tmp_path, conn)
    state = load_state(tmp_path / "state.json")
    assert state.submissions[0].phase == "uncertain"
    assert state.submissions[0].job_id == ""


def test_reconciliation_required_documents_the_hung_sbatch_limitation(tmp_path):
    conn = FakeConnection(responses=[TimeoutError("ssh timeout")])
    with pytest.raises(ad.ReconciliationRequired) as excinfo:
        _submit(tmp_path, conn)
    assert "waits for the remote exit status" in str(excinfo.value)


def test_submit_docstring_documents_the_hung_sbatch_limitation():
    doc = ad.submit_action.__doc__ or ""
    assert "A hung" in doc and "cannot be detected here" in doc
    assert "Reconciliation through" in doc


def test_submit_never_resubmits_an_uncertain_record(tmp_path):
    conn = FakeConnection(responses=[TimeoutError("ssh timeout")])
    with pytest.raises(ad.ReconciliationRequired):
        _submit(tmp_path, conn)
    second = FakeConnection(responses=[("Submitted batch job 1\n", "", 0)])
    with pytest.raises(SpecRefused):
        _submit(tmp_path, second)
    assert not any(command.startswith("sbatch ") for command in second.calls)


def test_submit_never_resubmits_a_confirmed_record(tmp_path):
    conn = FakeConnection(responses=[("Submitted batch job 4242\n", "", 0)])
    _submit(tmp_path, conn)
    second = FakeConnection(responses=[("Submitted batch job 5\n", "", 0)])
    with pytest.raises(SpecRefused):
        _submit(tmp_path, second)
    assert not any(command.startswith("sbatch ") for command in second.calls)


def test_submit_refuses_a_concurrent_state_change(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    action = first_action(spec, dag)
    path = tmp_path / "state.json"
    save_state(path=path, state=fresh_state(spec), expected_state_hash="")

    original_read = ad._read_state_or_none

    def racing_read(target):
        state = original_read(target)
        if state is not None:
            from neuconn_app.utils.fastsurfer_state import begin_submission

            competing_action = first_action(spec, dag, state=state, sequence=2)
            competing = begin_submission(
                state=state,
                action=competing_action,
                sequence=2,
                expected_state_hash=state.state_hash,
            )
            save_state(
                path=target, state=competing.state, expected_state_hash=state.state_hash
            )
        return state

    ad._read_state_or_none = racing_read
    conn = FakeConnection(responses=[("Submitted batch job 1\n", "", 0)])
    try:
        with pytest.raises(SpecRefused) as excinfo:
            ad.submit_action(
                conn,
                state_path=path,
                action=action,
                spec=spec,
                dag=dag,
                sequence=1,
                work_root=SYNTH_WORK_ROOT,
                approval_id="appr-1",
                hostname=SYNTH_HOSTNAME,
            )
    finally:
        ad._read_state_or_none = original_read
    assert "stale_state" in _codes(excinfo.value)
    assert not any(command.startswith("sbatch ") for command in conn.calls)


def test_submit_refuses_when_the_remote_lock_is_held(tmp_path):
    spec = adaptive_spec()
    lock_dir, owner_file = _lock_paths(spec)
    conn = FakeConnection(responses=[("Submitted batch job 1\n", "", 0)])
    conn.dirs.append(lock_dir)
    conn.files[owner_file] = json.dumps(
        {"owner_token": "other", "hostname": "other-host", "pid": 1}
    )
    with pytest.raises(ad.AdapterRefused) as excinfo:
        _submit(tmp_path, conn, spec=spec)
    assert "adapter_remote_lock_held" in _codes(excinfo.value)
    assert excinfo.value.refusals[0].details["owner"]["hostname"] == "other-host"
    assert not (tmp_path / "state.json").exists()
    assert not any(command.startswith("sbatch ") for command in conn.calls)


def test_a_held_lock_writes_no_planned_record_and_a_clean_retry_works(tmp_path):
    spec = adaptive_spec()
    lock_dir, owner_file = _lock_paths(spec)
    blocked = FakeConnection(responses=[("Submitted batch job 1\n", "", 0)])
    blocked.dirs.append(lock_dir)
    blocked.files[owner_file] = json.dumps({"owner_token": "other"})
    with pytest.raises(ad.AdapterRefused):
        _submit(tmp_path, blocked, spec=spec)
    assert not (tmp_path / "state.json").exists()

    retry = FakeConnection(responses=[("Submitted batch job 99\n", "", 0)])
    outcome = _submit(tmp_path, retry, spec=spec)
    assert outcome.job_id == "99"


def test_release_stale_remote_lock_requires_an_approval_id():
    spec = adaptive_spec()
    lock_dir, owner_file = _lock_paths(spec)
    conn = FakeConnection()
    conn.dirs.append(lock_dir)
    conn.files[owner_file] = json.dumps({"owner_token": "tok"})
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.release_stale_remote_lock(
            conn, lock_path=lock_dir, expected_owner_token="tok", approval_id=""
        )
    assert "adapter_release_approval_missing" in _codes(excinfo.value)


def test_release_stale_remote_lock_requires_a_matching_token():
    spec = adaptive_spec()
    lock_dir, owner_file = _lock_paths(spec)
    conn = FakeConnection()
    conn.dirs.append(lock_dir)
    conn.files[owner_file] = json.dumps({"owner_token": "tok"})
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.release_stale_remote_lock(
            conn, lock_path=lock_dir, expected_owner_token="other", approval_id="op-1"
        )
    assert "adapter_lock_owner_mismatch" in _codes(excinfo.value)


def test_release_stale_remote_lock_without_an_owner_document_uses_rmdir_only():
    spec = adaptive_spec()
    lock_dir, _owner_file = _lock_paths(spec)
    conn = FakeConnection()
    conn.dirs.append(lock_dir)
    result = ad.release_stale_remote_lock(
        conn, lock_path=lock_dir, expected_owner_token="tok", approval_id="op-1"
    )
    assert result["owner_document_present"] is False
    assert result["released"] is True
    assert not any(command.startswith("rm -- ") for command in conn.calls)
    assert any(command.startswith("rmdir -- ") for command in conn.calls)
    assert not any(command.startswith("rm -rf") for command in conn.calls)


def test_release_stale_remote_lock_reports_a_failed_rmdir():
    spec = adaptive_spec()
    lock_dir, _owner_file = _lock_paths(spec)
    conn = FakeConnection()  # the directory is not in conn.dirs -> rmdir fails
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.release_stale_remote_lock(
            conn, lock_path=lock_dir, expected_owner_token="tok", approval_id="op-1"
        )
    refusal = excinfo.value.refusals[0]
    assert refusal.code == "adapter_lock_release_failed"
    assert refusal.details["lock_still_present"] is True
    assert "still present" in refusal.message


def test_release_stale_remote_lock_reports_a_failed_owner_removal():
    spec = adaptive_spec()
    lock_dir, owner_file = _lock_paths(spec)
    conn = FakeConnection()
    conn.dirs.append(lock_dir)
    # readable through the connection reader but not removable by "rm --"
    conn.remote_files[owner_file] = json.dumps({"owner_token": "tok"})
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.release_stale_remote_lock(
            conn, lock_path=lock_dir, expected_owner_token="tok", approval_id="op-1"
        )
    refusal = excinfo.value.refusals[0]
    assert refusal.code == "adapter_lock_release_failed"
    assert refusal.details["lock_still_present"] is True


def test_release_stale_remote_lock_removes_owner_then_rmdir():
    spec = adaptive_spec()
    lock_dir, owner_file = _lock_paths(spec)
    conn = FakeConnection()
    conn.dirs.append(lock_dir)
    conn.files[owner_file] = json.dumps({"owner_token": "tok"})
    result = ad.release_stale_remote_lock(
        conn, lock_path=lock_dir, expected_owner_token="tok", approval_id="op-1"
    )
    assert result["path"] == lock_dir
    assert not any(command.startswith("rm -rf") for command in conn.calls)
    assert any(command.startswith("rm -- ") for command in conn.calls)
    assert any(command.startswith("rmdir -- ") for command in conn.calls)


def test_submit_releases_its_own_lock_after_the_operation(tmp_path):
    spec = adaptive_spec()
    conn = FakeConnection(responses=[("Submitted batch job 1\n", "", 0)])
    _submit(tmp_path, conn, spec=spec)
    lock_dir, owner_file = _lock_paths(spec)
    assert any(command == f"rm -- {owner_file}" for command in conn.calls)
    assert any(command == f"rmdir -- {lock_dir}" for command in conn.calls)


def test_submit_reports_a_failed_own_rmdir_as_lock_still_present(tmp_path):
    spec = adaptive_spec()
    lock_dir, _owner_file = _lock_paths(spec)
    conn = FakeConnection(responses=[("Submitted batch job 1\n", "", 0)])
    conn.rmdir_failure = True
    outcome = _submit(tmp_path, conn, spec=spec)
    assert outcome.phase == "submitted"
    assert lock_dir in conn.dirs
    warnings = [note for note in outcome.notes if "lock_release_warning:" in note]
    assert warnings
    assert "still present" in warnings[0]
    assert '"lock_still_present": true' in warnings[0]
    assert '"stage": "rmdir"' in warnings[0]
    rmdir_evidence = [
        item for item in outcome.evidence if item.command.startswith("rmdir -- ")
    ]
    assert rmdir_evidence
    assert rmdir_evidence[-1].exit_code != 0


def test_submit_uses_base64_when_the_connection_has_no_write_api(tmp_path):
    conn = FakeConnection(
        responses=[("Submitted batch job 1\n", "", 0)], with_write_api=False
    )
    outcome = _submit(tmp_path, conn)
    assert outcome.phase == "submitted"
    assert any("base64 -d >" in command for command in conn.calls)


def test_submit_refuses_a_payload_above_the_inline_cap(tmp_path):
    conn = FakeConnection(
        responses=[("Submitted batch job 1\n", "", 0)], with_write_api=False
    )
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    action = first_action(spec, dag)
    original = ad.render_action_script

    def huge(**kwargs):
        return original(**kwargs) + ("#" * (ad.MAX_INLINE_BYTES + 10))

    ad.render_action_script = huge
    try:
        with pytest.raises(ad.AdapterRefused) as excinfo:
            ad.submit_action(
                conn,
                state_path=tmp_path / "state.json",
                action=action,
                spec=spec,
                dag=dag,
                sequence=1,
                work_root=SYNTH_WORK_ROOT,
                approval_id="appr-1",
                hostname=SYNTH_HOSTNAME,
            )
    finally:
        ad.render_action_script = original
    assert "adapter_remote_write_failed" in _codes(excinfo.value)


def test_submit_never_runs_run_sh(tmp_path):
    conn = FakeConnection(responses=[("Submitted batch job 1\n", "", 0)])
    _submit(tmp_path, conn)
    assert not any("run.sh" in command for command in conn.calls)


def test_submit_confines_the_staging_path_to_the_work_root(tmp_path):
    conn = FakeConnection(responses=[("Submitted batch job 1\n", "", 0)])
    outcome = _submit(tmp_path, conn)
    assert outcome.script_path.startswith(SYNTH_WORK_ROOT + "/")


def test_submit_records_the_plan_timestamp(tmp_path):
    conn = FakeConnection(responses=[("Submitted batch job 1\n", "", 0)])
    _submit(tmp_path, conn, now="2026-12-23T23:59:00")
    meta = json.loads(
        (tmp_path / "state.json.submit-meta.json").read_text(encoding="utf-8")
    )
    assert meta["sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID]["planned_at"] == (
        "2026-12-23T23:59:00"
    )


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------


def _uncertain_state(tmp_path, *, now="2026-12-23T23:59:00"):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    conn = FakeConnection(responses=[TimeoutError("ssh timeout")])
    with pytest.raises(ad.ReconciliationRequired):
        ad.submit_action(
            conn,
            state_path=tmp_path / "state.json",
            action=first_action(spec, dag),
            spec=spec,
            dag=dag,
            sequence=1,
            work_root=SYNTH_WORK_ROOT,
            approval_id="appr-1",
            hostname=SYNTH_HOSTNAME,
            now=now,
        )
    return spec, dag, load_state(tmp_path / "state.json")


def _job_name(spec, dag):
    return ad.job_name_for_action(
        spec=spec, action=first_action(spec, dag), task=dag.task("sub-001/ses-01/seg")
    )


def test_reconcile_found_marks_the_record_submitted(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path)
    job_name = _job_name(spec, dag)
    conn = FakeConnection(
        responses=[
            (f"4242|RUNNING|{job_name}|synth_pool_gpu_a|me\n", "", 0),
            ("", "", 0),
        ]
    )
    outcome = ad.reconcile_submission(
        conn,
        state_path=tmp_path / "state.json",
        spec=spec,
        dag=dag,
        submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
        pools=adaptive_pools(),
    )
    assert outcome.kind == "found"
    assert outcome.job_id == "4242"
    state = load_state(tmp_path / "state.json")
    assert state.submissions[0].phase == "submitted"


def test_reconcile_uses_the_recorded_plan_timestamp_as_the_sacct_window(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path, now="2026-12-23T23:59:00")
    conn = FakeConnection(responses=[("", "", 0), ("", "", 0)])
    outcome = ad.reconcile_submission(
        conn,
        state_path=tmp_path / "state.json",
        spec=spec,
        dag=dag,
        submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
        pools=adaptive_pools(),
    )
    assert outcome.plan_timestamp == "2026-12-23T23:59:00"
    assert outcome.sacct_starttime == "2026-12-22T23:59:00"
    assert outcome.window == "2026-12-22T23:59:00..now"
    sacct = next(command for command in conn.calls if command.startswith("sacct "))
    assert "-X" in sacct and "-S 2026-12-22T23:59:00" in sacct


def test_reconcile_finds_a_job_submitted_before_midnight(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path, now="2026-12-23T23:59:00")
    job_name = _job_name(spec, dag)
    conn = FakeConnection(
        responses=[
            ("", "", 0),
            (f"4242|{job_name}|COMPLETED|synth_pool_gpu_a|0:0\n", "", 0),
        ]
    )
    outcome = ad.reconcile_submission(
        conn,
        state_path=tmp_path / "state.json",
        spec=spec,
        dag=dag,
        submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
        pools=adaptive_pools(),
    )
    assert outcome.kind == "found"
    state = load_state(tmp_path / "state.json")
    assert state.submissions[0].phase == "submitted"
    assert state.submissions[0].phase != "voided"


def test_reconcile_falls_back_to_the_documented_epoch_window(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path)
    (tmp_path / "state.json.submit-meta.json").unlink()
    conn = FakeConnection(responses=[("", "", 0), ("", "", 0)])
    outcome = ad.reconcile_submission(
        conn,
        state_path=tmp_path / "state.json",
        spec=spec,
        dag=dag,
        submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
        pools=adaptive_pools(),
    )
    assert outcome.plan_timestamp == ad.DEFAULT_SACCT_STARTTIME
    assert outcome.sacct_starttime == ad.DEFAULT_SACCT_STARTTIME


def test_reconcile_refuses_a_malformed_window(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path)
    conn = FakeConnection(responses=[("", "", 0), ("", "", 0)])
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.reconcile_submission(
            conn,
            state_path=tmp_path / "state.json",
            spec=spec,
            dag=dag,
            submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
            pools=adaptive_pools(),
            starttime="yesterday",
        )
    assert "adapter_reconcile_window_invalid" in _codes(excinfo.value)


def test_reconcile_refuses_a_failed_sacct_query(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path)
    conn = FakeConnection(responses=[("", "", 0), ("", "sacct: bad option", 1)])
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.reconcile_submission(
            conn,
            state_path=tmp_path / "state.json",
            spec=spec,
            dag=dag,
            submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
            pools=adaptive_pools(),
        )
    assert "adapter_command_failed" in _codes(excinfo.value)
    state = load_state(tmp_path / "state.json")
    assert state.submissions[0].phase == "uncertain"


def test_reconcile_refuses_an_ambiguous_match(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path)
    job_name = _job_name(spec, dag)
    conn = FakeConnection(
        responses=[
            (
                f"4242|RUNNING|{job_name}|synth_pool_gpu_a|me\n"
                f"4243|RUNNING|{job_name}|synth_pool_gpu_a|me\n",
                "",
                0,
            ),
            ("", "", 0),
        ]
    )
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.reconcile_submission(
            conn,
            state_path=tmp_path / "state.json",
            spec=spec,
            dag=dag,
            submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
            pools=adaptive_pools(),
        )
    assert "adapter_reconcile_ambiguous" in _codes(excinfo.value)


def test_reconcile_proven_absent_requires_an_approval_id(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path)
    conn = FakeConnection(responses=[("", "", 0), ("", "", 0)])
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.reconcile_submission(
            conn,
            state_path=tmp_path / "state.json",
            spec=spec,
            dag=dag,
            submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
            pools=adaptive_pools(),
            operator_decision="proven_absent",
        )
    assert "adapter_release_approval_missing" in _codes(excinfo.value)


def test_reconcile_proven_absent_voids_the_record(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path)
    conn = FakeConnection(responses=[("", "", 0), ("", "", 0)])
    outcome = ad.reconcile_submission(
        conn,
        state_path=tmp_path / "state.json",
        spec=spec,
        dag=dag,
        submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
        pools=adaptive_pools(),
        operator_decision="proven_absent",
        approval_id="op-1",
    )
    assert outcome.kind == "proven_absent"
    state = load_state(tmp_path / "state.json")
    assert state.submissions[0].phase == "voided"


def test_reconcile_unknown_keeps_the_record_uncertain(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path)
    conn = FakeConnection(responses=[("", "", 0), ("", "", 0)])
    outcome = ad.reconcile_submission(
        conn,
        state_path=tmp_path / "state.json",
        spec=spec,
        dag=dag,
        submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
        pools=adaptive_pools(),
    )
    assert outcome.kind == "unknown"
    state = load_state(tmp_path / "state.json")
    assert state.submissions[0].phase == "uncertain"


def test_reconcile_never_submits_anything(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path)
    conn = FakeConnection(responses=[("", "", 0), ("", "", 0)])
    ad.reconcile_submission(
        conn,
        state_path=tmp_path / "state.json",
        spec=spec,
        dag=dag,
        submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
        pools=adaptive_pools(),
    )
    assert not any(command.startswith("sbatch ") for command in conn.calls)


def test_reconcile_refuses_an_unknown_submission_key(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path)
    conn = FakeConnection(responses=[("", "", 0), ("", "", 0)])
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.reconcile_submission(
            conn,
            state_path=tmp_path / "state.json",
            spec=spec,
            dag=dag,
            submission_key="nope",
            pools=adaptive_pools(),
        )
    assert "adapter_submission_missing" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# Scheduler snapshot
# ---------------------------------------------------------------------------


def _submitted_state(tmp_path, job_id="4242"):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    conn = FakeConnection(responses=[(f"Submitted batch job {job_id}\n", "", 0)])
    ad.submit_action(
        conn,
        state_path=tmp_path / "state.json",
        action=first_action(spec, dag),
        spec=spec,
        dag=dag,
        sequence=1,
        work_root=SYNTH_WORK_ROOT,
        approval_id="appr-1",
        hostname=SYNTH_HOSTNAME,
        now="2026-12-23T23:59:00",
    )
    return spec, dag, load_state(tmp_path / "state.json")


def _manifest_document(spec, task):
    return build_stage_manifest(
        spec=spec, task=task, partition="synth_pool_gpu_a",
        pool="synth_pool_gpu_a", gres="gpu:1",
    )


def test_snapshot_separates_own_and_external_jobs(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    conn = FakeConnection(
        responses=[
            ("4242|RUNNING|fs_job|synth_pool_gpu_a|me\n", "", 0),
            ("", "", 0),
        ]
    )
    snapshot = ad.build_scheduler_snapshot(
        conn, spec=spec, dag=dag, state=state, pools=adaptive_pools(), sequence=2,
        fetch_manifests=False,
    )
    assert [task.job_id for task in snapshot.tasks] == ["4242"]
    assert snapshot.limits.external_pool_running == {}


def test_snapshot_counts_external_jobs_per_pool(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    conn = FakeConnection(
        responses=[
            (
                "4242|RUNNING|fs_job|synth_pool_gpu_a|me\n"
                "9999|RUNNING|other|synth_pool_cpu_a|someone\n",
                "",
                0,
            ),
            ("", "", 0),
        ]
    )
    snapshot = ad.build_scheduler_snapshot(
        conn, spec=spec, dag=dag, state=state, pools=adaptive_pools(), sequence=2,
        fetch_manifests=False,
    )
    assert snapshot.limits.external_pool_running == {"synth_pool_cpu_a": 1}
    assert len(snapshot.tasks) == 1


def test_snapshot_looks_a_missing_job_up_in_sacct(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    conn = FakeConnection(
        responses=[("", "", 0), ("4242|fs_job|COMPLETED|synth_pool_gpu_a|0:0\n", "", 0)]
    )
    snapshot = ad.build_scheduler_snapshot(
        conn, spec=spec, dag=dag, state=state, pools=adaptive_pools(), sequence=2,
        fetch_manifests=False,
    )
    assert snapshot.tasks[0].status == "completed"
    assert snapshot.tasks[0].manifest_verified is False


def test_snapshot_refuses_a_job_in_neither_query(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    conn = FakeConnection(responses=[("", "", 0), ("", "", 0)])
    with pytest.raises(SpecRefused) as excinfo:
        ad.build_scheduler_snapshot(
            conn, spec=spec, dag=dag, state=state, pools=adaptive_pools(), sequence=2,
            fetch_manifests=False,
        )
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_snapshot_refuses_a_corrupt_squeue_answer(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    conn = FakeConnection(responses=[("4242|RUNNING|fs_job\n", "", 0)])
    with pytest.raises(SpecRefused):
        ad.build_scheduler_snapshot(
            conn, spec=spec, dag=dag, state=state, pools=adaptive_pools(), sequence=2,
            fetch_manifests=False,
        )


def test_snapshot_refuses_a_corrupt_sacct_answer(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    conn = FakeConnection(responses=[("", "", 0), ("4242|fs_job|COMPLETED\n", "", 0)])
    with pytest.raises(SpecRefused):
        ad.build_scheduler_snapshot(
            conn, spec=spec, dag=dag, state=state, pools=adaptive_pools(), sequence=2,
            fetch_manifests=False,
        )


def test_snapshot_refuses_an_unknown_sacct_state(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    conn = FakeConnection(
        responses=[("", "", 0), ("4242|fs_job|SOMETHING|synth_pool_gpu_a|0:0\n", "", 0)]
    )
    with pytest.raises(SpecRefused):
        ad.build_scheduler_snapshot(
            conn, spec=spec, dag=dag, state=state, pools=adaptive_pools(), sequence=2,
            fetch_manifests=False,
        )


def test_snapshot_verifies_a_completed_manifest(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    task = dag.task("sub-001/ses-01/seg")
    document = _manifest_document(spec, task)
    conn = FakeConnection(
        responses=[("", "", 0), ("4242|fs_job|COMPLETED|synth_pool_gpu_a|0:0\n", "", 0)]
    )
    conn.remote_files[task.manifest_path] = json.dumps(document)
    snapshot = ad.build_scheduler_snapshot(
        conn, spec=spec, dag=dag, state=state, pools=adaptive_pools(), sequence=2
    )
    assert snapshot.tasks[0].status == "completed"
    assert snapshot.tasks[0].manifest_verified is True


def test_snapshot_records_the_manifest_read_in_the_evidence(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    task = dag.task("sub-001/ses-01/seg")
    conn = FakeConnection(
        responses=[("", "", 0), ("4242|fs_job|COMPLETED|synth_pool_gpu_a|0:0\n", "", 0)]
    )
    conn.remote_files[task.manifest_path] = json.dumps(_manifest_document(spec, task))
    evidence: list = []
    ad.build_scheduler_snapshot(
        conn, spec=spec, dag=dag, state=state, pools=adaptive_pools(), sequence=2,
        evidence=evidence,
    )
    assert any(item.kind == "read_file" for item in evidence)
    assert any(item.operation == "read stage manifest" for item in evidence)


def test_snapshot_refuses_to_trust_a_tampered_manifest(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    task = dag.task("sub-001/ses-01/seg")
    document = _manifest_document(spec, task)
    document["t1_input_sha256"] = "0" * 64
    conn = FakeConnection(
        responses=[("", "", 0), ("4242|fs_job|COMPLETED|synth_pool_gpu_a|0:0\n", "", 0)]
    )
    conn.remote_files[task.manifest_path] = json.dumps(document)
    notes: list = []
    snapshot = ad.build_scheduler_snapshot(
        conn, spec=spec, dag=dag, state=state, pools=adaptive_pools(), sequence=2,
        notes=notes,
    )
    assert snapshot.tasks[0].manifest_verified is False
    assert notes


def test_snapshot_refuses_supplied_external_occupancy(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    conn = FakeConnection(responses=[("", "", 0), ("", "", 0)])
    with pytest.raises(SpecRefused):
        ad.build_scheduler_snapshot(
            conn,
            spec=spec,
            dag=dag,
            state=state,
            pools=adaptive_pools(),
            sequence=2,
            limits=LimitSnapshot(configured_global_cap=4, external_running=1),
            fetch_manifests=False,
        )


def test_snapshot_records_command_evidence(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    conn = FakeConnection(
        responses=[("4242|RUNNING|fs_job|synth_pool_gpu_a|me\n", "", 0), ("", "", 0)]
    )
    evidence: list = []
    ad.build_scheduler_snapshot(
        conn, spec=spec, dag=dag, state=state, pools=adaptive_pools(), sequence=2,
        fetch_manifests=False, evidence=evidence,
    )
    assert evidence
    assert all(len(item.stdout_sha256) == 64 for item in evidence)


def test_state_round_trips_through_the_adapter_helpers(tmp_path):
    spec, _dag, state = _submitted_state(tmp_path)
    assert isinstance(state, SchedulerState)
    assert state.spec_hash == spec.spec_hash


def test_submit_refuses_a_state_bound_to_another_spec(tmp_path):
    spec = adaptive_spec()
    other = adaptive_spec(sessions=adaptive_spec().sessions[:1])
    dag = adaptive_dag(spec)
    path = tmp_path / "state.json"
    save_state(path=path, state=fresh_state(other), expected_state_hash="")
    conn = FakeConnection(responses=[("Submitted batch job 1\n", "", 0)])
    with pytest.raises(SpecRefused) as excinfo:
        ad.submit_action(
            conn,
            state_path=path,
            action=first_action(spec, dag),
            spec=spec,
            dag=dag,
            sequence=1,
            work_root=SYNTH_WORK_ROOT,
            approval_id="appr-1",
            hostname=SYNTH_HOSTNAME,
        )
    assert "stale_state" in _codes(excinfo.value)


def test_submit_refuses_a_state_bound_to_another_configuration(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    path = tmp_path / "state.json"
    foreign = SchedulerState(
        schema_version=2,
        spec_hash=spec.spec_hash,
        config_hash="0" * 64,
        last_sequence=0,
        last_snapshot_hash="",
    )
    save_state(path=path, state=foreign, expected_state_hash="")
    conn = FakeConnection(responses=[("Submitted batch job 1\n", "", 0)])
    with pytest.raises(SpecRefused) as excinfo:
        ad.submit_action(
            conn,
            state_path=path,
            action=first_action(spec, dag),
            spec=spec,
            dag=dag,
            sequence=1,
            work_root=SYNTH_WORK_ROOT,
            approval_id="appr-1",
            hostname=SYNTH_HOSTNAME,
        )
    assert "stale_state" in _codes(excinfo.value)


def test_sacct_command_uses_the_job_id_when_one_is_known():
    command = ad._sacct_command(job_ids=["5150"], starttime="2026-12-23T23:59:00")
    assert "-j 5150" in command
    assert "-X" in command
    assert "-nP" in command
    assert "-S 2026-12-23T23:59:00" in command
    assert command.endswith(f"--format={ad.SACCT_FORMAT}")


def test_sacct_command_uses_the_name_when_no_job_id_is_known():
    command = ad._sacct_command(name="fs_seg_abc_attempt-01")
    assert "--name" in command
    assert " -j " not in command


def test_snapshot_queries_sacct_by_job_id(tmp_path):
    spec, dag, state = _submitted_state(tmp_path)
    conn = FakeConnection(
        responses=[("", "", 0), ("4242|fs_job|COMPLETED|synth_pool_gpu_a|0:0\n", "", 0)]
    )
    ad.build_scheduler_snapshot(
        conn, spec=spec, dag=dag, state=state, pools=adaptive_pools(), sequence=2,
        fetch_manifests=False,
    )
    sacct = next(command for command in conn.calls if command.startswith("sacct "))
    assert "-j 4242" in sacct


def test_reconcile_widens_the_window_past_the_plan_timestamp(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path, now="2026-12-23T23:59:00")
    job_name = _job_name(spec, dag)
    conn = FakeConnection(
        responses=[
            ("", "", 0),
            (f"4242|{job_name}|COMPLETED|synth_pool_gpu_a|0:0\n", "", 0),
        ]
    )
    outcome = ad.reconcile_submission(
        conn,
        state_path=tmp_path / "state.json",
        spec=spec,
        dag=dag,
        submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
        pools=adaptive_pools(),
    )
    assert outcome.plan_timestamp == "2026-12-23T23:59:00"
    assert outcome.sacct_starttime < outcome.plan_timestamp
    assert outcome.kind == "found"
    state = load_state(tmp_path / "state.json")
    assert state.submissions[0].phase == "submitted"


def test_reconcile_window_margin_is_configurable(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path, now="2026-12-23T23:59:00")
    conn = FakeConnection(responses=[("", "", 0), ("", "", 0)])
    outcome = ad.reconcile_submission(
        conn,
        state_path=tmp_path / "state.json",
        spec=spec,
        dag=dag,
        submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
        pools=adaptive_pools(),
        window_margin_hours=1,
    )
    assert outcome.sacct_starttime == "2026-12-23T22:59:00"


def test_reconcile_refuses_a_negative_window_margin(tmp_path):
    spec, dag, _state = _uncertain_state(tmp_path)
    conn = FakeConnection(responses=[("", "", 0), ("", "", 0)])
    with pytest.raises(ad.AdapterRefused) as excinfo:
        ad.reconcile_submission(
            conn,
            state_path=tmp_path / "state.json",
            spec=spec,
            dag=dag,
            submission_key="sub-001/ses-01/seg|" + SYNTH_ATTEMPT_ID,
            pools=adaptive_pools(),
            window_margin_hours=-1,
        )
    assert "adapter_reconcile_window_invalid" in _codes(excinfo.value)


def test_a_failing_plan_timestamp_write_voids_the_planned_record(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    conn = FakeConnection(responses=[("Submitted batch job 1\n", "", 0)])
    original = ad._write_submit_meta

    def failing(state_path, submission_key, planned_at):
        raise OSError("disk full")

    ad._write_submit_meta = failing
    try:
        with pytest.raises(OSError):
            ad.submit_action(
                conn,
                state_path=tmp_path / "state.json",
                action=first_action(spec, dag),
                spec=spec,
                dag=dag,
                sequence=1,
                work_root=SYNTH_WORK_ROOT,
                approval_id="appr-1",
                hostname=SYNTH_HOSTNAME,
                now="2026-12-23T23:59:00",
            )
    finally:
        ad._write_submit_meta = original
    state = load_state(tmp_path / "state.json")
    assert state.submissions[0].phase == "voided"
    assert not any(command.startswith("sbatch ") for command in conn.calls)
    lock_dir, _owner_file = _lock_paths(spec)
    assert any(command == f"rmdir -- {lock_dir}" for command in conn.calls)


# ---------------------------------------------------------------------------
# Remote SLURM log directory pre-creation (stage 2b-i review fix)
# ---------------------------------------------------------------------------


def _log_dir_and_rendered_paths(spec, dag, action):
    """``(task.log_dir, output_parent, error_parent)`` of one action's script."""

    task = next(
        item
        for item in dag.tasks
        if item.task_key == action.task_key
        and item.attempt.attempt_id == action.attempt_id
    )
    script = ad.render_action_script(spec=spec, action=action, task=task)
    output = next(
        line for line in script.splitlines() if line.startswith("#SBATCH --output=")
    )
    error = next(
        line for line in script.splitlines() if line.startswith("#SBATCH --error=")
    )
    return (
        task.log_dir,
        output.split("=", 1)[1].rsplit("/", 1)[0],
        error.split("=", 1)[1].rsplit("/", 1)[0],
    )


def test_rendered_output_and_error_parent_is_the_task_log_dir(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    action = first_action(spec, dag)
    log_dir, output_parent, error_parent = _log_dir_and_rendered_paths(
        spec, dag, action
    )
    assert output_parent == log_dir
    assert error_parent == log_dir


def test_submit_creates_the_remote_log_dir_before_sbatch(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    action = first_action(spec, dag)
    log_dir, _output_parent, _error_parent = _log_dir_and_rendered_paths(
        spec, dag, action
    )
    seen = {}

    def on_sbatch(conn, command):
        seen["log_dir_exists"] = log_dir in conn.dirs
        seen["sbatch_command"] = command

    conn = RecordingFakeConnection(
        with_write_api=False,
        on_sbatch=on_sbatch,
        responses=[("Submitted batch job 4242\n", "", 0)],
    )
    outcome = _submit(tmp_path, conn, spec=spec, dag=dag, action=action)
    assert outcome.phase == "submitted"
    assert seen["log_dir_exists"] is True
    mkdir_index = next(
        index
        for index, command in enumerate(conn.calls)
        if command == f"mkdir -p -- {log_dir}"
    )
    sbatch_index = next(
        index for index, command in enumerate(conn.calls) if command.startswith("sbatch ")
    )
    assert mkdir_index < sbatch_index


def test_submit_creates_the_log_dir_through_the_write_api(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    action = first_action(spec, dag)
    log_dir, _output_parent, _error_parent = _log_dir_and_rendered_paths(
        spec, dag, action
    )
    conn = RecordingFakeConnection(responses=[("Submitted batch job 4242\n", "", 0)])
    _submit(tmp_path, conn, spec=spec, dag=dag, action=action)
    assert log_dir in conn.dirs
    mkdir_index = next(
        index
        for index, command in enumerate(conn.calls)
        if command == f"mkdir -p -- {log_dir}"
    )
    sbatch_index = next(
        index for index, command in enumerate(conn.calls) if command.startswith("sbatch ")
    )
    assert mkdir_index < sbatch_index


def test_submit_voids_the_record_when_the_log_dir_cannot_be_created(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    action = first_action(spec, dag)
    log_dir, _output_parent, _error_parent = _log_dir_and_rendered_paths(
        spec, dag, action
    )
    conn = RecordingFakeConnection(
        with_write_api=False,
        fail_mkdir_substrings=[log_dir],
        responses=[("Submitted batch job 4242\n", "", 0)],
    )
    with pytest.raises(ad.AdapterRefused) as excinfo:
        _submit(tmp_path, conn, spec=spec, dag=dag, action=action)
    assert "adapter_command_failed" in _codes(excinfo.value)
    assert not any(command.startswith("sbatch ") for command in conn.calls)
    state = load_state(tmp_path / "state.json")
    assert state.submissions[0].phase == "voided"
    lock_dir, _owner_file = _lock_paths(spec)
    assert any(command == f"rmdir -- {lock_dir}" for command in conn.calls)


def test_a_failed_log_dir_allows_a_new_attempt(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    action = first_action(spec, dag)
    log_dir, _output_parent, _error_parent = _log_dir_and_rendered_paths(
        spec, dag, action
    )
    failing = RecordingFakeConnection(
        with_write_api=False,
        fail_mkdir_substrings=[log_dir],
        responses=[("Submitted batch job 4242\n", "", 0)],
    )
    with pytest.raises(ad.AdapterRefused):
        _submit(tmp_path, failing, spec=spec, dag=dag, action=action)

    dag2 = adaptive_dag(spec, attempt_id="attempt-02")
    retry = RecordingFakeConnection(responses=[("Submitted batch job 777\n", "", 0)])
    outcome = ad.submit_action(
        retry,
        state_path=tmp_path / "state.json",
        action=first_action(spec, dag2),
        spec=spec,
        dag=dag2,
        sequence=2,
        work_root=SYNTH_WORK_ROOT,
        approval_id="appr-2",
        hostname=SYNTH_HOSTNAME,
        now="2026-12-23T23:59:30",
    )
    assert outcome.job_id == "777"
    state = load_state(tmp_path / "state.json")
    phases = {record.submission_key: record.phase for record in state.submissions}
    assert phases["sub-001/ses-01/seg|attempt-01"] == "voided"
    assert phases["sub-001/ses-01/seg|attempt-02"] == "submitted"


def test_dry_run_creates_no_log_dir_and_makes_no_call(tmp_path):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    action = first_action(spec, dag)
    log_dir, _output_parent, _error_parent = _log_dir_and_rendered_paths(
        spec, dag, action
    )
    conn = RecordingFakeConnection()
    outcome = _submit(tmp_path, conn, spec=spec, dag=dag, action=action, dry_run=True)
    assert outcome.dry_run is True
    assert conn.calls == []
    assert conn.dirs == []
    assert log_dir not in conn.dirs
