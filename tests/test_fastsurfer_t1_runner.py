"""Stage-2b-i tests for the T1 preparation runner service.

Everything is synthetic and lives in ``tmp_path``.  The rendered SLURM script is
really executed with ``bash`` against stub ``flirt`` / ``fslmerge`` / ``fslmaths``
/ ``module`` executables, so the ``.prep.lock`` lifecycle is exercised for real.
"""

from __future__ import annotations

import base64
import json
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _extra in (REPO_ROOT, REPO_ROOT / "neuconn_app"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from neuconn_app.utils import fastsurfer_t1_runner as tr  # noqa: E402
from neuconn_app.utils.fastsurfer_approvals import ServiceRefusal  # noqa: E402
from neuconn_app.utils.fastsurfer_spec import SingleRunException  # noqa: E402
from neuconn_app.utils.fastsurfer_t1 import (  # noqa: E402
    T1RunFile,
    build_t1_prep_plan,
    enumerate_t1_runs,
    sha256_path,
)
from tests.fastsurfer_service_fixtures import (  # noqa: E402
    ExplodingConnection,
    ServiceFakeConnection,
    auth_settings,
    make_project,
    service_config,
)

SUBJECT = "sub-901"
SESSION = "ses-01"
INVENTORY_HASH = "c" * 64
ATTEMPT = "p01"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def project(tmp_path):
    return make_project(tmp_path)


@pytest.fixture()
def auth(project):
    return auth_settings(project)


@pytest.fixture()
def config(project):
    return service_config(project_root=project.root)


@pytest.fixture()
def local_remote(tmp_path):
    """A local directory that plays the role of the remote work root."""

    return tmp_path / "remote"


def _write_source(root: Path, subject: str, session: str, runs: int) -> dict:
    written = {}
    anat = root / subject / session / "anat"
    anat.mkdir(parents=True, exist_ok=True)
    for index in range(1, runs + 1):
        name = f"{subject}_{session}_run-{index:02d}_T1w.nii.gz"
        content = f"source-{subject}-{session}-{index}".encode("utf-8")
        (anat / name).write_bytes(content)
        written[f"{subject}/{session}/anat/{name}"] = content
    return written


def _runs_for(source_root: Path, subject: str, session: str) -> tuple:
    return tuple(
        T1RunFile(
            run_id=run.run_id,
            relative_path=run.relative_path,
            name=run.name,
            sha256=run.sha256,
            identity_status="approved",
        )
        for run in enumerate_t1_runs(
            bids_root=source_root, subject=subject, session=session, hash_file=sha256_path
        )
    )


def _make_plan(
    config,
    local_remote,
    *,
    runs=2,
    single_run_exception=None,
    subject=SUBJECT,
    session=SESSION,
):
    source_root = tr.source_bids_root_for(
        work_root=str(local_remote), inventory_hash=INVENTORY_HASH
    )
    _write_source(Path(source_root), subject, session, runs)
    run_files = _runs_for(Path(source_root), subject, session)
    return build_t1_prep_plan(
        config=config,
        work_root=str(local_remote),
        source_bids_root=source_root,
        inventory_hash=INVENTORY_HASH,
        subject=subject,
        session=session,
        runs=run_files,
        geometry_approval_id="geom-1",
        identity_approval_id="ident-1",
        single_run_exception=single_run_exception,
    )


@pytest.fixture()
def plan(config, local_remote):
    return _make_plan(config, local_remote)


@pytest.fixture()
def single_plan(config, local_remote):
    return _make_plan(
        config,
        local_remote,
        runs=1,
        single_run_exception=SingleRunException(
            approval_id="single-1", reason="synthetic single run exception"
        ),
    )


def _stub_bin(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "stubbin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    scripts = {
        "module": "#!/bin/sh\necho \"module $*\" >> \"${STUB_LOG:-/dev/null}\"\nexit 0\n",
        "flirt": (
            "#!/bin/sh\n"
            'echo "flirt $*" >> "${STUB_LOG:-/dev/null}"\n'
            'if [ "$1" = "-version" ]; then echo "flirt version 6.0.7-stub"; exit 0; fi\n'
            "omat=\"\"; out=\"\"\n"
            "while [ $# -gt 0 ]; do\n"
            '  case "$1" in\n'
            '    -omat) omat="$2"; shift 2;;\n'
            '    -out) out="$2"; shift 2;;\n'
            "    *) shift;;\n"
            "  esac\n"
            "done\n"
            '[ -n "$omat" ] && printf \'MATRIX\\n\' > "$omat"\n'
            '[ -n "$out" ] && printf \'ALIGNED\\n\' > "$out"\n'
            "exit 0\n"
        ),
        "fslmerge": (
            "#!/bin/sh\n"
            'echo "fslmerge $*" >> "${STUB_LOG:-/dev/null}"\n'
            "shift\n"
            'out="$1"; shift\n'
            ': > "$out"\n'
            'for f in "$@"; do cat "$f" >> "$out"; done\n'
            "exit 0\n"
        ),
        "fslmaths": (
            "#!/bin/sh\n"
            'echo "fslmaths $*" >> "${STUB_LOG:-/dev/null}"\n'
            'in="$1"; out=""; prev=""; last=""\n'
            'for a in "$@"; do\n'
            '  if [ "$a" = "-odt" ]; then out="$prev"; fi\n'
            '  prev="$a"; last="$a"\n'
            "done\n"
            '[ -z "$out" ] && out="$last"\n'
            "printf 'MEAN:' >> \"$out\"\n"
            'cat "$in" >> "$out"\n'
            "exit 0\n"
        ),
    }
    for name, body in scripts.items():
        path = bin_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return bin_dir


def _run_script(script: str, tmp_path: Path, *, bin_dir: Path, log: Path):
    script_path = tmp_path / "t1prep.sh"
    script_path.write_text(script, encoding="utf-8")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "STUB_LOG": str(log),
        "HOME": str(tmp_path),
    }
    return subprocess.run(
        ["bash", str(script_path)], env=env, capture_output=True, text=True, check=False
    )


# ---------------------------------------------------------------------------
# Remote path expansion
# ---------------------------------------------------------------------------


def test_expand_remote_path_resolves_the_base_reference(config):
    assert tr.expand_remote_path(config, config["hpc"]["remote_paths"]["work"]) == (
        "/srv/synthetic/project/work"
    )
    assert tr.expand_remote_path(config, config["hpc"]["remote_paths"]["bids"]) == (
        "/srv/synthetic/project/bids"
    )


def test_expand_remote_path_refuses_an_unresolved_reference(config):
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.expand_remote_path(config, "${missing}/work")
    assert excinfo.value.code == "remote_path_unresolved"


def test_expand_remote_path_refuses_a_relative_path(config):
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.expand_remote_path(config, "relative/path")
    assert excinfo.value.code == "remote_path_unresolved"


def test_expand_remote_path_refuses_a_traversal(config):
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.expand_remote_path(config, "/srv/../etc/passwd")
    assert excinfo.value.code == "remote_path_unresolved"


def test_expand_remote_path_refuses_a_non_mapping_config():
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.expand_remote_path(None, "/srv/x")
    assert excinfo.value.code == "service_input_invalid"


def test_expand_remote_path_refuses_an_empty_value(config):
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.expand_remote_path(config, "")
    assert excinfo.value.code == "remote_path_unresolved"


# ---------------------------------------------------------------------------
# Source root
# ---------------------------------------------------------------------------


def test_source_bids_root_is_disjoint_from_the_work_copy():
    source = tr.source_bids_root_for(work_root="/srv/w", inventory_hash=INVENTORY_HASH)
    prep = tr.prep_bids_root_for(work_root="/srv/w", inventory_hash=INVENTORY_HASH)
    assert source.endswith("/fastsurfer/t1prep/" + INVENTORY_HASH + "/source_bids")
    assert not source.startswith(prep + "/")
    assert not prep.startswith(source + "/")


def test_source_bids_root_refuses_a_bad_hash():
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.source_bids_root_for(work_root="/srv/w", inventory_hash="nope")
    assert excinfo.value.code == "service_input_invalid"


def test_source_bids_root_refuses_a_relative_work_root():
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.source_bids_root_for(work_root="w", inventory_hash=INVENTORY_HASH)
    assert excinfo.value.code == "remote_path_unresolved"


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------


def _upload_args(config, project, plan, local_remote):
    source_root = tr.source_bids_root_for(
        work_root=str(local_remote), inventory_hash=INVENTORY_HASH
    )
    local_bids = Path(plan.source_bids_root)
    return {
        "local_bids_root": local_bids,
        "items": (
            tr.T1UploadItem(
                subject=plan.subject,
                session=plan.session,
                runs=tuple(plan.runs),
            ),
        ),
        "work_root": str(local_remote),
        "source_bids_root": source_root,
        "protected_bids_root": tr.expand_remote_path(
            config, config["hpc"]["remote_paths"]["bids"]
        ),
    }


def test_upload_dry_run_touches_no_connection(config, plan, local_remote):
    args = _upload_args(config, None, plan, local_remote)
    report = tr.upload_t1_sources(ExplodingConnection(), dry_run=True, **args)
    assert report.remote_sha_verified is False
    assert all(entry["status"] == "dry_run" for entry in report.entries)
    assert len(report.entries) == len(plan.runs)


