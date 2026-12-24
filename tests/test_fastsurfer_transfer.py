"""Stage-2a tests for the FastSurfer download verification and staging cleanup.

Everything is synthetic: no real remote host and no real output directory.  One
test drives the **real** local ``rsync`` binary through a wrapper so the nested
layout is actually verified; every gate is asserted to leave **zero** ``rm``
behind.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import fastsurfer_qc as qc  # noqa: E402
from neuconn_app.utils import fastsurfer_transfer as tr  # noqa: E402
from neuconn_app.utils.fastsurfer_slurm import (  # noqa: E402
    build_stage_manifest,
    manifest_expected_fields,
)
from neuconn_app.utils.fastsurfer_state import SchedulerState  # noqa: E402
from neuconn_app.utils.fastsurfer_t1 import prep_work_dir  # noqa: E402
from tests.fastsurfer_adapter_fixtures import (  # noqa: E402
    SYNTH_ATTEMPT_ID,
    SYNTH_WORK_ROOT,
    FakeConnection,
    adaptive_dag,
    adaptive_sessions,
    adaptive_spec,
)

REMOTE_ROOT = "/srv/synthetic/project/derivatives/fastsurfer/attempt"
SESSION_ID = "sub-001/ses-01"

RSYNC_PRESENT = shutil.which("rsync") is not None


def _staging_target(spec) -> str:
    """The one removable staging shape: this spec's run staging directory."""

    return f"{SYNTH_WORK_ROOT}/fastsurfer/staging/{spec.spec_hash}"


def _t1prep_target(spec, session_id: str = SESSION_ID) -> str:
    """The one removable preparation shape: one session's prep directory."""

    return prep_work_dir(
        prep_bids_root=spec.remote.bids_root,
        subject=session_id.split("/")[0],
        session=session_id.split("/")[1],
    )


def _atomic_command(target: str, sentinel: str) -> str:
    """The exact atomic command the execute path must run and a dry run report."""

    return (
        f"test ! -e {shlex.quote(sentinel)} && rm -rf -- {shlex.quote(target)}"
    )


def _staging_sentinel(target: str) -> str:
    return f"{target}/lock"


def _prep_sentinel(target: str) -> str:
    return f"{target}/.prep.lock"


def _rm_calls(conn) -> list:
    """Every executed command that could remove a whole directory tree.

    The atomic cleanup command carries ``rm -rf --`` in its **second** half, so
    a substring match is required: a prefix match would silently accept a
    compound command that was really executed.
    """

    return [command for command in conn.calls if "rm -rf" in command]


def _codes(exc) -> set:
    return set(exc.codes)


def _setup(tmp_path, *, declared=("stats/aseg.stats",), qc_status="pass",
           act_ready=True):
    spec = adaptive_spec()
    dag = adaptive_dag(spec)
    task = dag.task("sub-001/ses-01/seg")
    document = build_stage_manifest(
        spec=spec, task=task, partition="synth_pool_gpu_a",
        pool="synth_pool_gpu_a", gres="gpu:1",
    )
    expected = manifest_expected_fields(document)
    local = tmp_path / "download"
    local.mkdir(parents=True, exist_ok=True)

    conn = FakeConnection()
    required = (
        qc.SEG_INTERMEDIATE_FILES if task.stage == "seg" else qc.HSVS_FINAL_FILES
    )
    for name in set(declared) | set(required):
        conn.remote_files[f"{REMOTE_ROOT}/{name}"] = f"content-of-{name}"

    report = (
        qc.evaluate_fastsurfer_qc(stage="final", present_files=[], surf_complete=True)
        if qc_status == "fail"
        else qc.evaluate_fastsurfer_qc(
            stage=task.stage, present_files=required, surf_complete=act_ready
        )
    )

    calls: list = []

    def runner(local_dest, remote_root, relative_names):
        calls.append((local_dest, remote_root, list(relative_names)))
        for name in relative_names:
            path = Path(local_dest) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(conn.remote_files[f"{remote_root}/{name}"], encoding="utf-8")
        return ("", "", 0)

    request = tr.DownloadRequest(
        spec=spec,
        task=task,
        attempt_id=SYNTH_ATTEMPT_ID,
        remote_root=REMOTE_ROOT,
        local_root=local,
        declared_files={name: "caller-supplied-and-ignored" for name in declared},
        manifest_expected=expected,
        qc_report=report,
        manifest_document=document,
        now="2026-12-23T00:00:00Z",
    )
    return {
        "connection": conn,
        "request": request,
        "spec": spec,
        "task": task,
        "document": document,
        "expected": expected,
        "local": local,
        "qc": report,
        "runner": runner,
        "calls": calls,
    }


def _download(setup, **overrides):
    request = setup["request"]
    if overrides:
        request = tr.DownloadRequest(
            **{
                **{
                    field: getattr(request, field)
                    for field in tr.DownloadRequest.__dataclass_fields__
                },
                **overrides,
            }
        )
    return tr.download_and_verify(setup["connection"], request, setup["runner"])


# ---------------------------------------------------------------------------
# Declared file names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["/abs/file", "../escape", "a/../../b", "back\\slash", "", "a//b", "./a"],
)
def test_download_refuses_an_unsafe_declared_name(tmp_path, name):
    setup = _setup(tmp_path)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup, declared_files={name: "x"})
    assert "adapter_declared_file_invalid" in _codes(excinfo.value)
    assert setup["connection"].calls == []


def test_download_refuses_a_symlinked_declared_component(tmp_path):
    setup = _setup(tmp_path)
    (setup["local"] / "stats").mkdir(parents=True, exist_ok=True)
    (setup["local"] / "stats" / "link").symlink_to(tmp_path)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup, declared_files={"stats/link/file": "x"})
    assert "adapter_declared_file_invalid" in _codes(excinfo.value)


def test_download_always_adds_the_stage_required_files(tmp_path):
    setup = _setup(tmp_path, declared=("stats/aseg.stats",))
    result = _download(setup)
    assert "stats/aseg.stats" in dict(result.files)
    assert result.added_required_files
    for name in result.added_required_files:
        assert name in qc.SEG_INTERMEDIATE_FILES or name in qc.HSVS_FINAL_FILES


def test_download_never_trusts_a_caller_supplied_hash(tmp_path):
    setup = _setup(tmp_path)
    result = _download(setup)
    import hashlib

    expected = hashlib.sha256(b"content-of-stats/aseg.stats").hexdigest()
    assert dict(result.files)["stats/aseg.stats"] == expected


# ---------------------------------------------------------------------------
# Manifest and QC gates
# ---------------------------------------------------------------------------


def test_download_requires_a_verified_manifest(tmp_path):
    setup = _setup(tmp_path)
    tampered = dict(setup["document"])
    tampered["t1_input_sha256"] = "0" * 64
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup, manifest_document=tampered)
    assert "adapter_manifest_unverified" in _codes(excinfo.value)
    assert setup["calls"] == []


def test_download_requires_a_manifest_at_all(tmp_path):
    setup = _setup(tmp_path)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup, manifest_document=None, manifest_path="")
    assert "adapter_manifest_unverified" in _codes(excinfo.value)


def test_download_fetches_the_manifest_when_none_is_supplied(tmp_path):
    setup = _setup(tmp_path)
    setup["connection"].remote_files[setup["task"].manifest_path] = json.dumps(
        setup["document"]
    )
    result = _download(
        setup, manifest_document=None, manifest_path=setup["task"].manifest_path
    )
    assert Path(result.verified_path).is_file()


def test_download_refuses_when_the_remote_manifest_is_absent(tmp_path):
    setup = _setup(tmp_path)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(
            setup, manifest_document=None, manifest_path=setup["task"].manifest_path
        )
    assert "adapter_manifest_unverified" in _codes(excinfo.value)


def test_download_refuses_a_failed_qc_report(tmp_path):
    setup = _setup(tmp_path, qc_status="fail")
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup)
    assert "adapter_qc_not_ready" in _codes(excinfo.value)
    assert setup["calls"] == []


def test_download_refuses_when_act_hsvs_is_not_ready(tmp_path):
    setup = _setup(tmp_path, act_ready=False)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup, require_act_hsvs_ready=True)
    assert "adapter_qc_not_ready" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# Remote provenance and local verification
# ---------------------------------------------------------------------------


def test_download_writes_the_remote_hash_manifest_beside_the_files(tmp_path):
    setup = _setup(tmp_path)
    result = _download(setup)
    remote_path = Path(result.remote_sha_path)
    assert remote_path.name == tr.REMOTE_SHA_FILENAME
    assert remote_path.parent == setup["local"]
    document = json.loads(remote_path.read_text(encoding="utf-8"))
    assert document["root"] == REMOTE_ROOT
    assert document["files"]["stats/aseg.stats"]


