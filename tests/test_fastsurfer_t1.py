"""Stage-2a tests for the T1 work-copy preparation plan and its evidence.

Everything is synthetic and the **original BIDS tree is never written to**: the
tests assert that every write target of a rendered plan lives under the
isolated preparation work copy.
"""

from __future__ import annotations

import posixpath
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import fastsurfer_t1 as t1  # noqa: E402
from neuconn_app.utils.fastsurfer_spec import SingleRunException  # noqa: E402
from tests.fastsurfer_adapter_fixtures import (  # noqa: E402
    SYNTH_INVENTORY_HASH,
    SYNTH_PREP_BIDS_ROOT,
    SYNTH_REMOTE_BIDS,
    SYNTH_WORK_ROOT,
    adaptive_config,
    adaptive_dag,
    adaptive_spec,
    make_bids_tree,
)


def _codes(exc) -> set:
    return set(exc.codes)


def _runs(tmp_path, *, runs=2, subject="sub-001", session="ses-01"):
    make_bids_tree(tmp_path, {subject: (session,)}, runs=runs)
    enumerated = t1.enumerate_t1_runs(
        bids_root=tmp_path, subject=subject, session=session, hash_file=t1.sha256_path
    )
    return tuple(run.with_identity(status="approved") for run in enumerated)