def test_upload_refuses_a_local_hash_mismatch_before_any_remote_call(
    config, plan, local_remote
):
    args = _upload_args(config, None, plan, local_remote)
    source = Path(args["local_bids_root"]) / plan.runs[0].relative_path
    source.write_bytes(b"tampered-content")
    conn = ServiceFakeConnection()
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.upload_t1_sources(conn, **args)
    assert excinfo.value.code == "t1_source_local_hash_mismatch"
    assert conn.calls == []


def test_upload_refuses_an_empty_local_file(config, plan, local_remote):
    args = _upload_args(config, None, plan, local_remote)
    source = Path(args["local_bids_root"]) / plan.runs[0].relative_path
    source.write_bytes(b"")
    conn = ServiceFakeConnection()
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.upload_t1_sources(conn, **args)
    assert excinfo.value.code == "t1_source_local_empty"
    assert conn.calls == []


def test_upload_refuses_a_source_root_outside_t1prep(config, plan, local_remote):
    args = _upload_args(config, None, plan, local_remote)
    args["source_bids_root"] = "/srv/synthetic/elsewhere"
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.upload_t1_sources(ServiceFakeConnection(), **args)
    assert excinfo.value.code == "t1_source_root_refused"


def test_upload_refuses_the_protected_bids_root(config, plan, local_remote):
    args = _upload_args(config, None, plan, local_remote)
    args["source_bids_root"] = args["protected_bids_root"]
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.upload_t1_sources(ServiceFakeConnection(), **args)
    assert excinfo.value.code == "t1_source_root_refused"


def test_upload_uploads_and_verifies(config, plan, local_remote):
    args = _upload_args(config, None, plan, local_remote)
    conn = ServiceFakeConnection()
    report = tr.upload_t1_sources(conn, **args)
    assert report.remote_sha_verified is True
    assert all(entry["status"] == "uploaded" for entry in report.entries)
    for entry in report.entries:
        assert conn.files[entry["remote_path"]] == (
            Path(args["local_bids_root"]) / entry["relative_path"]
        ).read_bytes()


def test_upload_skips_an_identical_remote_file(config, plan, local_remote):
    args = _upload_args(config, None, plan, local_remote)
    first = ServiceFakeConnection()
    tr.upload_t1_sources(first, **args)
    second = ServiceFakeConnection(files=dict(first.files))
    report = tr.upload_t1_sources(second, **args)
    assert all(
        entry["status"] == "already_present_verified" for entry in report.entries
    )
    assert second.uploads == []


def test_upload_refuses_to_overwrite_a_different_remote_file(config, plan, local_remote):
    args = _upload_args(config, None, plan, local_remote)
    target = posixpath_join(args["source_bids_root"], plan.runs[0].relative_path)
    conn = ServiceFakeConnection(files={target: b"different-content"})
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.upload_t1_sources(conn, **args)
    assert excinfo.value.code == "adapter_upload_hash_conflict"
    assert conn.files[target] == b"different-content"


def posixpath_join(*parts):
    import posixpath

    return posixpath.join(*parts)


def test_upload_cleans_the_temporary_file_on_a_hash_mismatch(config, plan, local_remote):
    args = _upload_args(config, None, plan, local_remote)
    conn = ServiceFakeConnection()
    conn.fail_sha_substrings = [".uploading-"]
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.upload_t1_sources(conn, **args)
    assert excinfo.value.code == "t1_upload_hash_mismatch"
    assert not any(".uploading-" in path for path in conn.files)
    assert not any(path.endswith(plan.runs[0].name) for path in conn.files)


def test_upload_preserves_binary_bytes(config, local_remote, tmp_path):
    source_root = tr.source_bids_root_for(
        work_root=str(local_remote), inventory_hash=INVENTORY_HASH
    )
    local_bids = tmp_path / "binary-bids"
    anat = local_bids / SUBJECT / SESSION / "anat"
    anat.mkdir(parents=True)
    payload = bytes(range(256)) * 8 + b"\x00\x00\xff\xfe"
    name = f"{SUBJECT}_{SESSION}_run-01_T1w.nii.gz"
    (anat / name).write_bytes(payload)
    runs = tuple(
        run.with_hash(sha256_path(local_bids / run.relative_path))
        for run in enumerate_t1_runs(bids_root=local_bids, subject=SUBJECT, session=SESSION)
    )
    conn = ServiceFakeConnection()
    report = tr.upload_t1_sources(
        conn,
        local_bids_root=local_bids,
        items=(tr.T1UploadItem(subject=SUBJECT, session=SESSION, runs=runs),),
        work_root=str(local_remote),
        source_bids_root=source_root,
    )
    assert report.remote_sha_verified is True
    assert conn.files[report.entries[0]["remote_path"]] == payload


def test_upload_base64_fallback_chunks_stay_small(config, local_remote, tmp_path):
    source_root = tr.source_bids_root_for(
        work_root=str(local_remote), inventory_hash=INVENTORY_HASH
    )
    local_bids = tmp_path / "big-bids"
    anat = local_bids / SUBJECT / SESSION / "anat"
    anat.mkdir(parents=True)
    payload = bytes(range(256)) * (2 * 1024 * 1024 // 256)
    name = f"{SUBJECT}_{SESSION}_run-01_T1w.nii.gz"
    (anat / name).write_bytes(payload)
    runs = tuple(
        run.with_hash(sha256_path(local_bids / run.relative_path))
        for run in enumerate_t1_runs(bids_root=local_bids, subject=SUBJECT, session=SESSION)
    )
    conn = ServiceFakeConnection(with_upload_file=False)
    report = tr.upload_t1_sources(
        conn,
        local_bids_root=local_bids,
        items=(tr.T1UploadItem(subject=SUBJECT, session=SESSION, runs=runs),),
        work_root=str(local_remote),
        source_bids_root=source_root,
    )
    assert report.remote_sha_verified is True
    assert conn.files[report.entries[0]["remote_path"]] == payload
    chunk_calls = [call for call in conn.calls if "| base64 -d" in call]
    assert len(chunk_calls) > 1
    for call in chunk_calls:
        parts = shlex.split(call)
        assert len(parts[2]) < 100_000
    serialised = json.dumps(report.to_dict())
    assert len(serialised) < 200_000
    assert len(report.evidence) == len(chunk_calls)
    for entry in report.evidence:
        assert all(len(str(value)) < 1000 for value in entry.values())
        assert "b64_len" in entry and "bytes" in entry


def test_upload_base64_transport_failure_cleans_up(config, local_remote, tmp_path):
    source_root = tr.source_bids_root_for(
        work_root=str(local_remote), inventory_hash=INVENTORY_HASH
    )
    local_bids = tmp_path / "fail-bids"
    anat = local_bids / SUBJECT / SESSION / "anat"
    anat.mkdir(parents=True)
    name = f"{SUBJECT}_{SESSION}_run-01_T1w.nii.gz"
    (anat / name).write_bytes(b"payload")
    runs = tuple(
        run.with_hash(sha256_path(local_bids / run.relative_path))
        for run in enumerate_t1_runs(bids_root=local_bids, subject=SUBJECT, session=SESSION)
    )
    conn = ServiceFakeConnection(with_upload_file=False)
    conn.raise_on_substrings = ["| base64 -d"]
    conn.raise_exceptions = [RuntimeError("boom")]
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.upload_t1_sources(
            conn,
            local_bids_root=local_bids,
            items=(tr.T1UploadItem(subject=SUBJECT, session=SESSION, runs=runs),),
            work_root=str(local_remote),
            source_bids_root=source_root,
        )
    assert excinfo.value.code == "t1_upload_transport_failed"
    assert not any(".uploading-" in path for path in conn.files)


def test_upload_refuses_a_malformed_item(config, plan, local_remote):
    args = _upload_args(config, None, plan, local_remote)
    args["items"] = ("not-an-item",)
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.upload_t1_sources(ServiceFakeConnection(), **args)
    assert excinfo.value.code == "service_input_invalid"


def test_upload_refuses_a_foreign_run_path(config, plan, local_remote):
    args = _upload_args(config, None, plan, local_remote)
    bad = T1RunFile(
        run_id="run-01",
        relative_path="sub-999/ses-01/anat/x_T1w.nii.gz",
        name="x_T1w.nii.gz",
        sha256="a" * 64,
    )
    args["items"] = (tr.T1UploadItem(subject=SUBJECT, session=SESSION, runs=(bad,)),)
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.upload_t1_sources(ServiceFakeConnection(), **args)
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Script rendering
# ---------------------------------------------------------------------------


def test_render_is_deterministic(config, plan, local_remote):
    first = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote)
    )
    second = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote)
    )
    assert first == second
    assert tr.check_script_syntax(first) is True


def test_render_changes_with_the_job_name(config, plan, local_remote):
    first = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote), job_name="fs_t1p_a"
    )
    second = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote), job_name="fs_t1p_b"
    )
    assert first != second


def test_render_header_is_a_single_cpu_partition(config, plan, local_remote):
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote)
    )
    header = [line for line in script.splitlines() if line.startswith("#SBATCH")]
    partitions = [line for line in header if line.startswith("#SBATCH --partition=")]
    assert len(partitions) == 1
    assert "," not in partitions[0]
    assert not any("--nodelist" in line for line in header)
    assert not any("--gres" in line for line in header)
    assert not any("--array" in line for line in header)
    assert "#SBATCH --nodes=1" in header
    assert "#SBATCH --ntasks=1" in header
    assert any(line.startswith("#SBATCH --output=") for line in header)
    assert any(line.startswith("#SBATCH --error=") for line in header)
    assert script.splitlines()[0] == "#!/bin/bash"
    assert script.splitlines()[1].startswith("#SBATCH --job-name=")