def test_download_marker_records_remote_and_local_maps(tmp_path):
    setup = _setup(tmp_path)
    result = _download(setup)
    marker = json.loads(Path(result.verified_path).read_text(encoding="utf-8"))
    assert marker["spec_hash"] == setup["spec"].spec_hash
    assert marker["attempt_id"] == SYNTH_ATTEMPT_ID
    assert marker["timestamp"] == "2026-12-23T00:00:00Z"
    assert marker["remote"]["stats/aseg.stats"] == marker["local"]["stats/aseg.stats"]
    assert marker["remote_manifest_sha256"] == result.remote_manifest_sha256
    assert marker["verification_hash"]


def test_download_refuses_a_local_hash_mismatch(tmp_path):
    setup = _setup(tmp_path)

    def corrupting_runner(local_dest, remote_root, relative_names):
        for name in relative_names:
            path = Path(local_dest) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("tampered", encoding="utf-8")
        return ("", "", 0)

    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(setup["connection"], setup["request"], corrupting_runner)
    assert "adapter_download_hash_mismatch" in _codes(excinfo.value)
    assert not (setup["local"] / tr.DOWNLOAD_VERIFIED_FILENAME).exists()


def test_download_refuses_a_no_op_runner(tmp_path):
    setup = _setup(tmp_path)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(
            setup["connection"], setup["request"], lambda d, r, n: ("", "", 0)
        )
    assert "adapter_download_hash_mismatch" in _codes(excinfo.value)


def test_download_refuses_a_failed_runner(tmp_path):
    setup = _setup(tmp_path)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(
            setup["connection"], setup["request"], lambda d, r, n: ("", "boom", 12)
        )
    assert "adapter_command_failed" in _codes(excinfo.value)


def test_download_refuses_a_missing_remote_digest(tmp_path):
    setup = _setup(tmp_path)
    setup["connection"].sha256_omit_paths = ["stats/aseg.stats"]
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup)
    assert "adapter_remote_sha256_missing" in _codes(excinfo.value)


def test_download_refuses_a_missing_remote_file_before_hashing(tmp_path):
    """A declared file that is absent is refused before ``sha256sum`` runs."""

    setup = _setup(tmp_path)
    setup["connection"].remote_files.pop(f"{REMOTE_ROOT}/stats/aseg.stats")
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup)
    assert "adapter_declared_file_invalid" in _codes(excinfo.value)
    assert setup["calls"] == []
    assert not any(
        command.startswith("sha256sum") for command in setup["connection"].calls
    )


def test_download_refuses_a_failed_remote_sha256sum(tmp_path):
    """A validated file whose ``sha256sum`` fails is still refused."""

    setup = _setup(tmp_path)

    class FailingShaConnection(FakeConnection):
        def execute(self, command, timeout=60):
            if command.startswith("sha256sum -- "):
                self.calls.append(command)
                self.timeouts.append(timeout)
                return ("", "sha256sum: simulated failure", 1)
            return super().execute(command, timeout)

    connection = FailingShaConnection()
    connection.remote_files.update(setup["connection"].remote_files)
    request = tr.DownloadRequest(
        **{
            field: getattr(setup["request"], field)
            for field in tr.DownloadRequest.__dataclass_fields__
        }
    )
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(connection, request, setup["runner"])
    assert "adapter_command_failed" in _codes(excinfo.value)
    assert setup["calls"] == []


def test_download_requires_a_runner(tmp_path):
    setup = _setup(tmp_path)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(setup["connection"], setup["request"], None)
    assert "adapter_download_runner_unavailable" in _codes(excinfo.value)


def test_download_dry_run_makes_no_connection_calls(tmp_path):
    setup = _setup(tmp_path)
    result = _download(setup, dry_run=True)
    assert setup["connection"].calls == []
    assert result.dry_run is True
    assert not (setup["local"] / tr.DOWNLOAD_VERIFIED_FILENAME).exists()


def test_download_never_touches_the_remote_side(tmp_path):
    setup = _setup(tmp_path)
    _download(setup)
    assert not any(
        command.startswith(("rm ", "mv ", "mkdir"))
        for command in setup["connection"].calls
    )


# ---------------------------------------------------------------------------
# rsync runner factory
# ---------------------------------------------------------------------------


def test_rsync_runner_refuses_without_host_and_user():
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.make_rsync_download_runner(None)
    assert "adapter_download_runner_unavailable" in _codes(excinfo.value)


def test_rsync_runner_reads_host_user_and_port_from_the_connection_config():
    class Config:
        host = "localhost"
        user = "someone"
        port = 2222

    class Conn:
        config = Config()

    captured: list = []
    runner = tr.make_rsync_download_runner(
        Conn(), runner_override=lambda argv: captured.append(list(argv)) or ("", "", 0)
    )
    runner("/local/dest", "/remote/root", ["mri/aseg.mgz"])
    argv = captured[0]
    assert "-R" in argv
    assert argv[argv.index("-e") + 1] == "ssh -p 2222 -o BatchMode=yes"
    assert "someone@localhost:/remote/root/./mri/aseg.mgz" in argv


def test_rsync_runner_defaults_the_port_to_22():
    captured: list = []
    runner = tr.make_rsync_download_runner(
        None,
        host="h",
        user="u",
        runner_override=lambda argv: captured.append(list(argv)) or ("", "", 0),
    )
    runner("/local", "/root", ["a"])
    assert captured[0][captured[0].index("-e") + 1] == "ssh -p 22 -o BatchMode=yes"


@pytest.mark.parametrize("port", ["not-a-port", 0, 70000, -1])
def test_rsync_runner_refuses_an_invalid_port(port):
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.make_rsync_download_runner(None, host="h", user="u", port=port)
    assert "adapter_download_runner_unavailable" in _codes(excinfo.value)


def test_rsync_runner_argv_is_a_list_without_a_shell(monkeypatch):
    import subprocess

    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    runner = tr.make_rsync_download_runner(None, host="hpc.example", user="someone")
    result = runner("/local/dest", "/remote/root", ["mri/aseg.mgz", "surf/lh.white"])
    assert result[2] == 0
    assert seen["kwargs"]["shell"] is False
    assert isinstance(seen["argv"], list)
    assert seen["argv"][-1] == "/local/dest"
    assert "someone@hpc.example:/remote/root/./surf/lh.white" in seen["argv"]


def test_rsync_runner_never_hardcodes_a_user():
    source = (
        REPO_ROOT / "neuconn_app" / "utils" / "fastsurfer_transfer.py"
    ).read_text(encoding="utf-8")
    assert "root@" not in source
    assert "clivewong" not in source


_LOCAL_RSYNC_WRAPPER = """#!/bin/bash
# Rewrites the remote argv of make_rsync_download_runner into a local rsync
# call: drops the "-e <value>" pair and strips the "user@host:" prefix.
args=()
skip=0
for a in "$@"; do
  if [ "$skip" -eq 1 ]; then skip=0; continue; fi
  case "$a" in
    -e) skip=1; continue ;;
    *:*/*) a="${a#*:}" ;;
  esac
  args+=("$a")
done
exec /usr/bin/rsync "${args[@]}"
"""


def test_rsync_binary_is_reported():
    assert RSYNC_PRESENT, "rsync is not installed; the local layout test cannot run"


def test_real_rsync_preserves_the_nested_layout(tmp_path):
    """Drive the real rsync binary through the factory (no SSH involved)."""

    assert RSYNC_PRESENT, "rsync is not installed; the local layout test cannot run"
    wrapper = tmp_path / "rsync-local"
    wrapper.write_text(_LOCAL_RSYNC_WRAPPER, encoding="utf-8")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)

    remote_root = tmp_path / "remote"
    for name in ("mri/aseg.mgz", "surf/lh.white", "stats/aseg.stats"):
        path = remote_root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"content-of-{name}", encoding="utf-8")

    dest = tmp_path / "local"
    dest.mkdir()

    runner = tr.make_rsync_download_runner(
        None, host="h", user="u", port=2222, rsync_binary=str(wrapper)
    )
    result = runner(str(dest), str(remote_root), ["mri/aseg.mgz", "surf/lh.white"])
    assert result[2] == 0, result

    assert (dest / "mri" / "aseg.mgz").read_text(encoding="utf-8") == (
        "content-of-mri/aseg.mgz"
    )
    assert (dest / "surf" / "lh.white").read_text(encoding="utf-8") == (
        "content-of-surf/lh.white"
    )
    # nothing was flattened into the destination root
    assert not (dest / "aseg.mgz").exists()
    assert not (dest / "lh.white").exists()