def _plan(tmp_path, **kwargs):
    runs = kwargs.pop("runs", None) or _runs(tmp_path)
    return t1.build_t1_prep_plan(
        config=kwargs.pop("config", None) or adaptive_config(),
        work_root=SYNTH_WORK_ROOT,
        source_bids_root=SYNTH_REMOTE_BIDS,
        inventory_hash=SYNTH_INVENTORY_HASH,
        subject="sub-001",
        session="ses-01",
        runs=runs,
        geometry_approval_id="geom-1",
        identity_approval_id="ident-1",
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Enumeration
# ---------------------------------------------------------------------------


def test_enumerate_runs_is_sorted_and_named(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01",)}, runs=2)
    runs = t1.enumerate_t1_runs(bids_root=tmp_path, subject="sub-001", session="ses-01")
    assert [run.run_id for run in runs] == ["run-01", "run-02"]
    assert runs[0].relative_path == (
        "sub-001/ses-01/anat/sub-001_ses-01_run-01_T1w.nii.gz"
    )


def test_enumerate_runs_hashes_with_the_injected_hasher(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01",)}, runs=1)
    runs = t1.enumerate_t1_runs(
        bids_root=tmp_path, subject="sub-001", session="ses-01",
        hash_file=t1.sha256_path,
    )
    assert len(runs[0].sha256) == 64


def test_enumerate_runs_leaves_hashes_empty_without_a_hasher(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01",)}, runs=1)
    runs = t1.enumerate_t1_runs(bids_root=tmp_path, subject="sub-001", session="ses-01")
    assert runs[0].sha256 == ""


def test_enumerate_runs_ignores_non_t1w_and_hidden_files(tmp_path):
    make_bids_tree(tmp_path, {"sub-001": ("ses-01",)}, runs=1)
    anat = tmp_path / "sub-001" / "ses-01" / "anat"
    (anat / "sub-001_ses-01_T2w.nii.gz").write_bytes(b"t2")
    (anat / ".hidden_T1w.nii.gz").write_bytes(b"hidden")
    runs = t1.enumerate_t1_runs(bids_root=tmp_path, subject="sub-001", session="ses-01")
    assert len(runs) == 1


def test_enumerate_runs_uses_an_ordinal_when_no_run_entity_exists(tmp_path):
    anat = tmp_path / "sub-001" / "ses-01" / "anat"
    anat.mkdir(parents=True)
    (anat / "sub-001_ses-01_T1w.nii.gz").write_bytes(b"x")
    runs = t1.enumerate_t1_runs(bids_root=tmp_path, subject="sub-001", session="ses-01")
    assert runs[0].run_id == "run-01"


def test_enumerate_runs_refuses_a_duplicate_run_id(tmp_path):
    anat = tmp_path / "sub-001" / "ses-01" / "anat"
    anat.mkdir(parents=True)
    (anat / "sub-001_ses-01_run-01_T1w.nii").write_bytes(b"a")
    (anat / "sub-001_ses-01_run-01_T1w.nii.gz").write_bytes(b"b")
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.enumerate_t1_runs(bids_root=tmp_path, subject="sub-001", session="ses-01")
    assert "t1_run_duplicate_id" in _codes(excinfo.value)


def test_enumerate_runs_refuses_an_absent_anat_directory(tmp_path):
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.enumerate_t1_runs(bids_root=tmp_path, subject="sub-001", session="ses-01")
    assert "t1_runs_absent" in _codes(excinfo.value)


def test_enumerate_runs_refuses_a_session_without_t1w(tmp_path):
    (tmp_path / "sub-001" / "ses-01" / "anat").mkdir(parents=True)
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.enumerate_t1_runs(bids_root=tmp_path, subject="sub-001", session="ses-01")
    assert "t1_runs_absent" in _codes(excinfo.value)


def test_identify_run_case():
    make = t1.T1RunFile
    assert t1.identify_run_case([]) == "none"
    assert t1.identify_run_case([make("run-01", "a", "a")]) == "single"
    assert (
        t1.identify_run_case([make("run-01", "a", "a"), make("run-02", "b", "b")])
        == "multi"
    )


# ---------------------------------------------------------------------------
# Work-copy layout and BIDS immutability
# ---------------------------------------------------------------------------


def test_prep_bids_root_is_under_the_work_root():
    root = t1.prep_bids_root_for(
        work_root=SYNTH_WORK_ROOT, inventory_hash=SYNTH_INVENTORY_HASH
    )
    assert root == SYNTH_PREP_BIDS_ROOT
    assert root.startswith(SYNTH_WORK_ROOT + "/fastsurfer/t1prep/")
    assert root.endswith("/bids")


def test_prep_bids_root_is_keyed_by_the_inventory_hash():
    other = t1.prep_bids_root_for(work_root=SYNTH_WORK_ROOT, inventory_hash="d" * 64)
    assert other != SYNTH_PREP_BIDS_ROOT


def test_prep_bids_root_refuses_a_malformed_inventory_hash():
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.prep_bids_root_for(work_root=SYNTH_WORK_ROOT, inventory_hash="nope")
    assert "t1_prep_plan_invalid" in _codes(excinfo.value)


def test_prep_work_dir_lives_inside_the_work_copy_anat():
    directory = t1.prep_work_dir(
        prep_bids_root=SYNTH_PREP_BIDS_ROOT, subject="sub-001", session="ses-01"
    )
    assert directory == (
        SYNTH_PREP_BIDS_ROOT + "/sub-001/ses-01/anat/.fastsurfer_t1_prep"
    )


def test_plan_output_lives_in_the_work_copy(tmp_path):
    plan = _plan(tmp_path)
    assert plan.prep_bids_root == SYNTH_PREP_BIDS_ROOT
    assert plan.output_relative_path.startswith("sub-001/ses-01/anat/")
    assert plan.output_path.startswith(SYNTH_PREP_BIDS_ROOT)
    assert plan.output_path.endswith("T1w_avg.nii.gz")


def test_plan_reads_sources_from_the_original_bids(tmp_path):
    plan = _plan(tmp_path)
    for run, source in zip(plan.runs, plan.source_paths):
        assert source == posixpath.join(SYNTH_REMOTE_BIDS, run.relative_path)


def _write_targets(command: str):
    """Return the tokens a command writes to (its outputs)."""

    import shlex

    parts = shlex.split(command)
    if command.startswith("mkdir"):
        return parts[-1:]
    if command.startswith("cp -- "):
        return parts[3:]
    if command.startswith("mv -f -- "):
        return parts[4:]
    if command.startswith("fslmerge -t "):
        return parts[2:3]
    if command.startswith("fslmaths "):
        if "-odt" in parts:
            return parts[parts.index("-odt") - 1 : parts.index("-odt")]
        return parts[-1:]
    if command.startswith("flirt "):
        targets = []
        for flag in ("-out", "-omat"):
            if flag in parts:
                targets.append(parts[parts.index(flag) + 1])
        return targets
    return []


def test_plan_never_writes_into_the_source_bids(tmp_path):
    plan = _plan(tmp_path)
    source_root = SYNTH_REMOTE_BIDS.rstrip("/")
    for command in plan.commands:
        for token in _write_targets(command):
            assert source_root not in token, command
        if command.startswith("flirt -in "):
            assert source_root in command.split(" -ref ")[0]  # reads the source


def test_plan_writes_only_under_the_prep_root(tmp_path):
    plan = _plan(tmp_path)
    for command in plan.commands:
        for token in _write_targets(command):
            if token in ("$PREP_ROOT", '"$PREP_ROOT"'):
                continue  # the guarded variable, resolved by realpath at run time
            assert token.startswith(plan.prep_root), command


def test_plan_refuses_a_prep_root_inside_the_source_bids(tmp_path):
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        _plan(tmp_path, prep_root=f"{SYNTH_REMOTE_BIDS}/sub-001/ses-01/anat/prep")
    assert "t1_prep_path_refused" in _codes(excinfo.value)


def test_plan_refuses_a_prep_root_outside_the_work_root(tmp_path):
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        _plan(tmp_path, prep_root="/srv/elsewhere/prep")
    assert "t1_prep_path_refused" in _codes(excinfo.value)


def test_plan_refuses_a_prep_root_outside_the_session_anat(tmp_path):
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        _plan(tmp_path, prep_root=f"{SYNTH_WORK_ROOT}/fastsurfer/t1prep/other")
    assert "t1_prep_plan_invalid" in _codes(excinfo.value)


def test_script_guards_the_prep_root_with_realpath(tmp_path):
    plan = _plan(tmp_path)
    joined = "\n".join(plan.commands)
    assert 'GUARD_PATH="$(realpath -m "$PREP_ROOT")"' in joined
    assert f"{SYNTH_WORK_ROOT}/fastsurfer/" in joined
    assert SYNTH_REMOTE_BIDS in joined
    guard_index = next(
        index for index, line in enumerate(plan.commands) if "realpath -m" in line
    )
    mkdir_index = next(
        index for index, line in enumerate(plan.commands) if line.startswith('mkdir -p -- "$PREP_ROOT"')
    )
    assert guard_index < mkdir_index


def _run_guard(*, prep_root, work_root, source_bids_root, canonical_target=""):
    realpath_function = f'''
realpath() {{
  local last=""
  for arg in "$@"; do
    case "$arg" in
      -*) ;;
      *) last="$arg" ;;
    esac
  done
  last="${{last%/}}"
  case "$last" in
    {prep_root}) printf '%s\\n' '{canonical_target or prep_root}' ;;
    /home/user/bids*) printf '/mnt/home/user/bids%s\\n' "${{last#/home/user/bids}}" ;;
    /home/user/work*) printf '/mnt/home/user/work%s\\n' "${{last#/home/user/work}}" ;;
    *) printf '%s\\n' "$last" ;;
  esac
}}
'''
    lines = t1._guard_lines(
        prep_root=prep_root,
        work_root=work_root,
        source_bids_root=source_bids_root,
    )
    script = realpath_function + "\n" + "\n".join(lines[:-1])
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=False
    )


def test_guard_canonicalises_a_symlinked_work_and_source_prefix(tmp_path):
    work_root = "/home/user/work"
    source_root = "/home/user/bids"
    prep_root = (
        f"{work_root}/fastsurfer/t1prep/{SYNTH_INVENTORY_HASH}/bids/"
        "sub-001/ses-01/anat/.fastsurfer_t1_prep"
    )
    lines = t1._guard_lines(
        prep_root=prep_root, work_root=work_root, source_bids_root=source_root
    )
    joined = "\n".join(lines)
    assert "GUARD_WORK_PREFIX" in joined
    assert "GUARD_SOURCE_ROOT" in joined
    assert f"realpath -m {work_root}/fastsurfer/" in joined
    assert f"realpath -m {source_root}" in joined
    result = _run_guard(
        prep_root=prep_root,
        work_root=work_root,
        source_bids_root=source_root,
        canonical_target=(
            f"/mnt/home/user/work/fastsurfer/t1prep/{SYNTH_INVENTORY_HASH}/bids/"
            "sub-001/ses-01/anat/.fastsurfer_t1_prep"
        ),
    )
    assert result.returncode == 0, result.stderr


def test_guard_refuses_a_target_escape_outside_the_canonical_work_prefix():
    work_root = "/home/user/work"
    source_root = "/home/user/bids"
    prep_root = (
        f"{work_root}/fastsurfer/t1prep/{SYNTH_INVENTORY_HASH}/bids/"
        "sub-001/ses-01/anat/escape"
    )
    result = _run_guard(
        prep_root=prep_root,
        work_root=work_root,
        source_bids_root=source_root,
        canonical_target="/srv/outside/escape",
    )
    assert result.returncode != 0
    assert "resolves outside" in result.stderr


def test_guard_refuses_a_target_escape_into_the_canonical_source_bids():
    work_root = "/home/user/work"
    source_root = "/home/user/work/fastsurfer/bids"
    prep_root = (
        f"{work_root}/fastsurfer/t1prep/{SYNTH_INVENTORY_HASH}/bids/"
        "sub-001/ses-01/anat/escape"
    )
    result = _run_guard(
        prep_root=prep_root,
        work_root=work_root,
        source_bids_root=source_root,
        canonical_target=(
            "/mnt/home/user/work/fastsurfer/bids/sub-001/ses-01/anat"
        ),
    )
    assert result.returncode != 0
    assert "read-only source BIDS root" in result.stderr


def test_script_verifies_the_source_manifest_before_flirt(tmp_path):
    plan = _plan(tmp_path)
    check_index = next(
        index
        for index, line in enumerate(plan.commands)
        if line == 'sha256sum -c "$SOURCES_FILE"'
    )
    flirt_index = next(
        index for index, line in enumerate(plan.commands) if line.startswith("flirt -in ")
    )
    assert check_index < flirt_index


def test_source_manifest_carries_hash_and_full_source_path(tmp_path):
    plan = _plan(tmp_path)
    line = next(
        item for item in plan.commands if item.startswith("printf '%s\\n'")
    )
    for run, source in zip(plan.runs, plan.source_paths):
        assert f"{run.sha256}  {source}" in line


def test_plan_uses_float_output_for_the_mean(tmp_path):
    plan = _plan(tmp_path)
    mean = next(
        item for item in plan.commands if item.startswith("fslmaths ")
    )
    assert f"-Tmean {plan.output_path} -odt float" in mean


def test_plan_never_transforms_the_reference_run(tmp_path):
    plan = _plan(tmp_path)
    reference = plan.source_paths[0]
    for command in plan.commands:
        if command.startswith("flirt -in "):
            assert reference not in command.split(" -ref ")[0]


def test_plan_aligns_every_non_reference_run(tmp_path):
    plan = _plan(tmp_path)
    aligned_inputs = [
        command.split(" -ref ")[0].split("flirt -in ")[1]
        for command in plan.commands
        if command.startswith("flirt -in ")
    ]
    assert len(aligned_inputs) == len(plan.runs) - 1
    assert len(plan.matrices) == len(plan.runs) - 1


def test_plan_merge_order_is_aligned_then_reference(tmp_path):
    plan = _plan(tmp_path)
    merge = next(item for item in plan.commands if item.startswith("fslmerge -t "))
    assert merge.split()[-1].strip("'") == plan.source_paths[0]


def test_plan_records_matrices_and_command_log(tmp_path):
    plan = _plan(tmp_path)
    assert plan.matrices
    assert all(matrix.endswith(".mat") for matrix in plan.matrices)
    assert plan.commands


def test_plan_single_run_requires_an_exception(tmp_path):
    runs = _runs(tmp_path, runs=1)
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        _plan(tmp_path, runs=runs)
    assert "t1_single_run_unapproved" in _codes(excinfo.value)


def test_plan_single_run_copy_commands(tmp_path):
    runs = _runs(tmp_path, runs=1)
    plan = _plan(
        tmp_path,
        runs=runs,
        single_run_exception=SingleRunException(
            approval_id="single-1", reason="only one acquisition exists"
        ),
    )
    assert plan.mode == t1.T1_PREP_SINGLE_COPY
    joined = "\n".join(plan.commands)
    assert "cp --" in joined
    assert 'if [ "$src_sha" != "$out_sha" ]' in joined
    assert "flirt -in" not in joined


def test_plan_refuses_an_exception_with_several_runs(tmp_path):
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        _plan(
            tmp_path,
            single_run_exception=SingleRunException(
                approval_id="single-1", reason="wrong"
            ),
        )
    assert "t1_unexpected_single_run_exception" in _codes(excinfo.value)


def test_plan_requires_source_hashes(tmp_path):
    runs = _runs(tmp_path)
    stripped = tuple(run.with_hash("") for run in runs)
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        _plan(tmp_path, runs=stripped)
    assert "t1_run_hash_missing" in _codes(excinfo.value)


def test_plan_requires_the_t1_tool_block(tmp_path):
    config = adaptive_config()
    del config["hpc"]["fastsurfer"]["t1_tool"]
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        _plan(tmp_path, config=config)
    assert "t1_prep_plan_invalid" in _codes(excinfo.value)


def test_plan_refuses_an_unapproved_method(tmp_path):
    config = adaptive_config()
    config["hpc"]["fastsurfer"]["t1_tool"]["method"] = "ants_average"
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        _plan(tmp_path, config=config)
    assert "t1_prep_plan_invalid" in _codes(excinfo.value)


def test_plan_refuses_a_traversal_in_a_run_path(tmp_path):
    runs = _runs(tmp_path)
    bad = runs[0].__class__(
        run_id=runs[0].run_id,
        relative_path="../escape_T1w.nii.gz",
        name=runs[0].name,
        sha256=runs[0].sha256,
    )
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        _plan(tmp_path, runs=(bad,) + runs[1:])
    assert "t1_prep_plan_invalid" in _codes(excinfo.value)


def test_plan_script_loads_the_configured_module(tmp_path):
    script = _plan(tmp_path).script()
    assert "module load fsl/6.0.7" in script
    assert script.startswith("#!/bin/bash")


def test_evidence_template_names_both_roots(tmp_path):
    plan = _plan(tmp_path)
    template = plan.evidence_template()
    assert template["schema"] == t1.T1_PREP_EVIDENCE_SCHEMA
    assert template["source_root"] == SYNTH_REMOTE_BIDS
    assert template["prep_bids_root"] == SYNTH_PREP_BIDS_ROOT
    assert template["tool_module"] == "fsl/6.0.7"
    assert template["output_sha256"] == ""
    assert len(template["sources"]) == len(plan.runs)


# ---------------------------------------------------------------------------
# Evidence verification
# ---------------------------------------------------------------------------


def _verified_inputs(tmp_path, *, runs=2, output_sha="f" * 64, **plan_kwargs):
    plan = _plan(tmp_path, runs=_runs(tmp_path, runs=runs), **plan_kwargs)
    evidence = plan.evidence_template()
    evidence["tool_version"] = "FLIRT version 6.0.7"
    evidence["output_sha256"] = output_sha
    hashes = {source: run.sha256 for run, source in zip(plan.runs, plan.source_paths)}
    hashes[plan.output_path] = output_sha
    return plan, evidence, hashes


def test_verify_evidence_accepts_matching_hashes(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    inputs = t1.verify_t1_prep_evidence(
        plans=[plan], evidences=[evidence], actual_hashes=hashes,
        pipeline_version="2.6.1",
    )
    assert len(inputs) == 1
    assert inputs[0].average_sha256 == "f" * 64
    assert inputs[0].provenance["tool_version"] == "FLIRT version 6.0.7"
    assert inputs[0].provenance["source_root"] == SYNTH_REMOTE_BIDS
    assert inputs[0].provenance["prep_bids_root"] == SYNTH_PREP_BIDS_ROOT


def test_verified_input_resolves_inside_the_prep_bids_root(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    inputs = t1.verify_t1_prep_evidence(
        plans=[plan], evidences=[evidence], actual_hashes=hashes,
        pipeline_version="2.6.1",
    )
    resolved = posixpath.join(SYNTH_PREP_BIDS_ROOT, inputs[0].average_relative_path)
    assert resolved.startswith(SYNTH_PREP_BIDS_ROOT + "/sub-001/ses-01/anat/")
    assert resolved == plan.output_path


def test_verified_input_builds_a_spec_whose_t1_path_is_in_the_work_copy(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    inputs = t1.verify_t1_prep_evidence(
        plans=[plan], evidences=[evidence], actual_hashes=hashes,
        pipeline_version="2.6.1",
    )
    spec = adaptive_spec(sessions=inputs)
    dag = adaptive_dag(spec)
    task = dag.task("sub-001/ses-01/seg")
    assert task.t1_remote_path.startswith(SYNTH_PREP_BIDS_ROOT)
    assert not task.t1_remote_path.startswith(SYNTH_REMOTE_BIDS)


def test_verify_evidence_refuses_a_self_claimed_output_hash(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    evidence["output_sha256"] = "e" * 64
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.verify_t1_prep_evidence(
            plans=[plan], evidences=[evidence], actual_hashes=hashes
        )
    assert "t1_prep_output_unverified" in _codes(excinfo.value)


def test_verify_evidence_refuses_a_source_hash_mismatch(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    hashes[plan.source_paths[0]] = "0" * 64
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.verify_t1_prep_evidence(
            plans=[plan], evidences=[evidence], actual_hashes=hashes
        )
    assert "t1_prep_hash_mismatch" in _codes(excinfo.value)


def test_verify_evidence_refuses_a_missing_tool_version(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    evidence["tool_version"] = ""
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.verify_t1_prep_evidence(
            plans=[plan], evidences=[evidence], actual_hashes=hashes
        )
    assert "t1_prep_evidence_invalid" in _codes(excinfo.value)


def test_verify_evidence_refuses_a_plan_hash_mismatch(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    evidence["plan_hash"] = "0" * 64
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.verify_t1_prep_evidence(
            plans=[plan], evidences=[evidence], actual_hashes=hashes
        )
    assert "t1_prep_evidence_invalid" in _codes(excinfo.value)


def test_verify_evidence_refuses_a_foreign_source_root(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    evidence["source_root"] = "/srv/other/bids"
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.verify_t1_prep_evidence(
            plans=[plan], evidences=[evidence], actual_hashes=hashes
        )
    assert "t1_prep_evidence_invalid" in _codes(excinfo.value)


def test_verify_evidence_refuses_a_foreign_prep_root(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    evidence["prep_bids_root"] = "/srv/other/prep"
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.verify_t1_prep_evidence(
            plans=[plan], evidences=[evidence], actual_hashes=hashes
        )
    assert "t1_prep_evidence_invalid" in _codes(excinfo.value)


def test_verify_evidence_refuses_a_source_list_mismatch(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    evidence["sources"] = evidence["sources"][:1]
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.verify_t1_prep_evidence(
            plans=[plan], evidences=[evidence], actual_hashes=hashes
        )
    assert "t1_prep_evidence_invalid" in _codes(excinfo.value)


def test_verify_evidence_refuses_a_single_copy_that_is_not_identical(tmp_path):
    plan, evidence, hashes = _verified_inputs(
        tmp_path,
        runs=1,
        output_sha="f" * 64,
        single_run_exception=SingleRunException(
            approval_id="single-1", reason="only one acquisition"
        ),
    )
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.verify_t1_prep_evidence(
            plans=[plan], evidences=[evidence], actual_hashes=hashes
        )
    assert "t1_prep_hash_mismatch" in _codes(excinfo.value)


def test_verify_evidence_refuses_a_multi_run_average_equal_to_a_source(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    output_sha = plan.runs[0].sha256
    evidence["output_sha256"] = output_sha
    hashes[plan.output_path] = output_sha
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.verify_t1_prep_evidence(
            plans=[plan], evidences=[evidence], actual_hashes=hashes
        )
    assert "t1_prep_hash_mismatch" in _codes(excinfo.value)


def test_verify_evidence_refuses_an_unapproved_run(tmp_path):
    runs = tuple(run.with_identity(status="review_required") for run in _runs(tmp_path))
    plan = _plan(tmp_path, runs=runs)
    evidence = plan.evidence_template()
    evidence["tool_version"] = "FLIRT version 6.0.7"
    evidence["output_sha256"] = "f" * 64
    hashes = {source: run.sha256 for run, source in zip(plan.runs, plan.source_paths)}
    hashes[plan.output_path] = "f" * 64
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.verify_t1_prep_evidence(
            plans=[plan], evidences=[evidence], actual_hashes=hashes
        )
    assert "cohort_identity_review_required" in _codes(excinfo.value)


def test_verify_evidence_accepts_an_injected_hasher(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    calls = []

    def hasher(path):
        calls.append(path)
        return hashes[path]

    inputs = t1.verify_t1_prep_evidence(
        plans=[plan], evidences=[evidence], actual_hashes=hasher
    )
    assert inputs
    assert len(calls) == len(plan.runs) + 1


def test_verify_evidence_refuses_a_missing_evidence_document(tmp_path):
    plan, _evidence, hashes = _verified_inputs(tmp_path)
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.verify_t1_prep_evidence(plans=[plan], evidences=[], actual_hashes=hashes)
    assert "t1_prep_evidence_invalid" in _codes(excinfo.value)


def test_verify_evidence_refuses_two_documents_for_one_session(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    with pytest.raises(t1.WorkflowRefused) as excinfo:
        t1.verify_t1_prep_evidence(
            plans=[plan], evidences=[evidence, dict(evidence)], actual_hashes=hashes
        )
    assert "t1_prep_evidence_invalid" in _codes(excinfo.value)


def test_verified_input_passes_stage_one_validation(tmp_path):
    plan, evidence, hashes = _verified_inputs(tmp_path)
    inputs = t1.verify_t1_prep_evidence(
        plans=[plan], evidences=[evidence], actual_hashes=hashes,
        pipeline_version="2.6.1",
    )
    inputs[0].validate()