def test_render_never_uses_rm_rf(config, plan, local_remote):
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote)
    )
    assert "rm -rf" not in script
    assert 'rmdir -- "$LOCK_DIR"' in script
    assert 'rm -f -- "$OWNER_FILE"' in script


@pytest.mark.parametrize("cpus", [0, -1, True, "2", 2.0, None])
def test_render_refuses_a_bad_cpu_count(config, plan, local_remote, cpus):
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.render_t1_prep_slurm_script(
            config=config, plan=plan, work_root=str(local_remote), cpus=cpus
        )
    assert excinfo.value.code == "service_input_invalid"


@pytest.mark.parametrize("memory", ["8", "8GiBB", "", "G", "8 G"])
def test_render_refuses_a_bad_memory(config, plan, local_remote, memory):
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.render_t1_prep_slurm_script(
            config=config, plan=plan, work_root=str(local_remote), memory=memory
        )
    assert excinfo.value.code == "service_input_invalid"


@pytest.mark.parametrize("time_limit", ["30", "1:60:00", "abc", "", "1-2:3"])
def test_render_refuses_a_bad_time_limit(config, plan, local_remote, time_limit):
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.render_t1_prep_slurm_script(
            config=config, plan=plan, work_root=str(local_remote), time_limit=time_limit
        )
    assert excinfo.value.code == "service_input_invalid"


def test_render_accepts_a_day_time_limit(config, plan, local_remote):
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote), time_limit="1-00:30:00"
    )
    assert "#SBATCH --time=1-00:30:00" in script


def test_render_refuses_a_bad_umask(config, plan, local_remote):
    bad = dict(config)
    bad["hpc"] = json.loads(json.dumps(config["hpc"]))
    bad["hpc"]["slurm"]["umask"] = "0999x"
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.render_t1_prep_slurm_script(config=bad, plan=plan, work_root=str(local_remote))
    assert excinfo.value.code == "service_input_invalid"


def test_render_refuses_a_missing_cpu_partition(config, plan, local_remote):
    bad = json.loads(json.dumps(config))
    bad["hpc"]["resources"]["cpu_partitions"] = ["not_allowed"]
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.render_t1_prep_slurm_script(config=bad, plan=plan, work_root=str(local_remote))
    assert excinfo.value.code == "t1_prep_cpu_partition_unavailable"


def test_render_refuses_a_unsafe_account(config, plan, local_remote):
    bad = json.loads(json.dumps(config))
    bad["hpc"]["slurm"]["account"] = "acc;rm -rf /"
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.render_t1_prep_slurm_script(config=bad, plan=plan, work_root=str(local_remote))
    assert excinfo.value.code == "service_input_invalid"


def test_render_refuses_a_non_plan(config, local_remote):
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.render_t1_prep_slurm_script(
            config=config, plan={"prep_root": "/x"}, work_root=str(local_remote)
        )
    assert excinfo.value.code == "service_input_invalid"


def test_render_refuses_a_prep_root_outside_the_work_root(config, plan, local_remote):
    moved = json.loads(json.dumps(plan.to_dict()))
    moved["prep_root"] = "/srv/elsewhere/.fastsurfer_t1_prep"
    other = type(plan).from_dict(moved)
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.render_t1_prep_slurm_script(
            config=config, plan=other, work_root=str(local_remote)
        )
    assert excinfo.value.code == "t1_prep_path_refused"


def test_render_refuses_a_newline_in_a_command(config, plan, local_remote):
    moved = json.loads(json.dumps(plan.to_dict()))
    moved["commands"] = list(moved["commands"]) + ["echo one\necho two"]
    other = type(plan).from_dict(moved)
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.render_t1_prep_slurm_script(
            config=config, plan=other, work_root=str(local_remote)
        )
    assert excinfo.value.code == "service_input_invalid"


def test_t1_prep_job_name_is_unique_per_attempt(plan):
    first = tr.t1_prep_job_name(plan, "p01")
    second = tr.t1_prep_job_name(plan, "p02")
    assert first != second
    assert first.startswith("fs_t1p_")
    assert first.endswith("_p01")


@pytest.mark.parametrize("attempt", ["", "..", "a/b", "p 01", "p;rm"])
def test_t1_prep_job_name_refuses_a_bad_attempt(plan, attempt):
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.t1_prep_job_name(plan, attempt)
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Real script execution
# ---------------------------------------------------------------------------


def test_script_executes_a_multi_run_preparation(config, plan, local_remote, tmp_path):
    bin_dir = _stub_bin(tmp_path)
    log = tmp_path / "stub.log"
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote)
    )
    before = {
        path: (Path(path).read_bytes())
        for path in plan.source_paths
    }
    result = _run_script(script, tmp_path, bin_dir=bin_dir, log=log)
    assert result.returncode == 0, result.stderr
    assert Path(plan.output_path).is_file()
    assert Path(plan.prep_root, "PREP_COMPLETE").is_file()
    assert not Path(plan.prep_root, ".prep.lock").exists()
    assert {path: Path(path).read_bytes() for path in plan.source_paths} == before
    recorded = log.read_text(encoding="utf-8")
    assert "flirt -in" in recorded
    assert "fslmerge" in recorded
    assert "fslmaths" in recorded
    assert "module load" in recorded


def test_script_output_is_not_byte_identical_to_a_source(config, plan, local_remote, tmp_path):
    bin_dir = _stub_bin(tmp_path)
    log = tmp_path / "stub.log"
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote)
    )
    assert _run_script(script, tmp_path, bin_dir=bin_dir, log=log).returncode == 0
    output_sha = sha256_path(Path(plan.output_path))
    assert output_sha not in {run.sha256 for run in plan.runs}


def test_script_aborts_before_flirt_on_a_corrupt_source(
    config, plan, local_remote, tmp_path
):
    bin_dir = _stub_bin(tmp_path)
    log = tmp_path / "stub.log"
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote)
    )
    Path(plan.source_paths[0]).write_bytes(b"corrupted-after-planning")
    result = _run_script(script, tmp_path, bin_dir=bin_dir, log=log)
    assert result.returncode != 0
    assert "flirt -in" not in log.read_text(encoding="utf-8")
    assert not Path(plan.prep_root, ".prep.lock").exists()
    assert not Path(plan.prep_root, "PREP_COMPLETE").exists()


def test_script_refuses_a_pre_existing_lock_and_keeps_it(
    config, plan, local_remote, tmp_path
):
    bin_dir = _stub_bin(tmp_path)
    log = tmp_path / "stub.log"
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote)
    )
    lock = Path(plan.prep_root, ".prep.lock")
    lock.mkdir(parents=True)
    (lock / "owner.json").write_text("{}", encoding="utf-8")
    result = _run_script(script, tmp_path, bin_dir=bin_dir, log=log)
    assert result.returncode != 0
    assert lock.is_dir()
    assert (lock / "owner.json").is_file()
    assert not Path(plan.prep_root, "PREP_COMPLETE").exists()


def test_script_removes_its_own_lock_when_a_tool_is_missing(
    config, plan, local_remote, tmp_path
):
    empty_bin = tmp_path / "emptybin"
    empty_bin.mkdir()
    log = tmp_path / "stub.log"
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote)
    )
    result = _run_script(script, tmp_path, bin_dir=empty_bin, log=log)
    assert result.returncode != 0
    assert not Path(plan.prep_root, ".prep.lock").exists()
    assert not Path(plan.prep_root, "PREP_COMPLETE").exists()


def test_script_guard_accepts_a_symlinked_work_prefix(config, plan, local_remote, tmp_path):
    bin_dir = _stub_bin(tmp_path)
    log = tmp_path / "stub.log"
    real = tmp_path / "real-root"
    real.mkdir()
    link = tmp_path / "linked-root"
    link.symlink_to(real)
    source_root = tr.source_bids_root_for(
        work_root=str(link), inventory_hash=INVENTORY_HASH
    )
    _write_source(Path(source_root), SUBJECT, SESSION, 2)
    runs = _runs_for(Path(source_root), SUBJECT, SESSION)
    linked_plan = build_t1_prep_plan(
        config=config,
        work_root=str(link),
        source_bids_root=source_root,
        inventory_hash=INVENTORY_HASH,
        subject=SUBJECT,
        session=SESSION,
        runs=runs,
        geometry_approval_id="geom-1",
        identity_approval_id="ident-1",
    )
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=linked_plan, work_root=str(link)
    )
    result = _run_script(script, tmp_path, bin_dir=bin_dir, log=log)
    assert result.returncode == 0, result.stderr
    assert Path(linked_plan.prep_root, "PREP_COMPLETE").is_file()


def test_script_guard_refuses_a_symlinked_escape_before_mkdir(
    config, plan, local_remote, tmp_path
):
    bin_dir = _stub_bin(tmp_path)
    log = tmp_path / "stub.log"
    outside = tmp_path / "outside"
    outside.mkdir()
    anat = Path(plan.prep_root).parent
    anat.parent.mkdir(parents=True, exist_ok=True)
    if anat.is_symlink() or anat.is_dir():
        anat.rmdir() if not anat.is_symlink() else anat.unlink()
    anat.symlink_to(outside)
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote)
    )
    result = _run_script(script, tmp_path, bin_dir=bin_dir, log=log)
    assert result.returncode != 0
    assert not (outside / ".fastsurfer_t1_prep").exists()
    assert "outside" in result.stderr