def test_rsync_argv_materialises_approved_internal_symlinks():
    """``--copy-links`` keeps the list argv, ``-R`` and the port guard intact."""

    captured: list = []
    runner = tr.make_rsync_download_runner(
        None,
        host="h",
        user="u",
        port=2222,
        runner_override=lambda argv: captured.append(list(argv)) or ("", "", 0),
    )
    runner("/local/dest", "/remote/root", ["stats/aseg+DKT.stats"])
    argv = captured[0]
    assert isinstance(argv, list)
    assert "--copy-links" in argv
    assert "-R" in argv
    assert argv[argv.index("-e") + 1] == "ssh -p 2222 -o BatchMode=yes"
    assert "u@h:/remote/root/./stats/aseg+DKT.stats" in argv
    assert argv[-1] == "/local/dest"
    assert argv.index("--") < argv.index(
        "u@h:/remote/root/./stats/aseg+DKT.stats"
    )


# ---------------------------------------------------------------------------
# Real FastSurfer 2.6.1 symlink layout (stats/aseg+DKT.stats)
# ---------------------------------------------------------------------------
#
# FastSurfer 2.6.1 writes ``stats/aseg+DKT.stats`` as a **relative symlink**
# to ``aseg+DKT.VINN.stats`` inside the subject root.  The tests below drive the
# production code against a **real** local directory tree (real symlinks, real
# coreutils) through a fake HPC connection, and the accepted case additionally
# drives the **real** ``rsync`` binary through the factory.

_REAL_BINARIES = ("find", "realpath", "sha256sum", "test")


class _RealRemoteConnection:
    """A fake HPC whose remote file system is a **real** local directory tree.

    Every command the module issues is answered by the real coreutils binaries
    after the remote prefix has been rewritten to the local tree, and every
    path in the output is rewritten back.  ``find -type l``, ``realpath``,
    ``test -f`` and ``sha256sum`` through a link therefore carry the real POSIX
    semantics -- no symlink behaviour is simulated.
    """

    def __init__(self, root: Path, *, prefix: str) -> None:
        self.root = Path(root).resolve()
        self.prefix = str(prefix).rstrip("/")
        self.calls: list = []
        self.reads: list = []

    def _to_local(self, token: str) -> str:
        if token == self.prefix or token.startswith(self.prefix + "/"):
            return str(self.root / token[len(self.prefix) :].lstrip("/"))
        return token

    def _to_remote(self, text: str) -> str:
        return str(text).replace(str(self.root), self.prefix)

    def execute(self, command: str, timeout: int = 60):
        self.calls.append(command)
        parts = shlex.split(command.strip())
        if parts and parts[0] in _REAL_BINARIES:
            parts[0] = shutil.which(parts[0]) or parts[0]
        parts = [self._to_local(token) for token in parts]
        completed = subprocess.run(  # noqa: S603 - list argv, shell=False
            parts, shell=False, capture_output=True, text=True
        )
        return (
            self._to_remote(completed.stdout),
            self._to_remote(completed.stderr),
            completed.returncode,
        )

    def read_file(self, remote_path: str) -> str:
        self.reads.append(remote_path)
        return Path(self._to_local(remote_path)).read_text(encoding="utf-8")


_REAL_RSYNC_WRAPPER = """#!/bin/bash
# Rewrites the remote argv of make_rsync_download_runner into a local rsync
# call against the real temporary "remote" tree of the test.
REMOTE_ROOT='__REMOTE_ROOT__'
LOCAL_ROOT='__LOCAL_ROOT__'
args=()
skip=0
for a in "$@"; do
  if [ "$skip" -eq 1 ]; then skip=0; continue; fi
  case "$a" in
    -e) skip=1; continue ;;
    u@h:*) a="${a#u@h:}" ;;
  esac
  a="${a/#$REMOTE_ROOT/$LOCAL_ROOT}"
  args+=("$a")
done
exec __RSYNC__ "${args[@]}"
"""


def _real_symlink_setup(
    tmp_path,
    *,
    link_target: str = "aseg+DKT.VINN.stats",
    create_target: bool = True,
    target_is_directory: bool = False,
    target_outside_root: bool = False,
):
    """Build a real subject tree whose ``stats/aseg+DKT.stats`` is a symlink."""

    spec = adaptive_spec(sessions=adaptive_sessions(("sub-901",)))
    dag = adaptive_dag(spec)
    task = dag.task("sub-901/ses-01/seg")
    document = build_stage_manifest(
        spec=spec, task=task, partition="synth_pool_gpu_a",
        pool="synth_pool_gpu_a", gres="gpu:1",
    )
    expected = manifest_expected_fields(document)

    remote_dir = tmp_path / "remote"
    required = qc.SEG_INTERMEDIATE_FILES
    alias = "stats/aseg+DKT.stats"
    for name in required:
        if name == alias:
            continue
        path = remote_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"content-of-{name}", encoding="utf-8")

    stats_dir = remote_dir / "stats"
    stats_dir.mkdir(parents=True, exist_ok=True)
    alias_path = stats_dir / "aseg+DKT.stats"
    if target_outside_root:
        outside = tmp_path / "outside"
        outside.mkdir(parents=True, exist_ok=True)
        target_path = outside / "aseg+DKT.VINN.stats"
        target_path.write_text("external content", encoding="utf-8")
        alias_path.symlink_to(os.path.relpath(target_path, stats_dir))
    elif target_is_directory:
        target_path = stats_dir / "aseg+DKT.VINN.stats"
        target_path.mkdir(parents=True, exist_ok=True)
        alias_path.symlink_to(link_target)
    else:
        if create_target:
            target_path = (stats_dir / link_target).resolve()
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text("vinn content", encoding="utf-8")
        alias_path.symlink_to(link_target)

    connection = _RealRemoteConnection(remote_dir, prefix=REMOTE_ROOT)
    local = tmp_path / "download"
    local.mkdir(parents=True, exist_ok=True)
    report = qc.evaluate_fastsurfer_qc(
        stage=task.stage, present_files=required, surf_complete=False
    )
    request = tr.DownloadRequest(
        spec=spec,
        task=task,
        attempt_id=SYNTH_ATTEMPT_ID,
        remote_root=REMOTE_ROOT,
        local_root=local,
        declared_files={name: "" for name in required},
        manifest_expected=expected,
        qc_report=report,
        manifest_document=document,
        now="2026-12-23T00:00:00Z",
        include_stage_logs=False,
    )
    return {
        "connection": connection,
        "request": request,
        "task": task,
        "local": local,
        "remote_dir": remote_dir,
        "alias": alias,
    }