def test_single_run_script_copies_the_source(config, single_plan, local_remote, tmp_path):
    bin_dir = _stub_bin(tmp_path)
    log = tmp_path / "stub.log"
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=single_plan, work_root=str(local_remote)
    )
    result = _run_script(script, tmp_path, bin_dir=bin_dir, log=log)
    assert result.returncode == 0, result.stderr
    assert Path(single_plan.output_path).read_bytes() == Path(
        single_plan.source_paths[0]
    ).read_bytes()


# ---------------------------------------------------------------------------
# Preparation state
# ---------------------------------------------------------------------------


def test_load_state_of_an_absent_file_is_empty(tmp_path):
    path = tmp_path / "state.json"
    state = tr.load_t1_prep_state(path)
    assert state["records"] == {}
    assert len(state["state_hash"]) == 64
    assert not path.exists()


def test_save_and_load_state_round_trip(tmp_path):
    path = tmp_path / "nested" / "state.json"
    state = tr.load_t1_prep_state(path)
    state["records"]["k"] = {"phase": "planned", "plan_hash": "a" * 64}
    new_hash = tr.save_t1_prep_state(path, state, expected_state_hash="")
    loaded = tr.load_t1_prep_state(path)
    assert loaded["state_hash"] == new_hash
    assert loaded["records"]["k"]["phase"] == "planned"


def test_save_state_refuses_a_stale_expected_hash(tmp_path):
    path = tmp_path / "state.json"
    state = tr.load_t1_prep_state(path)
    tr.save_t1_prep_state(path, state, expected_state_hash="")
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.save_t1_prep_state(path, state, expected_state_hash="deadbeef")
    assert excinfo.value.code == "t1_prep_state_stale"


def test_load_state_refuses_a_tampered_document(tmp_path):
    path = tmp_path / "state.json"
    state = tr.load_t1_prep_state(path)
    state["records"]["k"] = {"phase": "planned"}
    tr.save_t1_prep_state(path, state, expected_state_hash="")
    document = json.loads(path.read_text(encoding="utf-8"))
    document["records"]["k"]["phase"] = "submitted"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.load_t1_prep_state(path)
    assert excinfo.value.code == "t1_prep_state_invalid"


def test_load_state_refuses_an_unknown_phase(tmp_path):
    path = tmp_path / "state.json"
    document = {"schema_version": 1, "records": {"k": {"phase": "weird"}}}
    document["state_hash"] = tr.hash_payload(document)
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.load_t1_prep_state(path)
    assert excinfo.value.code == "t1_prep_state_invalid"


def test_default_prep_state_path_is_confined(project):
    path = tr.default_prep_state_path(project, INVENTORY_HASH)
    assert path == (
        Path(project.root)
        / ".neuconn"
        / "fastsurfer"
        / "t1prep"
        / INVENTORY_HASH
        / "state.json"
    )


def test_default_prep_state_path_refuses_a_bad_hash(project):
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.default_prep_state_path(project, "nope")
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Two-phase submission
# ---------------------------------------------------------------------------


def _submit(config, plan, local_remote, state_path, conn, **kwargs):
    payload = {
        "state_path": state_path,
        "plan": plan,
        "config": config,
        "work_root": str(local_remote),
        "inventory_hash": INVENTORY_HASH,
        "prep_attempt_id": ATTEMPT,
        "approval_id": "appr-1",
    }
    payload.update(kwargs)
    return tr.submit_t1_prep(conn, **payload)


def test_submit_dry_run_touches_nothing(config, plan, local_remote, tmp_path):
    state_path = tmp_path / "state" / "state.json"
    outcome = _submit(
        config, plan, local_remote, state_path, ExplodingConnection(), dry_run=True
    )
    assert outcome.phase == "dry_run"
    assert outcome.dry_run is True
    assert outcome.script_text
    assert outcome.job_name == tr.t1_prep_job_name(plan, ATTEMPT)
    assert not state_path.exists()
    assert not state_path.parent.exists()


def test_submit_records_planned_then_submitted(config, plan, local_remote, tmp_path):
    state_path = tmp_path / "state.json"
    conn = ServiceFakeConnection(sbatch_responses=[("Submitted batch job 4242\n", "", 0)])
    outcome = _submit(config, plan, local_remote, state_path, conn)
    assert outcome.phase == "submitted"
    assert outcome.job_id == "4242"
    state = tr.load_t1_prep_state(state_path)
    record = state["records"][outcome.record_key]
    assert record["phase"] == "submitted"
    assert record["job_id"] == "4242"
    assert record["script_sha256"] == outcome.script_sha256
    assert record["approval_id"] == "appr-1"


def test_submit_persists_planned_before_the_upload(config, plan, local_remote, tmp_path):
    state_path = tmp_path / "state.json"
    conn = ServiceFakeConnection(sbatch_responses=[("Submitted batch job 1\n", "", 0)])
    seen = []
    original = conn.execute

    def spy(command, timeout=60):
        if "sha256sum" in command and state_path.exists():
            seen.append(tr.load_t1_prep_state(state_path)["records"])
        return original(command, timeout=timeout)

    conn.execute = spy  # type: ignore[assignment]
    _submit(config, plan, local_remote, state_path, conn)
    assert seen
    first = next(iter(seen[0].values()))
    assert first["phase"] in ("planned", "submitted")


def test_submit_voids_a_pre_sbatch_hash_failure(config, plan, local_remote, tmp_path):
    state_path = tmp_path / "state.json"
    conn = ServiceFakeConnection()
    conn.fail_sha_substrings = [".tmp"]
    with pytest.raises(ServiceRefusal) as excinfo:
        _submit(config, plan, local_remote, state_path, conn)
    assert excinfo.value.code == "t1_prep_script_hash_mismatch"
    record = tr.load_t1_prep_state(state_path)["records"][
        f"{plan.plan_hash}|{ATTEMPT}"
    ]
    assert record["phase"] == "voided"
    assert "pre-sbatch failure" in record["note"]
    assert not any(call.startswith("sbatch ") for call in conn.calls)


def test_submit_allows_a_new_attempt_after_a_void(config, plan, local_remote, tmp_path):
    state_path = tmp_path / "state.json"
    conn = ServiceFakeConnection()
    conn.fail_sha_substrings = [".tmp"]
    with pytest.raises(ServiceRefusal):
        _submit(config, plan, local_remote, state_path, conn)
    conn2 = ServiceFakeConnection(sbatch_responses=[("Submitted batch job 7\n", "", 0)])
    outcome = _submit(
        config, plan, local_remote, state_path, conn2, prep_attempt_id="p02"
    )
    assert outcome.phase == "submitted"
    assert outcome.record_key.endswith("|p02")


def test_submit_refuses_a_reused_attempt_id(config, plan, local_remote, tmp_path):
    state_path = tmp_path / "state.json"
    conn = ServiceFakeConnection(sbatch_responses=[("Submitted batch job 1\n", "", 0)])
    _submit(config, plan, local_remote, state_path, conn)
    with pytest.raises(ServiceRefusal) as excinfo:
        _submit(
            config,
            plan,
            local_remote,
            state_path,
            ServiceFakeConnection(),
            prep_attempt_id=ATTEMPT,
        )
    assert excinfo.value.code == "duplicate_submission"


def test_submit_refuses_a_reused_voided_attempt_id(config, plan, local_remote, tmp_path):
    state_path = tmp_path / "state.json"
    conn = ServiceFakeConnection()
    conn.fail_sha_substrings = [".tmp"]
    with pytest.raises(ServiceRefusal):
        _submit(config, plan, local_remote, state_path, conn)
    with pytest.raises(ServiceRefusal) as excinfo:
        _submit(config, plan, local_remote, state_path, ServiceFakeConnection())
    assert excinfo.value.code == "duplicate_submission"


def test_submit_refuses_a_second_active_attempt_for_the_same_plan(
    config, plan, local_remote, tmp_path
):
    state_path = tmp_path / "state.json"
    conn = ServiceFakeConnection(sbatch_responses=[("Submitted batch job 1\n", "", 0)])
    _submit(config, plan, local_remote, state_path, conn)
    with pytest.raises(ServiceRefusal) as excinfo:
        _submit(
            config,
            plan,
            local_remote,
            state_path,
            ServiceFakeConnection(),
            prep_attempt_id="p02",
        )
    assert excinfo.value.code == "duplicate_submission"


def test_submit_refuses_a_plan_from_another_inventory(config, plan, local_remote, tmp_path):
    state_path = tmp_path / "state.json"
    with pytest.raises(ServiceRefusal) as excinfo:
        _submit(
            config,
            plan,
            local_remote,
            state_path,
            ServiceFakeConnection(),
            inventory_hash="d" * 64,
        )
    assert excinfo.value.code == "t1_prep_plan_mismatch"


def test_submit_refuses_an_empty_approval(config, plan, local_remote, tmp_path):
    with pytest.raises(ServiceRefusal) as excinfo:
        _submit(
            config,
            plan,
            local_remote,
            tmp_path / "state.json",
            ServiceFakeConnection(),
            approval_id="  ",
        )
    assert excinfo.value.code == "service_input_invalid"


@pytest.mark.parametrize(
    "response",
    [
        RuntimeError("transport lost"),
        ("", "sbatch: error", 1),
        ("something unexpected\n", "", 0),
    ],
)
def test_submit_marks_uncertain_and_requires_reconciliation(
    config, plan, local_remote, tmp_path, response
):
    state_path = tmp_path / "state.json"
    conn = ServiceFakeConnection(sbatch_responses=[response])
    with pytest.raises(tr.T1PrepReconciliationRequired) as excinfo:
        _submit(config, plan, local_remote, state_path, conn)
    refusal = excinfo.value
    assert refusal.code == "t1_prep_reconciliation_required"
    assert refusal.outcome.phase == "uncertain"
    record = tr.load_t1_prep_state(state_path)["records"][f"{plan.plan_hash}|{ATTEMPT}"]
    assert record["phase"] == "uncertain"
    assert record["job_id"] == ""


def test_submit_never_resubmits_an_uncertain_attempt(config, plan, local_remote, tmp_path):
    state_path = tmp_path / "state.json"
    conn = ServiceFakeConnection(sbatch_responses=[RuntimeError("lost")])
    with pytest.raises(tr.T1PrepReconciliationRequired):
        _submit(config, plan, local_remote, state_path, conn)
    conn2 = ServiceFakeConnection(sbatch_responses=[("Submitted batch job 9\n", "", 0)])
    with pytest.raises(ServiceRefusal) as excinfo:
        _submit(config, plan, local_remote, state_path, conn2)
    assert excinfo.value.code == "duplicate_submission"
    assert not any(call.startswith("sbatch ") for call in conn2.calls)


def test_parse_sbatch_job_id():
    assert tr.parse_sbatch_job_id("Submitted batch job 12345\n") == "12345"
    assert tr.parse_sbatch_job_id("noise\nSubmitted batch job 7\n") == "7"
    assert tr.parse_sbatch_job_id("Submitted batch job abc\n") is None
    assert tr.parse_sbatch_job_id("") is None
    assert tr.parse_sbatch_job_id(None) is None


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------


def _uncertain_state(state_path, plan, attempt=ATTEMPT, planned_at="2026-01-02T03:04:05+00:00"):
    state = tr.load_t1_prep_state(state_path)
    state["records"][f"{plan.plan_hash}|{attempt}"] = {
        "record_key": f"{plan.plan_hash}|{attempt}",
        "plan_hash": plan.plan_hash,
        "session_id": plan.session_id,
        "subject": plan.subject,
        "session": plan.session,
        "prep_attempt_id": attempt,
        "phase": "uncertain",
        "job_id": "",
        "job_name": tr.t1_prep_job_name(plan, attempt),
        "script_path": "",
        "script_sha256": "",
        "approval_id": "appr-1",
        "planned_at": planned_at,
        "note": "",
    }
    expected = state["state_hash"] if state_path.exists() else ""
    tr.save_t1_prep_state(state_path, state, expected_state_hash=expected)
    return f"{plan.plan_hash}|{attempt}"


def test_reconcile_finds_the_job(config, plan, local_remote, tmp_path, auth, project):
    state_path = tmp_path / "state.json"
    key = _uncertain_state(state_path, plan)
    job_name = tr.t1_prep_job_name(plan, ATTEMPT)
    conn = ServiceFakeConnection(
        squeue_responses=[("", "", 0)],
        sacct_responses=[(f"4242|{job_name}|COMPLETED|shared_cpu|0:0\n", "", 0)],
    )
    outcome = tr.reconcile_t1_prep(
        conn,
        state_path=state_path,
        record_key=key,
        auth=auth,
        username="synth_analyst",
        project_id=project.id,
    )
    assert outcome.kind == "found"
    assert outcome.phase == "submitted"
    assert outcome.job_id == "4242"
    record = tr.load_t1_prep_state(state_path)["records"][key]
    assert record["phase"] == "submitted"
    assert record["job_id"] == "4242"


def test_reconcile_widens_the_window_backwards(config, plan, local_remote, tmp_path, auth, project):
    state_path = tmp_path / "state.json"
    key = _uncertain_state(state_path, plan, planned_at="2026-01-02T00:30:00+00:00")
    conn = ServiceFakeConnection(squeue_responses=[("", "", 0)], sacct_responses=[("", "", 0)])
    outcome = tr.reconcile_t1_prep(
        conn,
        state_path=state_path,
        record_key=key,
        auth=auth,
        username="synth_analyst",
        project_id=project.id,
    )
    assert outcome.kind == "absent_unconfirmed"
    assert outcome.sacct_starttime == "2026-01-01T00:30:00"
    sacct_call = next(call for call in conn.calls if call.startswith("sacct "))
    assert "-S 2026-01-01T00:30:00" in sacct_call


def test_reconcile_does_not_widen_the_epoch(config, plan, local_remote, tmp_path, auth, project):
    state_path = tmp_path / "state.json"
    key = _uncertain_state(state_path, plan, planned_at="not-a-timestamp")
    conn = ServiceFakeConnection(squeue_responses=[("", "", 0)], sacct_responses=[("", "", 0)])
    outcome = tr.reconcile_t1_prep(
        conn,
        state_path=state_path,
        record_key=key,
        auth=auth,
        username="synth_analyst",
        project_id=project.id,
    )
    assert outcome.plan_timestamp == "1970-01-01T00:00:00"
    assert outcome.sacct_starttime == "1970-01-01T00:00:00"


def test_reconcile_absent_without_a_decision_changes_nothing(
    config, plan, local_remote, tmp_path, auth, project
):
    state_path = tmp_path / "state.json"
    key = _uncertain_state(state_path, plan)
    before = state_path.read_bytes()
    conn = ServiceFakeConnection(squeue_responses=[("", "", 0)], sacct_responses=[("", "", 0)])
    outcome = tr.reconcile_t1_prep(
        conn,
        state_path=state_path,
        record_key=key,
        auth=auth,
        username="synth_analyst",
        project_id=project.id,
    )
    assert outcome.kind == "absent_unconfirmed"
    assert outcome.phase == "uncertain"
    assert state_path.read_bytes() == before


def test_reconcile_proven_absent_needs_an_admin(config, plan, local_remote, tmp_path, auth, project):
    state_path = tmp_path / "state.json"
    key = _uncertain_state(state_path, plan)
    conn = ServiceFakeConnection(squeue_responses=[("", "", 0)], sacct_responses=[("", "", 0)])
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.reconcile_t1_prep(
            conn,
            state_path=state_path,
            record_key=key,
            auth=auth,
            username="synth_analyst",
            project_id=project.id,
            operator_decision="proven_absent",
            approval_id="void-1",
        )
    assert excinfo.value.code == "approval_actor_forbidden"


def test_reconcile_proven_absent_needs_an_approval(config, plan, local_remote, tmp_path, auth, project):
    state_path = tmp_path / "state.json"
    key = _uncertain_state(state_path, plan)
    conn = ServiceFakeConnection(squeue_responses=[("", "", 0)], sacct_responses=[("", "", 0)])
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.reconcile_t1_prep(
            conn,
            state_path=state_path,
            record_key=key,
            auth=auth,
            username="synth_admin",
            project_id=project.id,
            operator_decision="proven_absent",
        )
    assert excinfo.value.code == "t1_prep_reconcile_approval_missing"


def test_reconcile_proven_absent_voids_the_record(config, plan, local_remote, tmp_path, auth, project):
    state_path = tmp_path / "state.json"
    key = _uncertain_state(state_path, plan)
    conn = ServiceFakeConnection(squeue_responses=[("", "", 0)], sacct_responses=[("", "", 0)])
    outcome = tr.reconcile_t1_prep(
        conn,
        state_path=state_path,
        record_key=key,
        auth=auth,
        username="synth_admin",
        project_id=project.id,
        operator_decision="proven_absent",
        approval_id="void-1",
    )
    assert outcome.kind == "voided"
    assert outcome.phase == "voided"
    record = tr.load_t1_prep_state(state_path)["records"][key]
    assert record["phase"] == "voided"
    assert "void-1" in record["note"]


def test_reconcile_refuses_a_failed_query(config, plan, local_remote, tmp_path, auth, project):
    state_path = tmp_path / "state.json"
    key = _uncertain_state(state_path, plan)
    conn = ServiceFakeConnection(squeue_responses=[("", "", 0)], sacct_responses=[("", "boom", 3)])
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.reconcile_t1_prep(
            conn,
            state_path=state_path,
            record_key=key,
            auth=auth,
            username="synth_admin",
            project_id=project.id,
            operator_decision="proven_absent",
            approval_id="void-1",
        )
    assert excinfo.value.code == "t1_prep_reconcile_query_failed"
    assert tr.load_t1_prep_state(state_path)["records"][key]["phase"] == "uncertain"