def _real_rsync_runner(tmp_path, remote_dir):
    wrapper = tmp_path / "rsync-real"
    wrapper.write_text(
        _REAL_RSYNC_WRAPPER.replace("__REMOTE_ROOT__", REMOTE_ROOT)
        .replace("__LOCAL_ROOT__", str(Path(remote_dir).resolve()))
        .replace("__RSYNC__", shutil.which("rsync") or "/usr/bin/rsync"),
        encoding="utf-8",
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    return tr.make_rsync_download_runner(
        None, host="h", user="u", port=2222, rsync_binary=str(wrapper)
    )


@pytest.mark.parametrize(
    "link_target", ["aseg+DKT.VINN.stats", "../aseg+DKT.VINN.stats"]
)
def test_download_accepts_and_materialises_the_real_stats_symlink(tmp_path, link_target):
    """The real 2.6.1 layout downloads, and the alias lands as a regular file."""

    assert RSYNC_PRESENT, "rsync is not installed; the materialisation test cannot run"
    setup = _real_symlink_setup(tmp_path, link_target=link_target)
    runner = _real_rsync_runner(tmp_path, setup["remote_dir"])

    result = tr.download_and_verify(setup["connection"], setup["request"], runner)

    alias_local = setup["local"] / "stats" / "aseg+DKT.stats"
    assert alias_local.is_file()
    assert not alias_local.is_symlink()
    assert alias_local.read_text(encoding="utf-8") == "vinn content"

    expected = hashlib.sha256(b"vinn content").hexdigest()
    files = dict(result.files)
    assert files[setup["alias"]] == expected
    marker = json.loads(Path(result.verified_path).read_text(encoding="utf-8"))
    assert marker["remote"][setup["alias"]] == expected
    assert marker["local"][setup["alias"]] == expected
    # the declared-name map is preserved: the target file itself is not declared
    assert setup["alias"] in files


def test_download_refuses_a_symlink_that_escapes_the_remote_root(tmp_path):
    setup = _real_symlink_setup(tmp_path, target_outside_root=True)
    calls: list = []

    def runner(local_dest, remote_root, relative_names):
        calls.append((local_dest, remote_root, list(relative_names)))
        return ("", "", 0)

    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(setup["connection"], setup["request"], runner)
    assert "adapter_realpath_mismatch" in _codes(excinfo.value)
    assert calls == []
    assert not any(
        command.startswith("sha256sum") for command in setup["connection"].calls
    )


def test_download_refuses_a_broken_declared_symlink(tmp_path):
    setup = _real_symlink_setup(tmp_path, create_target=False)
    calls: list = []

    def runner(local_dest, remote_root, relative_names):
        calls.append((local_dest, remote_root, list(relative_names)))
        return ("", "", 0)

    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(setup["connection"], setup["request"], runner)
    assert "adapter_declared_file_invalid" in _codes(excinfo.value)
    assert calls == []
    assert not any(
        command.startswith("sha256sum") for command in setup["connection"].calls
    )


def test_download_refuses_a_declared_symlink_to_a_directory(tmp_path):
    setup = _real_symlink_setup(tmp_path, target_is_directory=True)
    calls: list = []

    def runner(local_dest, remote_root, relative_names):
        calls.append((local_dest, remote_root, list(relative_names)))
        return ("", "", 0)

    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(setup["connection"], setup["request"], runner)
    assert "adapter_declared_file_invalid" in _codes(excinfo.value)
    assert calls == []


def test_download_refuses_a_local_symlink_after_the_transfer(tmp_path):
    """A downloaded alias that is still a symlink is never accepted."""

    setup = _real_symlink_setup(tmp_path)

    def link_runner(local_dest, remote_root, relative_names):
        dest = Path(local_dest)
        dest.mkdir(parents=True, exist_ok=True)
        for name in relative_names:
            source = setup["remote_dir"] / name
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() or target.is_symlink():
                target.unlink()
            target.symlink_to(source)
        return ("", "", 0)

    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(setup["connection"], setup["request"], link_runner)
    assert "adapter_declared_file_invalid" in _codes(excinfo.value)
    assert not (setup["local"] / tr.DOWNLOAD_VERIFIED_FILENAME).exists()


# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------


_DEFAULT_STATE = object()


def _idle_state(spec=None):
    spec = spec if spec is not None else adaptive_spec()
    return SchedulerState(
        schema_version=2,
        spec_hash=spec.spec_hash,
        config_hash="x",
        last_sequence=1,
        last_snapshot_hash="",
        submissions=(),
        tasks=(),
    )


def _cleanup_setup(tmp_path, *, target=None, cleanup_id="run-01",
                   state=_DEFAULT_STATE, session_id=SESSION_ID):
    setup = _setup(tmp_path)
    result = tr.download_and_verify(setup["connection"], setup["request"], setup["runner"])
    setup["verified_path"] = Path(result.verified_path)
    setup["marker"] = tmp_path / "REMOTE_WORK.json"
    if state is _DEFAULT_STATE:
        state = _idle_state(setup["spec"])
    if target is None:
        target = _staging_target(setup["spec"])
    request = tr.CleanupRequest(
        spec=setup["spec"],
        work_root=SYNTH_WORK_ROOT,
        target=target,
        cleanup_id=cleanup_id,
        attempt_id=SYNTH_ATTEMPT_ID,
        session_id=session_id,
        download_verified_path=setup["verified_path"],
        local_marker_path=setup["marker"],
        token=f"CLEANUP {cleanup_id}",
        approval_id="cleanup-1",
        state=state,
        now="2026-12-23T01:00:00Z",
    )
    setup["cleanup_request"] = request
    setup["target"] = target
    return setup


def _cleanup(setup, conn, **overrides):
    request = setup["cleanup_request"]
    if overrides:
        request = tr.CleanupRequest(
            **{
                **{
                    field: getattr(request, field)
                    for field in tr.CleanupRequest.__dataclass_fields__
                },
                **overrides,
            }
        )
    return tr.cleanup_staging(conn, request)


def test_cleanup_marks_cleaned_after_a_successful_command(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    result = _cleanup(setup, conn)
    assert result.marker_status == "CLEANED"
    assert conn.removed == [setup["target"]]
    marker = json.loads(setup["marker"].read_text(encoding="utf-8"))
    assert marker["status"] == "CLEANED"


def test_cleanup_command_is_a_single_confined_path(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    result = _cleanup(setup, conn)
    assert result.command == _atomic_command(
        setup["target"], _staging_sentinel(setup["target"])
    )
    assert result.command.endswith(f"rm -rf -- {setup['target']}")
    assert len(conn.removed) == 1


def test_cleanup_refuses_a_staging_lock_present_with_zero_rm(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    conn.dirs.append(f"{setup['target']}/lock")
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_lock_present" in _codes(excinfo.value)
    assert excinfo.value.refusals[0].details["probe_path"] == (
        f"{setup['target']}/lock"
    )
    assert conn.removed == []
    assert _rm_calls(conn) == []
    assert not setup["marker"].exists()


def test_cleanup_dry_run_succeeds_even_when_a_lock_is_present_remotely(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    conn.dirs.append(f"{setup['target']}/lock")
    result = _cleanup(setup, conn, dry_run=True)
    assert result.command == _atomic_command(
        setup["target"], _staging_sentinel(setup["target"])
    )
    assert result.dry_run is True
    assert conn.calls == []
    assert conn.removed == []
    assert not setup["marker"].exists()


def test_cleanup_probes_for_the_staging_lock_before_rm(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    result = _cleanup(setup, conn)
    probe = f"test ! -e {setup['target']}/lock"
    atomic = _atomic_command(setup["target"], _staging_sentinel(setup["target"]))
    assert probe in conn.calls
    assert atomic in conn.calls
    assert conn.calls.index(probe) < conn.calls.index(atomic)
    # the removal is never issued as a bare command of its own
    assert f"rm -rf -- {setup['target']}" not in conn.calls
    assert result.marker_status == "CLEANED"
    assert conn.removed == [setup["target"]]
    marker = json.loads(setup["marker"].read_text(encoding="utf-8"))
    assert marker["status"] == "CLEANED"


def test_cleanup_refuses_when_the_lock_probe_fails(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    conn.test_probe_failure = True
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_lock_present" in _codes(excinfo.value)
    assert excinfo.value.refusals[0].details["stderr_present"] is True
    assert conn.removed == []
    assert _rm_calls(conn) == []
    assert not setup["marker"].exists()


def test_cleanup_refuses_when_the_lock_probe_transport_fails(tmp_path):
    setup = _cleanup_setup(tmp_path)

    class ProbeFailingConnection(FakeConnection):
        def execute(self, command, timeout=60):
            if command.startswith("test ! -e ") and "&&" not in command:
                self.calls.append(command)
                raise OSError("simulated transport failure")
            return super().execute(command, timeout)

    conn = ProbeFailingConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_lock_present" in _codes(excinfo.value)
    assert excinfo.value.refusals[0].details["stderr_present"] is False
    assert conn.removed == []
    assert _rm_calls(conn) == []
    assert not setup["marker"].exists()


def test_cleanup_refuses_a_wrong_token(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn, token="CLEANUP")
    assert "adapter_cleanup_token_invalid" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_missing_approval_id(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn, approval_id="")
    assert "adapter_cleanup_approval_missing" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_without_a_verified_document(tmp_path):
    setup = _cleanup_setup(tmp_path)
    setup["verified_path"].unlink()
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_download_verified_missing" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_tampered_verified_document(tmp_path):
    setup = _cleanup_setup(tmp_path)
    document = json.loads(setup["verified_path"].read_text(encoding="utf-8"))
    document["local"]["stats/aseg.stats"] = "0" * 64
    setup["verified_path"].write_text(json.dumps(document), encoding="utf-8")
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_foreign_spec_hash(tmp_path):
    setup = _cleanup_setup(tmp_path)
    document = json.loads(setup["verified_path"].read_text(encoding="utf-8"))
    document["spec_hash"] = "0" * 64
    from neuconn_app.utils.fastsurfer_spec import hash_payload

    payload = {k: v for k, v in document.items() if k != "verification_hash"}
    document["verification_hash"] = hash_payload(payload)
    setup["verified_path"].write_text(json.dumps(document), encoding="utf-8")
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_missing_remote_map(tmp_path):
    setup = _cleanup_setup(tmp_path)
    (setup["local"] / tr.REMOTE_SHA_FILENAME).unlink()
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_corrupt_remote_map(tmp_path):
    setup = _cleanup_setup(tmp_path)
    (setup["local"] / tr.REMOTE_SHA_FILENAME).write_text("{not json", encoding="utf-8")
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_changed_remote_map(tmp_path):
    setup = _cleanup_setup(tmp_path)
    remote = setup["local"] / tr.REMOTE_SHA_FILENAME
    document = json.loads(remote.read_text(encoding="utf-8"))
    document["files"]["stats/aseg.stats"] = "0" * 64
    remote.write_text(json.dumps(document), encoding="utf-8")
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_locally_changed_file(tmp_path):
    setup = _cleanup_setup(tmp_path)
    (setup["local"] / "stats" / "aseg.stats").write_text("changed", encoding="utf-8")
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_target_outside_the_staging_prefixes(tmp_path):
    setup = _cleanup_setup(tmp_path, target=f"{SYNTH_WORK_ROOT}/elsewhere/run")
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_target_refused" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_the_prefix_itself(tmp_path):
    setup = _cleanup_setup(tmp_path, target=f"{SYNTH_WORK_ROOT}/fastsurfer/staging")
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_target_refused" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_shared_subjects_root(tmp_path):
    setup = _cleanup_setup(
        tmp_path, target=f"{SYNTH_WORK_ROOT}/fastsurfer/staging/subjects/run"
    )
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_path_refused" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_the_production_output_root(tmp_path):
    setup = _cleanup_setup(tmp_path)
    output_root = setup["spec"].remote.output_root
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(
            setup,
            conn,
            work_root=output_root,
            target=f"{output_root}/fastsurfer/staging/run",
        )
    assert "adapter_cleanup_path_refused" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_symlinked_target_escape(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    conn.symlinks[setup["target"]] = "/srv/somewhere/else"
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_realpath_mismatch" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_accepts_a_symlinked_base_prefix(tmp_path):
    spec = adaptive_spec()
    target = f"/home/user/work/fastsurfer/staging/{spec.spec_hash}"
    setup = _cleanup_setup(tmp_path, target=target)
    conn = FakeConnection()
    conn.symlink_prefixes = {"/home/user": "/mnt/home/user"}
    result = _cleanup(setup, conn, work_root="/home/user/work")
    assert result.marker_status == "CLEANED"
    assert conn.removed == [target]


def test_cleanup_leaves_the_marker_when_the_command_fails(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    conn.rm_failure = True
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_command_failed" in _codes(excinfo.value)
    assert not setup["marker"].exists()


def test_cleanup_dry_run_makes_no_connection_calls(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    result = _cleanup(setup, conn, dry_run=True)
    assert conn.calls == []
    assert result.dry_run is True
    assert not setup["marker"].exists()


def test_cleanup_accepts_a_t1prep_target(tmp_path):
    spec = adaptive_spec()
    target = _t1prep_target(spec)
    setup = _cleanup_setup(tmp_path, target=target)
    conn = FakeConnection()
    result = _cleanup(setup, conn)
    assert result.marker_status == "CLEANED"
    assert conn.removed == [target]
    probe = f"test ! -e {target}/.prep.lock"
    atomic = _atomic_command(target, _prep_sentinel(target))
    assert probe in conn.calls
    assert atomic in conn.calls
    assert conn.calls.index(probe) < conn.calls.index(atomic)


def test_cleanup_refuses_a_t1prep_target_while_prep_lock_present(tmp_path):
    spec = adaptive_spec()
    target = _t1prep_target(spec)
    setup = _cleanup_setup(tmp_path, target=target)
    conn = FakeConnection()
    conn.dirs.append(f"{target}/.prep.lock")
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_lock_present" in _codes(excinfo.value)
    assert excinfo.value.refusals[0].details["probe_path"] == (
        f"{target}/.prep.lock"
    )
    assert conn.removed == []
    assert _rm_calls(conn) == []
    assert not setup["marker"].exists()


def test_cleanup_request_state_is_required_with_no_default():
    from dataclasses import MISSING
    from dataclasses import fields

    field = next(f for f in fields(tr.CleanupRequest) if f.name == "state")
    assert field.default is MISSING
    assert field.default_factory is MISSING


def test_cleanup_refuses_a_missing_cleanup_request_state(tmp_path):
    setup = _cleanup_setup(tmp_path)
    params = {
        field: getattr(setup["cleanup_request"], field)
        for field in tr.CleanupRequest.__dataclass_fields__
    }
    params.pop("state")
    with pytest.raises(TypeError):
        tr.CleanupRequest(**params)


def test_cleanup_refuses_a_none_state_with_zero_rm(tmp_path):
    setup = _cleanup_setup(tmp_path, state=None)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_state_missing" in _codes(excinfo.value)
    assert conn.removed == []
    assert _rm_calls(conn) == []


def test_cleanup_refuses_a_session_with_an_active_submission(tmp_path):
    state = SchedulerState(
        schema_version=2,
        spec_hash=adaptive_spec().spec_hash,
        config_hash="x",
        last_sequence=1,
        last_snapshot_hash="",
        submissions=(),
        tasks=(),
    )
    from neuconn_app.utils.fastsurfer_state import SubmissionRecord

    state = state.with_submission(
        SubmissionRecord(
            submission_key="sub-001/ses-01/seg|attempt-01",
            task_key="sub-001/ses-01/seg",
            attempt_id="attempt-01",
            stage="seg",
            pool="synth_pool_gpu_a",
            partition="synth_pool_gpu_a",
            action_key="a",
            sequence=1,
            phase="submitted",
            job_id="4242",
        )
    )
    setup = _cleanup_setup(tmp_path, state=state)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_session_active" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_session_with_a_running_task(tmp_path):
    from neuconn_app.utils.fastsurfer_state import TaskRecord

    state = SchedulerState(
        schema_version=2,
        spec_hash=adaptive_spec().spec_hash,
        config_hash="x",
        last_sequence=1,
        last_snapshot_hash="",
        tasks=(
            TaskRecord(
                task_key="sub-001/ses-01/surf",
                attempt_id="attempt-01",
                stage="surf",
                status="running",
            ),
        ),
    )
    setup = _cleanup_setup(tmp_path, state=state)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_session_active" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_allows_a_session_with_only_terminal_records(tmp_path):
    from neuconn_app.utils.fastsurfer_state import TaskRecord

    state = SchedulerState(
        schema_version=2,
        spec_hash=adaptive_spec().spec_hash,
        config_hash="x",
        last_sequence=1,
        last_snapshot_hash="",
        tasks=(
            TaskRecord(
                task_key="sub-001/ses-01/seg",
                attempt_id="attempt-01",
                stage="seg",
                status="completed",
            ),
        ),
    )
    setup = _cleanup_setup(tmp_path, state=state)
    conn = FakeConnection()
    result = _cleanup(setup, conn)
    assert result.marker_status == "CLEANED"


def test_cleanup_work_refuses_a_legacy_output_root_target(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_work(
            conn,
            tr.CleanupRequest(
                **{
                    **{
                        field: getattr(setup["cleanup_request"], field)
                        for field in tr.CleanupRequest.__dataclass_fields__
                    },
                    "target": setup["spec"].remote.output_root + "/attempt",
                }
            ),
        )
    assert "adapter_cleanup_target_refused" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_work_delegates_a_staging_target(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    result = tr.cleanup_work(conn, setup["cleanup_request"])
    assert result.marker_status == "CLEANED"


# ---------------------------------------------------------------------------
# Strict session-id validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "session_id",
    ["", "ses-01", "034", "sub-999/ses-01", "sub-001/ses-01 ", " sub-001/ses-01",
     "sub-001", "sub-001//ses-01", None, 34],
)
def test_cleanup_refuses_a_non_canonical_session_id(tmp_path, session_id):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn, session_id=session_id)
    assert "adapter_cleanup_session_invalid" in _codes(excinfo.value)
    assert conn.removed == []
    assert not any(command.startswith("rm") for command in conn.calls)


def test_cleanup_refuses_an_invalid_session_id_even_with_active_jobs(tmp_path):
    """The fail-open hole: a prefix matching nothing must never look idle."""

    from neuconn_app.utils.fastsurfer_state import SubmissionRecord

    spec = adaptive_spec()
    state = SchedulerState(
        schema_version=2,
        spec_hash=spec.spec_hash,
        config_hash="x",
        last_sequence=1,
        last_snapshot_hash="",
        submissions=(
            SubmissionRecord(
                submission_key="sub-001/ses-01/seg|attempt-01",
                task_key="sub-001/ses-01/seg",
                attempt_id="attempt-01",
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
    setup = _cleanup_setup(tmp_path, state=state)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn, session_id="")
    assert "adapter_cleanup_session_invalid" in _codes(excinfo.value)
    assert conn.removed == []
    assert not any(command.startswith("rm") for command in conn.calls)


def test_cleanup_refuses_a_state_bound_to_another_spec(tmp_path):
    foreign = SchedulerState(
        schema_version=2,
        spec_hash="0" * 64,
        config_hash="x",
        last_sequence=1,
        last_snapshot_hash="",
    )
    setup = _cleanup_setup(tmp_path, state=foreign)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_state_spec_mismatch" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_an_empty_state_spec_hash(tmp_path):
    empty = SchedulerState(
        schema_version=2,
        spec_hash="",
        config_hash="x",
        last_sequence=1,
        last_snapshot_hash="",
    )
    setup = _cleanup_setup(tmp_path, state=empty)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_state_spec_mismatch" in _codes(excinfo.value)
    assert conn.removed == []


# ---------------------------------------------------------------------------
# Marker cross-checks
# ---------------------------------------------------------------------------


def _rewrite_marker(setup, mutate):
    from neuconn_app.utils.fastsurfer_spec import hash_payload

    path = setup["verified_path"]
    document = json.loads(path.read_text(encoding="utf-8"))
    mutate(document)
    payload = {k: v for k, v in document.items() if k != "verification_hash"}
    document["verification_hash"] = hash_payload(payload)
    path.write_text(json.dumps(document), encoding="utf-8")


@pytest.mark.parametrize(
    "field,value",
    [
        ("attempt_id", "attempt-99"),
        ("session_hash", "0" * 64),
        ("task_key", "sub-002/ses-01/seg"),
        ("verification_hash", "0" * 64),
    ],
)
def test_cleanup_refuses_a_tampered_marker_field_even_with_a_rehashed_marker(
    tmp_path, field, value
):
    setup = _cleanup_setup(tmp_path)

    def mutate(document):
        document[field] = value

    if field == "verification_hash":
        path = setup["verified_path"]
        document = json.loads(path.read_text(encoding="utf-8"))
        document[field] = value
        path.write_text(json.dumps(document), encoding="utf-8")
    else:
        _rewrite_marker(setup, mutate)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_marker_with_an_added_field(tmp_path):
    setup = _cleanup_setup(tmp_path)
    _rewrite_marker(setup, lambda document: document.update({"extra": "x"}))
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_marker_with_a_dropped_field(tmp_path):
    setup = _cleanup_setup(tmp_path)
    _rewrite_marker(setup, lambda document: document.pop("session_hash"))
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_non_hex_remote_map_value(tmp_path):
    setup = _cleanup_setup(tmp_path)
    _rewrite_marker(
        setup,
        lambda document: document["remote"].update({"stats/aseg.stats": "not-a-sha"}),
    )
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_marker_remote_map_that_no_longer_matches_the_document(
    tmp_path,
):
    setup = _cleanup_setup(tmp_path)
    _rewrite_marker(
        setup,
        lambda document: document["remote"].update({"stats/aseg.stats": "0" * 64}),
    )
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert conn.removed == []


# ---------------------------------------------------------------------------
# Granular target shapes
# ---------------------------------------------------------------------------


def test_cleanup_refuses_another_specs_staging_directory(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(
            setup,
            conn,
            target=f"{SYNTH_WORK_ROOT}/fastsurfer/staging/{'0' * 64}",
        )
    assert "adapter_cleanup_target_refused" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_nested_staging_path(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn, target=f"{setup['target']}/lock")
    assert "adapter_cleanup_target_refused" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_shared_staging_target_while_another_session_is_active(
    tmp_path,
):
    from neuconn_app.utils.fastsurfer_state import SubmissionRecord

    spec = adaptive_spec()
    state = SchedulerState(
        schema_version=2,
        spec_hash=spec.spec_hash,
        config_hash="x",
        last_sequence=1,
        last_snapshot_hash="",
        submissions=(
            SubmissionRecord(
                submission_key="sub-002/ses-01/seg|attempt-01",
                task_key="sub-002/ses-01/seg",
                attempt_id="attempt-01",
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
    setup = _cleanup_setup(tmp_path, state=state)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_session_active" in _codes(excinfo.value)
    assert conn.removed == []
    assert _rm_calls(conn) == []


def test_cleanup_refuses_a_shared_staging_target_while_another_session_has_a_running_task(
    tmp_path,
):
    from neuconn_app.utils.fastsurfer_state import TaskRecord

    spec = adaptive_spec()
    state = SchedulerState(
        schema_version=2,
        spec_hash=spec.spec_hash,
        config_hash="x",
        last_sequence=1,
        last_snapshot_hash="",
        tasks=(
            TaskRecord(
                task_key="sub-002/ses-01/surf",
                attempt_id="attempt-01",
                stage="surf",
                status="running",
            ),
        ),
    )
    setup = _cleanup_setup(tmp_path, state=state)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_session_active" in _codes(excinfo.value)
    assert conn.removed == []


@pytest.mark.parametrize(
    "shape",
    ["inventory", "bids", "subject", "other_session", "deeper", "short_hash"],
)
def test_cleanup_refuses_a_non_per_session_t1prep_target(tmp_path, shape):
    from neuconn_app.utils.fastsurfer_t1 import PREP_DIR_NAME

    spec = adaptive_spec()
    root = f"{SYNTH_WORK_ROOT}/fastsurfer/t1prep"
    digest = spec.remote.bids_root.split("/")[-2]
    bids = f"{root}/{digest}/bids"
    targets = {
        "inventory": f"{root}/{digest}",
        "bids": bids,
        "subject": f"{bids}/sub-001",
        "other_session": f"{bids}/sub-002/ses-01/anat/{PREP_DIR_NAME}",
        "deeper": f"{bids}/sub-001/ses-01/anat/{PREP_DIR_NAME}/inner",
        "short_hash": f"{root}/abc/bids/sub-001/ses-01/anat/{PREP_DIR_NAME}",
    }
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn, target=targets[shape])
    assert "adapter_cleanup_target_refused" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_t1prep_target_while_that_session_is_active(tmp_path):
    from neuconn_app.utils.fastsurfer_state import SubmissionRecord

    spec = adaptive_spec()
    state = SchedulerState(
        schema_version=2,
        spec_hash=spec.spec_hash,
        config_hash="x",
        last_sequence=1,
        last_snapshot_hash="",
        submissions=(
            SubmissionRecord(
                submission_key="sub-001/ses-01/seg|attempt-01",
                task_key="sub-001/ses-01/seg",
                attempt_id="attempt-01",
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
    setup = _cleanup_setup(tmp_path, target=_t1prep_target(spec), state=state)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_cleanup_session_active" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_dry_run_still_runs_every_gate(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn, dry_run=True, session_id="ses-01")
    assert "adapter_cleanup_session_invalid" in _codes(excinfo.value)
    assert conn.calls == []


# ---------------------------------------------------------------------------
# Stage log download
# ---------------------------------------------------------------------------


def _stage_log_setup(tmp_path, *, log_names=("slurm-1.out", "manifest.json")):
    setup = _setup(tmp_path)
    conn = setup["connection"]
    for name in log_names:
        conn.remote_files[f"{setup['task'].log_dir}/{name}"] = f"log-of-{name}"
    setup["log_names"] = tuple(log_names)
    return setup


def test_download_fetches_and_verifies_the_stage_logs(tmp_path):
    setup = _stage_log_setup(tmp_path)
    result = _download(setup)
    names = dict(result.stage_logs)
    assert set(names) == {"manifest.json", "slurm-1.out"}
    for name in names:
        assert (setup["local"] / tr.STAGE_LOGS_DIRNAME / name).is_file()
    marker = json.loads(Path(result.verified_path).read_text(encoding="utf-8"))
    assert set(marker["stage_logs"]) == {"manifest.json", "slurm-1.out"}
    remote = json.loads(Path(result.remote_sha_path).read_text(encoding="utf-8"))
    assert remote["remote_stage_logs"] == marker["stage_logs"]
    assert marker["local"] and marker["remote"]
    assert not any(
        name.startswith(tr.STAGE_LOGS_DIRNAME + "/") for name in marker["local"]
    )


def test_download_can_skip_the_stage_logs(tmp_path):
    setup = _stage_log_setup(tmp_path)
    result = _download(setup, include_stage_logs=False)
    assert result.stage_logs == ()
    assert not (setup["local"] / tr.STAGE_LOGS_DIRNAME).exists()
    assert not any(command.startswith("find ") for command in setup["connection"].calls)


def test_download_refuses_a_tampered_stage_log(tmp_path):
    setup = _stage_log_setup(tmp_path)

    def corrupting_runner(local_dest, remote_root, relative_names):
        for name in relative_names:
            path = Path(local_dest) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("tampered", encoding="utf-8")
        return ("", "", 0)

    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(setup["connection"], setup["request"], corrupting_runner)
    assert "adapter_download_hash_mismatch" in _codes(excinfo.value)
    assert not (setup["local"] / tr.DOWNLOAD_VERIFIED_FILENAME).exists()


@pytest.mark.parametrize(
    "hostile",
    ["../escape", "sub/dir", "-rf", ".hidden", "a b", "a;rm -rf /", ".."],
)
def test_download_refuses_an_unsafe_remote_stage_log_name(tmp_path, hostile):
    setup = _stage_log_setup(tmp_path)
    setup["connection"].find_output_override = f"{hostile}\n"
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup)
    assert "adapter_declared_file_invalid" in _codes(excinfo.value)
    assert not (setup["local"] / tr.DOWNLOAD_VERIFIED_FILENAME).exists()


def test_download_refuses_a_declared_file_under_the_reserved_stage_logs_dir(tmp_path):
    setup = _setup(tmp_path)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup, declared_files={f"{tr.STAGE_LOGS_DIRNAME}/x": "y"})
    assert "adapter_declared_file_invalid" in _codes(excinfo.value)
    assert setup["connection"].calls == []


def test_download_refuses_a_failed_remote_stage_log_listing(tmp_path):
    setup = _stage_log_setup(tmp_path)
    setup["connection"].find_failure = True
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup)
    assert "adapter_command_failed" in _codes(excinfo.value)


def test_cleanup_refuses_a_tampered_stage_log(tmp_path):
    setup = _stage_log_setup(tmp_path)
    result = _download(setup)
    setup["verified_path"] = Path(result.verified_path)
    setup["marker"] = tmp_path / "REMOTE_WORK.json"
    (setup["local"] / tr.STAGE_LOGS_DIRNAME / "slurm-1.out").write_text(
        "changed", encoding="utf-8"
    )
    request = tr.CleanupRequest(
        spec=setup["spec"],
        work_root=SYNTH_WORK_ROOT,
        target=_staging_target(setup["spec"]),
        cleanup_id="run-01",
        attempt_id=SYNTH_ATTEMPT_ID,
        session_id=SESSION_ID,
        download_verified_path=setup["verified_path"],
        local_marker_path=setup["marker"],
        token="CLEANUP run-01",
        approval_id="cleanup-1",
        state=_idle_state(setup["spec"]),
        now="2026-12-23T01:00:00Z",
    )
    conn = FakeConnection()
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.cleanup_staging(conn, request)
    assert "adapter_download_verified_invalid" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_refuses_a_symlinked_t1prep_target_escape(tmp_path):
    spec = adaptive_spec()
    target = _t1prep_target(spec)
    setup = _cleanup_setup(tmp_path, target=target)
    conn = FakeConnection()
    conn.symlinks[target] = "/srv/somewhere/else"
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)
    assert "adapter_realpath_mismatch" in _codes(excinfo.value)
    assert conn.removed == []


def test_cleanup_dry_run_returns_the_exact_command_without_running_it(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    result = _cleanup(setup, conn, dry_run=True)
    assert result.command == _atomic_command(
        setup["target"], _staging_sentinel(setup["target"])
    )
    assert "test ! -e" in result.command
    assert "rm -rf --" in result.command
    assert result.target == setup["target"]
    assert conn.calls == []
    assert conn.removed == []
    assert not setup["marker"].exists()


# ---------------------------------------------------------------------------
# Atomic lock-probe + removal
# ---------------------------------------------------------------------------


def _request(setup, **overrides):
    request = setup["request"]
    if not overrides:
        return request
    return tr.DownloadRequest(
        **{
            **{
                field: getattr(request, field)
                for field in tr.DownloadRequest.__dataclass_fields__
            },
            **overrides,
        }
    )


def test_cleanup_refuses_when_a_lock_appears_between_probe_and_atomic_removal(
    tmp_path,
):
    """The diagnostic probe passes; the atomic command re-tests and refuses."""

    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    target = setup["target"]
    sentinel = _staging_sentinel(target)
    conn.dirs.append(target)  # the staging directory really exists remotely
    conn.compound_lock_race_target = sentinel

    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)

    assert "adapter_cleanup_command_failed" in _codes(excinfo.value)
    details = excinfo.value.refusals[0].details
    assert details["exit_code"] == 1
    assert details["probe_path"] == sentinel
    assert details["command"] == _atomic_command(target, sentinel)

    # the separate diagnostic probe really did report the lock absent
    assert f"test ! -e {sentinel}" in conn.calls
    # the atomic command was attempted, and no bare rm was ever issued
    assert _atomic_command(target, sentinel) in conn.calls
    assert f"rm -rf -- {target}" not in conn.calls
    # nothing was removed and the remote directory is still there
    assert conn.removed == []
    assert conn.path_exists(target) is True
    # the local marker was never written
    assert not setup["marker"].exists()


def test_cleanup_race_hook_runs_before_the_compound_test_half(tmp_path):
    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    target = setup["target"]
    sentinel = _staging_sentinel(target)
    conn.dirs.append(target)
    seen: list = []

    def acquire_lock(probe_path, remove_target):
        seen.append((probe_path, remove_target))
        conn.dirs.append(probe_path)

    conn.on_before_compound_remove = acquire_lock

    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)

    assert seen == [(sentinel, target)]
    assert "adapter_cleanup_command_failed" in _codes(excinfo.value)
    assert conn.removed == []
    assert conn.path_exists(target) is True
    assert not setup["marker"].exists()


def test_cleanup_removes_nothing_when_the_compound_test_half_sees_the_lock(tmp_path):
    """A lock already present when the compound command runs blocks the rm."""

    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    target = setup["target"]
    sentinel = _staging_sentinel(target)
    conn.dirs.append(target)
    conn.dirs.append(sentinel)

    with pytest.raises(tr.AdapterRefused) as excinfo:
        _cleanup(setup, conn)

    # the diagnostic probe refuses first, so the compound command never runs
    assert "adapter_cleanup_lock_present" in _codes(excinfo.value)
    assert _atomic_command(target, sentinel) not in conn.calls
    assert conn.removed == []
    assert conn.path_exists(target) is True
    assert not setup["marker"].exists()


def test_cleanup_successfully_removes_the_fake_remote_directory(tmp_path):
    """Positive control: the atomic command really removes the fake directory."""

    setup = _cleanup_setup(tmp_path)
    conn = FakeConnection()
    target = setup["target"]
    conn.dirs.append(target)
    conn.dirs.append(f"{target}/scripts")
    conn.files[f"{target}/scripts/run.sh"] = "#!/bin/sh\n"
    assert conn.path_exists(target) is True

    result = _cleanup(setup, conn)

    assert result.marker_status == "CLEANED"
    assert conn.removed == [target]
    assert conn.path_exists(target) is False


# ---------------------------------------------------------------------------
# Reserved marker file names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reserved", [tr.DOWNLOAD_VERIFIED_FILENAME, tr.REMOTE_SHA_FILENAME]
)
def test_download_refuses_a_reserved_marker_file_name(tmp_path, reserved):
    setup = _setup(tmp_path)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup, declared_files={reserved: "x"})
    assert "adapter_declared_file_invalid" in _codes(excinfo.value)
    assert setup["connection"].calls == []
    assert setup["calls"] == []


def test_download_refuses_a_reserved_marker_name_before_touching_the_remote(tmp_path):
    setup = _setup(tmp_path)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(
            setup,
            declared_files={
                tr.DOWNLOAD_VERIFIED_FILENAME: "x",
                "stats/aseg.stats": "y",
            },
        )
    details = excinfo.value.refusals[0].details
    assert details["file"] == tr.DOWNLOAD_VERIFIED_FILENAME
    assert sorted(details["reserved"]) == sorted(
        [tr.DOWNLOAD_VERIFIED_FILENAME, tr.REMOTE_SHA_FILENAME]
    )
    assert setup["connection"].calls == []


# ---------------------------------------------------------------------------
# Runner gate
# ---------------------------------------------------------------------------


def test_download_refuses_a_missing_runner_before_touching_the_connection(tmp_path):
    setup = _setup(tmp_path)
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(setup["connection"], setup["request"], None)
    assert "adapter_download_runner_unavailable" in _codes(excinfo.value)
    assert setup["connection"].calls == []
    assert setup["calls"] == []


def test_download_refuses_a_missing_runner_even_when_the_manifest_must_be_read(
    tmp_path,
):
    """Not even a stage-manifest read happens when no runner was injected."""

    setup = _setup(tmp_path)
    setup["connection"].remote_files[setup["task"].manifest_path] = json.dumps(
        setup["document"]
    )
    request = _request(
        setup, manifest_document=None, manifest_path=setup["task"].manifest_path
    )
    with pytest.raises(tr.AdapterRefused) as excinfo:
        tr.download_and_verify(setup["connection"], request, None)
    assert "adapter_download_runner_unavailable" in _codes(excinfo.value)
    assert setup["connection"].calls == []
    assert setup["connection"].reads == []
    assert setup["calls"] == []


def test_download_dry_run_needs_no_runner_and_makes_no_calls(tmp_path):
    setup = _setup(tmp_path)
    request = _request(setup, dry_run=True)
    result = tr.download_and_verify(setup["connection"], request, None)
    assert result.dry_run is True
    assert setup["connection"].calls == []
    assert not (setup["local"] / tr.DOWNLOAD_VERIFIED_FILENAME).exists()


# ---------------------------------------------------------------------------
# Stale stage_logs guard
# ---------------------------------------------------------------------------


def test_download_refuses_an_unreferenced_extra_stage_log_file(tmp_path):
    setup = _stage_log_setup(tmp_path)
    log_dir = setup["local"] / tr.STAGE_LOGS_DIRNAME
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "slurm-0.out").write_text("left over", encoding="utf-8")

    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup)

    assert "adapter_download_log_stale" in _codes(excinfo.value)
    details = excinfo.value.refusals[0].details
    assert details["unexpected"] == ["slurm-0.out"]
    assert sorted(details["expected"]) == ["manifest.json", "slurm-1.out"]
    assert not (setup["local"] / tr.DOWNLOAD_VERIFIED_FILENAME).exists()


def test_download_refuses_an_unreferenced_stage_log_subdirectory(tmp_path):
    setup = _stage_log_setup(tmp_path)
    log_dir = setup["local"] / tr.STAGE_LOGS_DIRNAME
    (log_dir / "nested").mkdir(parents=True, exist_ok=True)

    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup)

    assert "adapter_download_log_stale" in _codes(excinfo.value)
    assert excinfo.value.refusals[0].details["unexpected"] == ["nested"]


def test_download_refuses_a_symlinked_local_stage_log_path(tmp_path):
    setup = _stage_log_setup(tmp_path)
    log_dir = setup["local"] / tr.STAGE_LOGS_DIRNAME
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "slurm-1.out").symlink_to(tmp_path / "elsewhere")

    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup)

    assert "adapter_declared_file_invalid" in _codes(excinfo.value)
    assert excinfo.value.refusals[0].details["file"] == "slurm-1.out"
    assert not (setup["local"] / tr.DOWNLOAD_VERIFIED_FILENAME).exists()


def test_download_refuses_a_symlinked_local_stage_log_directory(tmp_path):
    setup = _stage_log_setup(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(parents=True, exist_ok=True)
    (setup["local"] / tr.STAGE_LOGS_DIRNAME).symlink_to(elsewhere)

    with pytest.raises(tr.AdapterRefused) as excinfo:
        _download(setup)

    assert "adapter_declared_file_invalid" in _codes(excinfo.value)
    assert not (setup["local"] / tr.DOWNLOAD_VERIFIED_FILENAME).exists()


def test_download_accepts_a_clean_stage_log_directory(tmp_path):
    """Positive control: a clean per-task local_root is accepted."""

    setup = _stage_log_setup(tmp_path)
    result = _download(setup)
    assert set(dict(result.stage_logs)) == {"manifest.json", "slurm-1.out"}


# ---------------------------------------------------------------------------
# submitted-phase resolution through state.tasks
# ---------------------------------------------------------------------------


def _state_with(spec, *, submissions=(), tasks=()):
    return SchedulerState(
        schema_version=2,
        spec_hash=spec.spec_hash,
        config_hash=spec.config_hash,
        last_sequence=1,
        last_snapshot_hash="",
        submissions=tuple(submissions),
        tasks=tuple(tasks),
    )


def _submission_record(phase: str, *, task_key="sub-001/ses-01/seg"):
    from neuconn_app.utils.fastsurfer_state import SubmissionRecord

    return SubmissionRecord(
        submission_key=f"{task_key}|attempt-01",
        task_key=task_key,
        attempt_id="attempt-01",
        stage=task_key.rsplit("/", 1)[-1],
        pool="synth_pool_gpu_a",
        partition="synth_pool_gpu_a",
        action_key="a",
        sequence=1,
        phase=phase,
        job_id="4242" if phase == "submitted" else "",
    )


def _task_record(status: str, *, task_key="sub-001/ses-01/seg"):
    from neuconn_app.utils.fastsurfer_state import TaskRecord

    return TaskRecord(
        task_key=task_key,
        attempt_id="attempt-01",
        stage=task_key.rsplit("/", 1)[-1],
        status=status,
    )


def test_active_records_treats_a_submitted_record_without_an_observation_as_active():
    spec = adaptive_spec()
    state = _state_with(spec, submissions=(_submission_record("submitted"),))
    submissions, tasks = tr._active_records(state, prefix="")
    assert submissions == ["sub-001/ses-01/seg|attempt-01"]
    assert tasks == []


def test_active_records_resolves_a_submitted_record_through_state_tasks():
    spec = adaptive_spec()
    state = _state_with(
        spec,
        submissions=(_submission_record("submitted"),),
        tasks=(_task_record("completed"),),
    )
    submissions, tasks = tr._active_records(state, prefix="")
    assert submissions == []
    assert tasks == []


@pytest.mark.parametrize("status", ["pending", "running", "unknown"])
def test_active_records_keeps_a_submitted_record_active_while_the_task_is_active(status):
    spec = adaptive_spec()
    state = _state_with(
        spec,
        submissions=(_submission_record("submitted"),),
        tasks=(_task_record(status),),
    )
    submissions, _tasks = tr._active_records(state, prefix="")
    assert submissions == ["sub-001/ses-01/seg|attempt-01"]


@pytest.mark.parametrize("phase", ["planned", "uncertain"])
def test_active_records_keeps_planned_and_uncertain_active_even_when_completed(phase):
    spec = adaptive_spec()
    state = _state_with(
        spec,
        submissions=(_submission_record(phase),),
        tasks=(_task_record("completed"),),
    )
    submissions, _tasks = tr._active_records(state, prefix="")
    assert submissions == ["sub-001/ses-01/seg|attempt-01"]


def test_active_records_treats_a_voided_record_as_inactive():
    spec = adaptive_spec()
    state = _state_with(spec, submissions=(_submission_record("voided"),))
    submissions, tasks = tr._active_records(state, prefix="")
    assert submissions == []
    assert tasks == []


def test_active_records_ignores_a_record_of_another_attempt():
    """The observation must match both task_key and attempt_id."""

    spec = adaptive_spec()
    from neuconn_app.utils.fastsurfer_state import TaskRecord

    state = _state_with(
        spec,
        submissions=(_submission_record("submitted"),),
        tasks=(
            TaskRecord(
                task_key="sub-001/ses-01/seg",
                attempt_id="attempt-02",
                stage="seg",
                status="completed",
            ),
        ),
    )
    submissions, _tasks = tr._active_records(state, prefix="")
    assert submissions == ["sub-001/ses-01/seg|attempt-01"]


def test_cleanup_allows_a_submitted_record_whose_task_completed(tmp_path):
    spec = adaptive_spec()
    state = _state_with(
        spec,
        submissions=(_submission_record("submitted"),),
        tasks=(_task_record("completed"),),
    )
    setup = _cleanup_setup(tmp_path, state=state)
    conn = FakeConnection()
    result = _cleanup(setup, conn)
    assert result.marker_status == "CLEANED"
    assert conn.removed == [setup["target"]]


def test_cleanup_command_tokenises_to_exact_nine_tokens():
    target = "/remote/work/fastsurfer/staging/abc123"
    sentinel = target + "/lock"
    parts = shlex.split(_atomic_command(target, sentinel))
    assert parts == [
        "test",
        "!",
        "-e",
        sentinel,
        "&&",
        "rm",
        "-rf",
        "--",
        target,
    ]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda target, sentinel: f"test ! -e {sentinel} && rm -rf -- {target} extra-token",
        lambda target, sentinel: f"test ! -e {sentinel} && rm -rf -- {target} ; rm -rf -- /elsewhere",
        lambda target, sentinel: f"test ! -e {sentinel} && rm -rf {target}",
        lambda target, sentinel: f"test ! -e {sentinel} && && rm -rf -- {target}",
        lambda target, sentinel: f"test ! -e {sentinel} || rm -rf -- {target}",
        lambda target, sentinel: f"test ! -e {sentinel} extra",
    ],
)
def test_fake_connection_rejects_malformed_compound_commands(mutate):
    target = "/remote/work/fastsurfer/staging/abc123"
    sentinel = target + "/lock"
    conn = FakeConnection()
    conn.dirs.append(target)
    for sub in ("mri", "surf"):
        conn.files[f"{target}/{sub}/keep.txt"] = "keep"

    raw_out, raw_err, rc = conn.execute(mutate(target, sentinel))
    assert rc != 0, (raw_out, raw_err, rc)
    assert conn.removed == []
    assert conn.path_exists(target) is True
    assert conn.files[f"{target}/mri/keep.txt"] == "keep"