def test_reconcile_refuses_ambiguous_matches(config, plan, local_remote, tmp_path, auth, project):
    state_path = tmp_path / "state.json"
    key = _uncertain_state(state_path, plan)
    job_name = tr.t1_prep_job_name(plan, ATTEMPT)
    conn = ServiceFakeConnection(
        squeue_responses=[("", "", 0)],
        sacct_responses=[
            (
                f"1|{job_name}|COMPLETED|shared_cpu|0:0\n2|{job_name}|FAILED|shared_cpu|1:0\n",
                "",
                0,
            )
        ],
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.reconcile_t1_prep(
            conn,
            state_path=state_path,
            record_key=key,
            auth=auth,
            username="synth_admin",
            project_id=project.id,
        )
    assert excinfo.value.code == "t1_prep_reconcile_ambiguous"


def test_reconcile_of_a_resolved_record_makes_no_remote_call(
    config, plan, local_remote, tmp_path, auth, project
):
    state_path = tmp_path / "state.json"
    key = _uncertain_state(state_path, plan)
    state = tr.load_t1_prep_state(state_path)
    state["records"][key]["phase"] = "submitted"
    state["records"][key]["job_id"] = "1"
    tr.save_t1_prep_state(state_path, state, expected_state_hash=state["state_hash"])
    conn = ServiceFakeConnection()
    outcome = tr.reconcile_t1_prep(
        conn,
        state_path=state_path,
        record_key=key,
        auth=auth,
        username="synth_analyst",
        project_id=project.id,
    )
    assert outcome.kind == "not_unconfirmed"
    assert conn.calls == []


def test_reconcile_refuses_an_unknown_record(tmp_path, auth, project):
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.reconcile_t1_prep(
            ServiceFakeConnection(),
            state_path=tmp_path / "state.json",
            record_key="missing",
            auth=auth,
            username="synth_analyst",
            project_id=project.id,
        )
    assert excinfo.value.code == "t1_prep_record_missing"


def test_reconcile_refuses_an_unknown_decision(config, plan, local_remote, tmp_path, auth, project):
    state_path = tmp_path / "state.json"
    key = _uncertain_state(state_path, plan)
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.reconcile_t1_prep(
            ServiceFakeConnection(),
            state_path=state_path,
            record_key=key,
            auth=auth,
            username="synth_analyst",
            project_id=project.id,
            operator_decision="maybe",
        )
    assert excinfo.value.code == "service_input_invalid"


@pytest.mark.parametrize("margin", [-1, 721, "24", True])
def test_reconcile_refuses_a_bad_margin(config, plan, local_remote, tmp_path, auth, project, margin):
    state_path = tmp_path / "state.json"
    key = _uncertain_state(state_path, plan)
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.reconcile_t1_prep(
            ServiceFakeConnection(),
            state_path=state_path,
            record_key=key,
            auth=auth,
            username="synth_analyst",
            project_id=project.id,
            window_margin_hours=margin,
        )
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Evidence collection
# ---------------------------------------------------------------------------


def _executed_plan(config, plan, local_remote, tmp_path):
    bin_dir = _stub_bin(tmp_path)
    log = tmp_path / "stub.log"
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote)
    )
    result = _run_script(script, tmp_path, bin_dir=bin_dir, log=log)
    assert result.returncode == 0, result.stderr
    return plan


def _evidence_connection(plan):
    files = {}
    for path in list(plan.source_paths) + [plan.output_path]:
        files[path] = Path(path).read_bytes()
    for name in ("flirt_version.txt", "output.sha256", "PREP_COMPLETE"):
        candidate = Path(plan.prep_root) / name
        if candidate.is_file():
            files[posixpath_join(plan.prep_root, name)] = candidate.read_bytes()
    return ServiceFakeConnection(
        files=files,
        sacct_responses=[("12345|fs_t1p|COMPLETED|shared_cpu|0:0\n", "", 0)],
        squeue_responses=[("", "", 1)],
    )


def _submitted_state(plan, attempt=ATTEMPT, phase="submitted", job_id="12345"):
    key = f"{plan.plan_hash}|{attempt}"
    return {
        "schema_version": 1,
        "records": {
            key: {
                "record_key": key,
                "plan_hash": plan.plan_hash,
                "session_id": plan.session_id,
                "subject": plan.subject,
                "session": plan.session,
                "prep_attempt_id": attempt,
                "phase": phase,
                "job_id": job_id,
                "job_name": tr.t1_prep_job_name(plan, attempt),
                "script_path": "",
                "script_sha256": "",
                "approval_id": "appr-1",
                "planned_at": "2026-01-01T00:00:00+00:00",
                "note": "",
            }
        },
    }


def test_collect_evidence_returns_a_verified_t1_input(
    config, plan, local_remote, tmp_path
):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    state = _submitted_state(plan)
    result = tr.collect_and_verify_t1_evidence(
        conn,
        plan=plan,
        state=state,
        record_key=f"{plan.plan_hash}|{ATTEMPT}",
        pipeline_version="2.6.1",
    )
    assert result.session_id == plan.session_id
    assert result.t1_input.average_sha256 == sha256_path(Path(plan.output_path))
    assert result.t1_input.pipeline_version == "2.6.1"
    assert result.remote_hashes[plan.output_path] == result.t1_input.average_sha256
    assert result.to_dict()["plan_hash"] == plan.plan_hash


def test_collect_evidence_refuses_an_unconfirmed_record(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    state = _submitted_state(plan, phase="uncertain", job_id="")
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.collect_and_verify_t1_evidence(
            conn, plan=plan, state=state, record_key=f"{plan.plan_hash}|{ATTEMPT}",
            pipeline_version="2.6.1",
        )
    assert excinfo.value.code == "t1_prep_unconfirmed"


def test_collect_evidence_refuses_a_missing_record(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.collect_and_verify_t1_evidence(
            conn, plan=plan, state={"schema_version": 1, "records": {}},
            record_key="missing", pipeline_version="2.6.1",
        )
    assert excinfo.value.code == "t1_prep_unconfirmed"


def test_collect_evidence_refuses_a_plan_mismatch(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    state = _submitted_state(plan)
    state["records"][f"{plan.plan_hash}|{ATTEMPT}"]["plan_hash"] = "d" * 64
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.collect_and_verify_t1_evidence(
            conn, plan=plan, state=state, record_key=f"{plan.plan_hash}|{ATTEMPT}",
            pipeline_version="2.6.1",
        )
    assert excinfo.value.code == "t1_prep_unconfirmed"


def test_collect_evidence_refuses_a_running_job(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    conn.sacct_responses = [("12345|fs_t1p|RUNNING|shared_cpu|0:0\n", "", 0)]
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.collect_and_verify_t1_evidence(
            conn, plan=plan, state=_submitted_state(plan),
            record_key=f"{plan.plan_hash}|{ATTEMPT}", pipeline_version="2.6.1",
        )
    assert excinfo.value.code == "t1_prep_not_completed"


def test_collect_evidence_refuses_an_absent_sacct_row(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    conn.sacct_responses = [("", "", 0)]
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.collect_and_verify_t1_evidence(
            conn, plan=plan, state=_submitted_state(plan),
            record_key=f"{plan.plan_hash}|{ATTEMPT}", pipeline_version="2.6.1",
        )
    assert excinfo.value.code == "t1_prep_not_completed"


def test_collect_evidence_refuses_a_still_queued_job(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    conn.squeue_responses = [("12345|PENDING|fs_t1p|shared_cpu|synthuser\n", "", 0)]
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.collect_and_verify_t1_evidence(
            conn, plan=plan, state=_submitted_state(plan),
            record_key=f"{plan.plan_hash}|{ATTEMPT}", pipeline_version="2.6.1",
        )
    assert excinfo.value.code == "t1_prep_still_running"


def test_collect_evidence_refuses_a_present_lock(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    conn.dirs.append(posixpath_join(plan.prep_root, ".prep.lock"))
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.collect_and_verify_t1_evidence(
            conn, plan=plan, state=_submitted_state(plan),
            record_key=f"{plan.plan_hash}|{ATTEMPT}", pipeline_version="2.6.1",
        )
    assert excinfo.value.code == "t1_prep_lock_present"


def test_collect_evidence_refuses_a_missing_marker(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    del conn.files[posixpath_join(plan.prep_root, "PREP_COMPLETE")]
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.collect_and_verify_t1_evidence(
            conn, plan=plan, state=_submitted_state(plan),
            record_key=f"{plan.plan_hash}|{ATTEMPT}", pipeline_version="2.6.1",
        )
    assert excinfo.value.code == "t1_prep_marker_missing"


def test_collect_evidence_refuses_an_empty_tool_version(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    conn.files[posixpath_join(plan.prep_root, "flirt_version.txt")] = b"\n\n"
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.collect_and_verify_t1_evidence(
            conn, plan=plan, state=_submitted_state(plan),
            record_key=f"{plan.plan_hash}|{ATTEMPT}", pipeline_version="2.6.1",
        )
    assert excinfo.value.code == "t1_prep_tool_version_missing"


def test_collect_evidence_refuses_a_tampered_output_record(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    conn.files[posixpath_join(plan.prep_root, "output.sha256")] = b"0" * 64 + b"  x\n"
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.collect_and_verify_t1_evidence(
            conn, plan=plan, state=_submitted_state(plan),
            record_key=f"{plan.plan_hash}|{ATTEMPT}", pipeline_version="2.6.1",
        )
    assert excinfo.value.code == "t1_prep_output_hash_record_mismatch"


def test_collect_evidence_refuses_a_changed_remote_output(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    conn.files[plan.output_path] = b"tampered-output"
    with pytest.raises(ServiceRefusal):
        tr.collect_and_verify_t1_evidence(
            conn, plan=plan, state=_submitted_state(plan),
            record_key=f"{plan.plan_hash}|{ATTEMPT}", pipeline_version="2.6.1",
        )


def test_collect_evidence_refuses_a_missing_source_hash(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    conn.omit_sha_substrings = [plan.source_paths[0]]
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.collect_and_verify_t1_evidence(
            conn, plan=plan, state=_submitted_state(plan),
            record_key=f"{plan.plan_hash}|{ATTEMPT}", pipeline_version="2.6.1",
        )
    assert excinfo.value.code == "t1_remote_hash_missing"


def test_collect_evidence_of_a_single_run_copy(config, single_plan, local_remote, tmp_path):
    _executed_plan(config, single_plan, local_remote, tmp_path)
    conn = _evidence_connection(single_plan)
    result = tr.collect_and_verify_t1_evidence(
        conn,
        plan=single_plan,
        state=_submitted_state(single_plan),
        record_key=f"{single_plan.plan_hash}|{ATTEMPT}",
        pipeline_version="2.6.1",
    )
    assert result.t1_input.single_run_exception is not None
    assert result.t1_input.average_sha256 == single_plan.runs[0].sha256


# ---------------------------------------------------------------------------
# Verified bundle
# ---------------------------------------------------------------------------


def _result(config, plan, local_remote, tmp_path):
    _executed_plan(config, plan, local_remote, tmp_path)
    conn = _evidence_connection(plan)
    return tr.collect_and_verify_t1_evidence(
        conn,
        plan=plan,
        state=_submitted_state(plan),
        record_key=f"{plan.plan_hash}|{ATTEMPT}",
        pipeline_version="2.6.1",
    )


def test_bundle_round_trip(config, plan, local_remote, tmp_path):
    result = _result(config, plan, local_remote, tmp_path)
    path = tmp_path / "bundle.json"
    bundle_hash = tr.save_verified_t1_bundle(
        path, inventory_hash=INVENTORY_HASH, results=[result], now="2026-01-01T00:00:00+00:00"
    )
    assert len(bundle_hash) == 64
    loaded = tr.load_verified_t1_bundle(
        path,
        expected_inventory_hash=INVENTORY_HASH,
        local_bids_root=Path(plan.source_bids_root),
    )
    assert set(loaded) == {plan.session_id}
    assert loaded[plan.session_id].average_sha256 == result.t1_input.average_sha256


def test_bundle_save_is_idempotent_for_identical_content(
    config, plan, local_remote, tmp_path
):
    result = _result(config, plan, local_remote, tmp_path)
    path = tmp_path / "bundle.json"
    first = tr.save_verified_t1_bundle(
        path, inventory_hash=INVENTORY_HASH, results=[result], now="2026-01-01T00:00:00+00:00"
    )
    second = tr.save_verified_t1_bundle(
        path, inventory_hash=INVENTORY_HASH, results=[result], now="2026-01-01T00:00:00+00:00"
    )
    assert first == second


def test_bundle_refuses_a_conflicting_overwrite(config, plan, local_remote, tmp_path):
    result = _result(config, plan, local_remote, tmp_path)
    path = tmp_path / "bundle.json"
    tr.save_verified_t1_bundle(
        path, inventory_hash=INVENTORY_HASH, results=[result], now="2026-01-01T00:00:00+00:00"
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.save_verified_t1_bundle(
            path, inventory_hash=INVENTORY_HASH, results=[result], now="2026-02-02T00:00:00+00:00"
        )
    assert excinfo.value.code == "t1_bundle_conflict"
    tr.save_verified_t1_bundle(
        path,
        inventory_hash=INVENTORY_HASH,
        results=[result],
        now="2026-02-02T00:00:00+00:00",
        replace_bundle=True,
    )


def test_bundle_load_refuses_a_missing_file(tmp_path):
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.load_verified_t1_bundle(
            tmp_path / "absent.json",
            expected_inventory_hash=INVENTORY_HASH,
            local_bids_root=tmp_path,
        )
    assert excinfo.value.code == "t1_bundle_missing"


def test_bundle_load_refuses_a_tampered_bundle(config, plan, local_remote, tmp_path):
    result = _result(config, plan, local_remote, tmp_path)
    path = tmp_path / "bundle.json"
    tr.save_verified_t1_bundle(
        path, inventory_hash=INVENTORY_HASH, results=[result], now="2026-01-01T00:00:00+00:00"
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    document["entries"][plan.session_id]["plan_hash"] = "d" * 64
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.load_verified_t1_bundle(
            path,
            expected_inventory_hash=INVENTORY_HASH,
            local_bids_root=Path(plan.source_bids_root),
        )
    assert excinfo.value.code == "t1_bundle_invalid"


def test_bundle_load_refuses_another_inventory(config, plan, local_remote, tmp_path):
    result = _result(config, plan, local_remote, tmp_path)
    path = tmp_path / "bundle.json"
    tr.save_verified_t1_bundle(
        path, inventory_hash=INVENTORY_HASH, results=[result], now="2026-01-01T00:00:00+00:00"
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.load_verified_t1_bundle(
            path,
            expected_inventory_hash="d" * 64,
            local_bids_root=Path(plan.source_bids_root),
        )
    assert excinfo.value.code == "t1_bundle_inventory_mismatch"


def test_bundle_load_refuses_a_changed_local_source(config, plan, local_remote, tmp_path):
    result = _result(config, plan, local_remote, tmp_path)
    path = tmp_path / "bundle.json"
    tr.save_verified_t1_bundle(
        path, inventory_hash=INVENTORY_HASH, results=[result], now="2026-01-01T00:00:00+00:00"
    )
    Path(plan.source_paths[0]).write_bytes(b"changed-after-verification")
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.load_verified_t1_bundle(
            path,
            expected_inventory_hash=INVENTORY_HASH,
            local_bids_root=Path(plan.source_bids_root),
        )
    assert excinfo.value.code == "t1_bundle_source_changed"


def test_bundle_load_checks_the_expected_source_hashes(config, plan, local_remote, tmp_path):
    result = _result(config, plan, local_remote, tmp_path)
    path = tmp_path / "bundle.json"
    tr.save_verified_t1_bundle(
        path, inventory_hash=INVENTORY_HASH, results=[result], now="2026-01-01T00:00:00+00:00"
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.load_verified_t1_bundle(
            path,
            expected_inventory_hash=INVENTORY_HASH,
            local_bids_root=Path(plan.source_bids_root),
            expected_source_hashes={plan.session_id: ("0" * 64,)},
        )
    assert excinfo.value.code == "t1_bundle_source_changed"


# ---------------------------------------------------------------------------
# Stale lock release
# ---------------------------------------------------------------------------


def _lock_connection(plan, token):
    lock_dir = posixpath_join(plan.prep_root, ".prep.lock")
    owner = posixpath_join(lock_dir, "owner.json")
    return ServiceFakeConnection(
        files={owner: json.dumps({"owner_token": token}).encode("utf-8")},
        dirs=[lock_dir],
    )


def test_release_stale_prep_lock_requires_an_admin(config, plan, local_remote, auth, project):
    conn = _lock_connection(plan, plan.plan_hash)
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.release_stale_prep_lock(
            conn,
            work_root=str(local_remote),
            inventory_hash=INVENTORY_HASH,
            prep_root=plan.prep_root,
            expected_owner_token=plan.plan_hash,
            approval_id="rel-1",
            auth=auth,
            username="synth_analyst",
            project_id=project.id,
            reason="synthetic stale lock release",
        )
    assert excinfo.value.code == "approval_actor_forbidden"


def test_release_stale_prep_lock_requires_a_reason(config, plan, local_remote, auth, project):
    conn = _lock_connection(plan, plan.plan_hash)
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.release_stale_prep_lock(
            conn,
            work_root=str(local_remote),
            inventory_hash=INVENTORY_HASH,
            prep_root=plan.prep_root,
            expected_owner_token=plan.plan_hash,
            approval_id="rel-1",
            auth=auth,
            username="synth_admin",
            project_id=project.id,
            reason="short",
        )
    assert excinfo.value.code == "approval_reason_too_short"


def test_release_stale_prep_lock_refuses_a_token_mismatch(config, plan, local_remote, auth, project):
    conn = _lock_connection(plan, "someone-else")
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.release_stale_prep_lock(
            conn,
            work_root=str(local_remote),
            inventory_hash=INVENTORY_HASH,
            prep_root=plan.prep_root,
            expected_owner_token=plan.plan_hash,
            approval_id="rel-1",
            auth=auth,
            username="synth_admin",
            project_id=project.id,
            reason="synthetic stale lock release",
        )
    assert excinfo.value.code == "t1_prep_lock_owner_mismatch"


def test_release_stale_prep_lock_refuses_a_missing_owner(config, plan, local_remote, auth, project):
    conn = ServiceFakeConnection(dirs=[posixpath_join(plan.prep_root, ".prep.lock")])
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.release_stale_prep_lock(
            conn,
            work_root=str(local_remote),
            inventory_hash=INVENTORY_HASH,
            prep_root=plan.prep_root,
            expected_owner_token=plan.plan_hash,
            approval_id="rel-1",
            auth=auth,
            username="synth_admin",
            project_id=project.id,
            reason="synthetic stale lock release",
        )
    assert excinfo.value.code == "t1_prep_lock_owner_mismatch"


def test_release_stale_prep_lock_refuses_a_foreign_prep_root(config, plan, local_remote, auth, project):
    conn = _lock_connection(plan, plan.plan_hash)
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.release_stale_prep_lock(
            conn,
            work_root=str(local_remote),
            inventory_hash="d" * 64,
            prep_root=plan.prep_root,
            expected_owner_token=plan.plan_hash,
            approval_id="rel-1",
            auth=auth,
            username="synth_admin",
            project_id=project.id,
            reason="synthetic stale lock release",
        )
    assert excinfo.value.code == "t1_prep_path_refused"


def test_release_stale_prep_lock_uses_rm_and_rmdir_only(config, plan, local_remote, auth, project):
    conn = _lock_connection(plan, plan.plan_hash)
    result = tr.release_stale_prep_lock(
        conn,
        work_root=str(local_remote),
        inventory_hash=INVENTORY_HASH,
        prep_root=plan.prep_root,
        expected_owner_token=plan.plan_hash,
        approval_id="rel-1",
        auth=auth,
        username="synth_admin",
        project_id=project.id,
        reason="synthetic stale lock release",
    )
    assert result["released"] is True
    assert result["released_by"] == "synth_admin"
    assert any(call.startswith("rm -- ") for call in conn.calls)
    assert any(call.startswith("rmdir -- ") for call in conn.calls)
    assert all("rm -rf" not in call for call in conn.calls)


def test_release_stale_prep_lock_reports_a_failed_rmdir(config, plan, local_remote, auth, project):
    conn = _lock_connection(plan, plan.plan_hash)
    conn.rmdir_failure = True
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.release_stale_prep_lock(
            conn,
            work_root=str(local_remote),
            inventory_hash=INVENTORY_HASH,
            prep_root=plan.prep_root,
            expected_owner_token=plan.plan_hash,
            approval_id="rel-1",
            auth=auth,
            username="synth_admin",
            project_id=project.id,
            reason="synthetic stale lock release",
        )
    assert excinfo.value.code == "t1_prep_lock_still_present"


# ---------------------------------------------------------------------------
# Cross-cutting
# ---------------------------------------------------------------------------


def test_no_executed_command_ever_uses_rm_rf(config, plan, local_remote, tmp_path, auth, project):
    state_path = tmp_path / "state.json"
    conn = ServiceFakeConnection(sbatch_responses=[("Submitted batch job 1\n", "", 0)])
    _submit(config, plan, local_remote, state_path, conn)
    key = _uncertain_state(state_path, plan, attempt="p02")
    reconcile_conn = ServiceFakeConnection(
        squeue_responses=[("", "", 0)], sacct_responses=[("", "", 0)]
    )
    tr.reconcile_t1_prep(
        reconcile_conn,
        state_path=state_path,
        record_key=key,
        auth=auth,
        username="synth_analyst",
        project_id=project.id,
    )
    lock_conn = _lock_connection(plan, plan.plan_hash)
    tr.release_stale_prep_lock(
        lock_conn,
        work_root=str(local_remote),
        inventory_hash=INVENTORY_HASH,
        prep_root=plan.prep_root,
        expected_owner_token=plan.plan_hash,
        approval_id="rel-1",
        auth=auth,
        username="synth_admin",
        project_id=project.id,
        reason="synthetic stale lock release",
    )
    for connection in (conn, reconcile_conn, lock_conn):
        assert all("rm -rf" not in call for call in connection.calls)


def test_module_import_loads_no_ui_transport_or_subprocess():
    script = (
        "import sys; sys.path[:0] = [%r, %r]\n"
        "import neuconn_app.utils.fastsurfer_t1_runner\n"
        "bad = [name for name in ('streamlit', 'paramiko', 'subprocess')"
        " if name in sys.modules]\n"
        "assert not bad, bad\n"
        "print('clean')\n"
    ) % (str(REPO_ROOT), str(REPO_ROOT / "neuconn_app"))
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, cwd=str(REPO_ROOT)
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout


def test_check_script_syntax_detects_a_broken_script():
    assert tr.check_script_syntax("#!/bin/bash\nset -e\n") is True
    assert tr.check_script_syntax("#!/bin/bash\nif [ ; then\n") is False


def test_base64_chunk_size_stays_below_the_argument_limit():
    encoded = base64.b64encode(b"x" * tr.BASE64_CHUNK_BYTES).decode("ascii")
    assert len(encoded) < 100_000


# ---------------------------------------------------------------------------
# Remote SLURM log directory pre-creation (stage 2b-i review fix)
# ---------------------------------------------------------------------------


def _staged_output_parent(script: str) -> str:
    line = next(
        item for item in script.splitlines() if item.startswith("#SBATCH --output=")
    )
    return line.split("=", 1)[1].rsplit("/", 1)[0]


def test_submit_creates_the_remote_log_dir_before_sbatch(config, plan, local_remote, tmp_path):
    state_path = tmp_path / "state.json"
    logs_dir = posixpath_join(plan.prep_root, "logs")
    seen = {}

    def on_sbatch(conn, command):
        seen["logs_exists"] = logs_dir in conn.dirs
        seen["staged_output_parent"] = _staged_output_parent(
            conn.files[
                posixpath_join(
                    str(local_remote),
                    "fastsurfer",
                    "t1prep",
                    INVENTORY_HASH,
                    "staging",
                    plan.plan_hash,
                    ATTEMPT,
                    "t1prep.sh",
                )
            ].decode("utf-8")
        )

    conn = ServiceFakeConnection(
        sbatch_responses=[("Submitted batch job 4242\n", "", 0)], on_sbatch=on_sbatch
    )
    outcome = _submit(config, plan, local_remote, state_path, conn)
    assert outcome.phase == "submitted"
    assert seen["logs_exists"] is True
    assert seen["staged_output_parent"] == logs_dir


def test_submit_voids_when_the_log_dir_cannot_be_created(
    config, plan, local_remote, tmp_path
):
    state_path = tmp_path / "state.json"
    conn = ServiceFakeConnection(sbatch_responses=[("Submitted batch job 1\n", "", 0)])
    conn.fail_mkdir_substrings = [posixpath_join(plan.prep_root, "logs")]
    from neuconn_app.utils.fastsurfer_refusals import AdapterRefused

    with pytest.raises(AdapterRefused) as excinfo:
        _submit(config, plan, local_remote, state_path, conn)
    assert "adapter_remote_write_failed" in {item.code for item in excinfo.value.refusals}
    record = tr.load_t1_prep_state(state_path)["records"][f"{plan.plan_hash}|{ATTEMPT}"]
    assert record["phase"] == "voided"
    assert "pre-sbatch failure" in record["note"]
    assert not any(call.startswith("sbatch ") for call in conn.calls)


def test_script_runs_when_prep_root_and_logs_already_exist(
    config, plan, local_remote, tmp_path
):
    bin_dir = _stub_bin(tmp_path)
    log = tmp_path / "stub.log"
    Path(plan.prep_root, "logs").mkdir(parents=True, exist_ok=True)
    script = tr.render_t1_prep_slurm_script(
        config=config, plan=plan, work_root=str(local_remote)
    )
    result = _run_script(script, tmp_path, bin_dir=bin_dir, log=log)
    assert result.returncode == 0, result.stderr
    assert Path(plan.prep_root, "PREP_COMPLETE").is_file()
    assert not Path(plan.prep_root, ".prep.lock").exists()


# ---------------------------------------------------------------------------
# Upload preflight size cap (stage 2b-i review fix)
# ---------------------------------------------------------------------------


def test_upload_refuses_a_file_above_the_cap_before_any_remote_call(
    config, plan, local_remote
):
    args = _upload_args(config, None, plan, local_remote)
    conn = ServiceFakeConnection()
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.upload_t1_sources(conn, max_file_bytes=1, **args)
    assert excinfo.value.code == "t1_source_too_large"
    assert excinfo.value.details["max_file_bytes"] == 1
    assert excinfo.value.details["size_bytes"] > 1
    assert conn.calls == []
    assert conn.uploads == []


def test_upload_cap_applies_to_the_last_item_too(config, plan, local_remote, tmp_path):
    source_root = tr.source_bids_root_for(
        work_root=str(local_remote), inventory_hash=INVENTORY_HASH
    )
    local_bids = tmp_path / "cap-bids"
    anat = local_bids / SUBJECT / SESSION / "anat"
    anat.mkdir(parents=True)
    small = f"{SUBJECT}_{SESSION}_run-01_T1w.nii.gz"
    big = f"{SUBJECT}_{SESSION}_run-02_T1w.nii.gz"
    (anat / small).write_bytes(b"tiny")
    (anat / big).write_bytes(b"x" * 4096)
    runs = tuple(
        run.with_hash(sha256_path(local_bids / run.relative_path))
        for run in enumerate_t1_runs(bids_root=local_bids, subject=SUBJECT, session=SESSION)
    )
    conn = ServiceFakeConnection()
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.upload_t1_sources(
            conn,
            local_bids_root=local_bids,
            items=(tr.T1UploadItem(subject=SUBJECT, session=SESSION, runs=runs),),
            work_root=str(local_remote),
            source_bids_root=source_root,
            max_file_bytes=2048,
        )
    assert excinfo.value.code == "t1_source_too_large"
    assert conn.calls == []
    assert conn.uploads == []


@pytest.mark.parametrize("cap", [True, "1024", 1.5, None, 0, -1])
def test_upload_refuses_a_malformed_cap(config, plan, local_remote, cap):
    args = _upload_args(config, None, plan, local_remote)
    conn = ServiceFakeConnection()
    with pytest.raises(ServiceRefusal) as excinfo:
        tr.upload_t1_sources(conn, max_file_bytes=cap, **args)
    assert excinfo.value.code == "service_input_invalid"
    assert conn.calls == []


def test_upload_under_the_cap_succeeds(config, plan, local_remote):
    args = _upload_args(config, None, plan, local_remote)
    conn = ServiceFakeConnection()
    report = tr.upload_t1_sources(conn, max_file_bytes=1024 * 1024, **args)
    assert report.remote_sha_verified is True


def test_default_max_file_bytes_is_512_mib():
    assert tr.DEFAULT_MAX_FILE_BYTES == 512 * 1024 * 1024
