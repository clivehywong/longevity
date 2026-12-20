"""Focused, synthetic-only tests for ``neuconn_app/utils/hpc_resources.py``.

No cluster, no SSH, no job, no real data: every inventory is a literal string
and every connection is a fake object that records the single read-only
command it was asked to run.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import hpc_resources as hr  # noqa: E402
from utils.hpc_resources import (  # noqa: E402
    SINFO_COMMAND,
    PartitionInfo,
    ResourceDiscoveryError,
    ResourcePlanError,
    discover_partitions,
    parse_sinfo_output,
    plan_workload,
)

MODULE_PATH = REPO_ROOT / "neuconn_app" / "utils" / "hpc_resources.py"
DEFAULT_CONFIG = REPO_ROOT / "neuconn_app" / "config" / "default_config.yaml"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _row(
    partition="pool_a",
    availability="up",
    state="idle",
    nodes="2",
    cpus="0/16/0/16",
    gres="(null)",
    limit="1-00:00:00",
):
    return "|".join(
        [partition, availability, state, nodes, cpus, gres, limit]
    )


class FakeConnection:
    """Records every command; never opens anything."""

    def __init__(self, stdout="", stderr="", exit_code=0, raises=None):
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.raises = raises
        self.calls = []

    def execute(self, command, timeout=60):
        self.calls.append((command, timeout))
        if self.raises is not None:
            raise self.raises
        return self.stdout, self.stderr, self.exit_code


def _config(
    *,
    gpu=("pool_gpu_1", "pool_gpu_2"),
    cpu=("pool_cpu_1",),
    allowed=None,
    device="auto",
    allow_cpu_fallback=True,
    gpu_block=None,
    cpu_block=None,
    image="fastsurfer-cu128-v2.5.4.sif",
    modules=None,
):
    gpu_block = gpu_block or {"cpus": 4, "mem": "8G", "time": "01:00:00"}
    cpu_block = cpu_block or {"cpus": 8, "mem": "16G", "time": "05:00:00"}
    return {
        "hpc": {
            "slurm": {"account": "acct_x", "umask": "002", "max_concurrent_jobs": 3},
            "singularity_images": {"fastsurfer": image},
            "resources": {
                "allowed_partitions": list(allowed) if allowed is not None else [],
                "gpu_partitions": list(gpu),
                "cpu_partitions": list(cpu),
                "modules": modules
                if modules is not None
                else {"container": "runtime_mod", "gpu": "accel_mod"},
                "workloads": {
                    "wl": {
                        "device": device,
                        "allow_cpu_fallback": allow_cpu_fallback,
                        "max_concurrent": 2,
                        "container_image_key": "fastsurfer",
                        "device_flag_family": "fastsurfer",
                        "gpu": dict(gpu_block),
                        "cpu": dict(cpu_block),
                    }
                },
            },
        }
    }


def _inventory(*rows):
    return parse_sinfo_output("\n".join(rows))


# ---------------------------------------------------------------------------
# The one fixed read-only command
# ---------------------------------------------------------------------------


def test_command_is_one_fixed_read_only_sinfo_query():
    assert SINFO_COMMAND == "sinfo -h -o '%P|%a|%T|%D|%C|%G|%l'"
    # Read-only: no scheduler mutation, no shell plumbing, no blanket strip.
    for forbidden in ("sbatch", "scancel", "scontrol", "tr -d", "rm ", "&&", ";"):
        assert forbidden not in SINFO_COMMAND, forbidden


def test_module_creates_no_transport_of_its_own():
    source = MODULE_PATH.read_text(encoding="utf-8")
    for forbidden in ("import subprocess", "import paramiko", "import socket"):
        assert forbidden not in source, forbidden


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def test_parses_a_single_row():
    infos = parse_sinfo_output(_row())
    assert len(infos) == 1
    info = infos[0]
    assert info.name == "pool_a"
    assert info.is_default is False
    assert info.availability == "up"
    assert info.states == ("idle",)
    assert info.nodes == 2
    assert (info.cpus_allocated, info.cpus_idle, info.cpus_other, info.cpus_total) == (
        0,
        16,
        0,
        16,
    )
    assert info.gres == ()
    assert info.gpu_count == 0
    assert info.time_limit == "1-00:00:00"


def test_default_marker_is_stripped_only_from_the_partition_field():
    text = _row(partition="pool_a*", state="idle*", gres="gpu:model*:1")
    info = parse_sinfo_output(text)[0]
    assert info.name == "pool_a"
    assert info.is_default is True
    # Nothing else is rewritten.
    assert info.states == ("idle*",)
    assert info.gres == ("gpu:model*:1",)


def test_parses_aiot_cpu_counts():
    info = parse_sinfo_output(_row(cpus="3/7/1/11"))[0]
    assert (info.cpus_allocated, info.cpus_idle, info.cpus_other, info.cpus_total) == (
        3,
        7,
        1,
        11,
    )


def test_parses_gpu_gres_and_ignores_non_gpu_gres():
    info = parse_sinfo_output(_row(gres="gpu:model:8,nvme:2"))[0]
    assert info.gres == ("gpu:model:8", "nvme:2")
    assert info.gpu_count == 8
    assert info.has_gpu is True


def test_null_gres_is_not_a_gpu():
    for placeholder in ("(null)", "none", "N/A", ""):
        info = parse_sinfo_output(_row(gres=placeholder))[0]
        assert info.gres == ()
        assert info.gpu_count == 0
        assert info.has_gpu is False


def test_capability_is_never_inferred_from_the_partition_name():
    named_gpu = parse_sinfo_output(_row(partition="pool_gpu_big", gres="(null)"))[0]
    assert named_gpu.has_gpu is False

    named_cpu = parse_sinfo_output(_row(partition="pool_cpu_only", gres="gpu:model:2"))[
        0
    ]
    assert named_cpu.has_gpu is True


def test_repeated_partitions_are_merged_in_first_seen_order():
    text = "\n".join(
        [
            _row(partition="pool_b", state="idle", nodes="1", cpus="0/8/0/8"),
            _row(partition="pool_a", state="mix", nodes="2", cpus="4/4/0/8"),
            _row(partition="pool_b", state="alloc", nodes="3", cpus="24/0/0/24"),
        ]
    )
    infos = parse_sinfo_output(text)
    assert [info.name for info in infos] == ["pool_b", "pool_a"]
    merged = infos[0]
    assert merged.nodes == 4
    assert merged.states == ("idle", "alloc")
    assert merged.cpus_total == 32
    assert merged.cpus_idle == 8


def test_empty_output_raises_an_actionable_error():
    for text in ("", "   ", "\n\n"):
        with pytest.raises(ResourceDiscoveryError) as exc:
            parse_sinfo_output(text)
        assert "no rows" in str(exc.value)


def test_malformed_row_raises_and_names_the_line():
    with pytest.raises(ResourceDiscoveryError) as exc:
        parse_sinfo_output(_row() + "\nnot-a-valid-row")
    message = str(exc.value)
    assert "line 2" in message
    assert "not-a-valid-row" in message


def test_malformed_cpu_field_raises():
    with pytest.raises(ResourceDiscoveryError) as exc:
        parse_sinfo_output(_row(cpus="0/16/0"))
    assert "CPU field" in str(exc.value)


def test_non_integer_node_count_raises():
    with pytest.raises(ResourceDiscoveryError) as exc:
        parse_sinfo_output(_row(nodes="many"))
    assert "node count" in str(exc.value)


def test_empty_partition_name_raises():
    with pytest.raises(ResourceDiscoveryError):
        parse_sinfo_output(_row(partition="*"))


def test_usable_reflects_availability_and_blocked_states():
    down = parse_sinfo_output(_row(availability="down"))[0]
    assert down.available is False
    assert down.usable is False

    drained = parse_sinfo_output(_row(state="drained"))[0]
    assert drained.usable is False

    # A trailing scheduler flag character must not make a blocked state usable.
    flagged = parse_sinfo_output(_row(state="down*"))[0]
    assert flagged.usable is False

    mixed = parse_sinfo_output(_row(state="idle"))[0]
    assert mixed.usable is True


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def test_discovery_runs_exactly_one_read_only_command():
    conn = FakeConnection(stdout=_row())
    infos = discover_partitions(conn, timeout=17)
    assert conn.calls == [(SINFO_COMMAND, 17)]
    assert [info.name for info in infos] == ["pool_a"]


def test_discovery_rejects_a_none_connection():
    with pytest.raises(ResourceDiscoveryError):
        discover_partitions(None)


def test_discovery_reports_a_nonzero_exit():
    conn = FakeConnection(stdout="", stderr="sinfo: denied", exit_code=1)
    with pytest.raises(ResourceDiscoveryError) as exc:
        discover_partitions(conn)
    message = str(exc.value)
    assert "status 1" in message
    assert "sinfo: denied" in message


def test_discovery_reports_a_transport_failure_and_returns_nothing():
    conn = FakeConnection(raises=RuntimeError("not connected"))
    with pytest.raises(ResourceDiscoveryError) as exc:
        discover_partitions(conn)
    assert "not connected" in str(exc.value)


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


def test_unconfigured_pools_are_not_configured():
    config = {"hpc": {"resources": {"allowed_partitions": [], "gpu_partitions": [],
                                    "cpu_partitions": [], "workloads": {}}}}
    with pytest.raises(ResourcePlanError) as exc:
        plan_workload(config, "wl")
    assert "workloads" in str(exc.value)


def test_missing_resources_block_is_not_configured():
    with pytest.raises(ResourcePlanError):
        plan_workload({"hpc": {}}, "wl")
    with pytest.raises(ResourcePlanError):
        plan_workload({}, "wl")


def test_unknown_workload_lists_the_configured_ones():
    with pytest.raises(ResourcePlanError) as exc:
        plan_workload(_config(), "nope")
    assert "wl" in str(exc.value)


def test_invalid_device_mode_is_rejected():
    config = _config()
    config["hpc"]["resources"]["workloads"]["wl"]["device"] = "tpu"
    with pytest.raises(ResourcePlanError) as exc:
        plan_workload(config, "wl")
    assert "device" in str(exc.value)


def test_gpu_mode_uses_configured_priority_order():
    plan = plan_workload(_config(device="gpu"), "wl")
    assert plan.device == "gpu"
    assert plan.partitions == ("pool_gpu_1", "pool_gpu_2")
    assert plan.partition_arg == "pool_gpu_1,pool_gpu_2"


def test_multi_same_device_partitions_are_one_deterministic_list():
    first = plan_workload(_config(device="gpu"), "wl")
    second = plan_workload(_config(device="gpu"), "wl")
    assert first.partition_arg == second.partition_arg
    assert first.to_dict() == second.to_dict()
    assert first.partition_arg.count(",") == 1


def test_gpu_mode_requires_an_eligible_gpu_partition():
    inventory = _inventory(
        _row(partition="pool_gpu_1", gres="(null)"),
        _row(partition="pool_gpu_2", gres="(null)"),
    )
    with pytest.raises(ResourcePlanError) as exc:
        plan_workload(_config(device="gpu"), "wl", inventory=inventory)
    assert "GPU partition" in str(exc.value)


def test_allowlist_filters_the_pools():
    config = _config(device="gpu", allowed=["pool_gpu_2"])
    plan = plan_workload(config, "wl")
    assert plan.partitions == ("pool_gpu_2",)


def test_down_and_unknown_partitions_are_filtered_out():
    inventory = _inventory(
        _row(partition="pool_gpu_1", availability="down", gres="gpu:m:1"),
        _row(partition="pool_gpu_2", gres="gpu:m:1"),
    )
    plan = plan_workload(_config(device="gpu"), "wl", inventory=inventory)
    assert plan.partitions == ("pool_gpu_2",)

    # A configured partition the discovery never reported is not eligible.
    inventory = _inventory(_row(partition="pool_gpu_2", gres="gpu:m:1"))
    plan = plan_workload(_config(device="gpu"), "wl", inventory=inventory)
    assert plan.partitions == ("pool_gpu_2",)


def test_cpu_mode_uses_only_the_configured_cpu_pool():
    plan = plan_workload(_config(device="cpu"), "wl")
    assert plan.device == "cpu"
    assert plan.partitions == ("pool_cpu_1",)


def test_auto_prefers_gpu_when_one_is_usable():
    inventory = _inventory(
        _row(partition="pool_gpu_1", gres="gpu:m:1"),
        _row(partition="pool_cpu_1", gres="(null)"),
    )
    plan = plan_workload(_config(), "wl", inventory=inventory)
    assert plan.device == "gpu"
    assert plan.cpu_fallback_used is False
    assert plan.fallback_reason == ""


def test_auto_falls_back_only_after_a_successful_discovery():
    inventory = _inventory(
        _row(partition="pool_gpu_1", availability="down", gres="gpu:m:1"),
        _row(partition="pool_gpu_2", availability="down", gres="gpu:m:1"),
        _row(partition="pool_cpu_1", gres="(null)"),
    )
    plan = plan_workload(_config(), "wl", inventory=inventory)
    assert plan.device == "cpu"
    assert plan.cpu_fallback_used is True
    assert "no configured GPU partition is usable" in plan.fallback_reason
    assert plan.partitions == ("pool_cpu_1",)


def test_auto_never_falls_back_without_a_successful_discovery():
    config = _config(gpu=(), cpu=("pool_cpu_1",))
    with pytest.raises(ResourcePlanError) as exc:
        plan_workload(config, "wl", inventory=None)
    assert "never triggers a fallback" in str(exc.value)


def test_auto_never_falls_back_when_the_flag_is_off():
    inventory = _inventory(_row(partition="pool_cpu_1", gres="(null)"))
    config = _config(allow_cpu_fallback=False, gpu=())
    with pytest.raises(ResourcePlanError) as exc:
        plan_workload(config, "wl", inventory=inventory)
    assert "allow_cpu_fallback" in str(exc.value)


def test_auto_errors_when_neither_device_is_eligible():
    inventory = _inventory(
        _row(partition="pool_cpu_1", availability="down", gres="(null)")
    )
    config = _config(gpu=())
    with pytest.raises(ResourcePlanError):
        plan_workload(config, "wl", inventory=inventory)


def test_discovery_is_not_treated_as_free_capacity():
    inventory = _inventory(
        _row(partition="pool_gpu_1", cpus="16/0/0/16", gres="gpu:m:1")
    )
    plan = plan_workload(_config(device="gpu"), "wl", inventory=inventory)
    assert plan.partitions == ("pool_gpu_1",)
    assert any("not proof that a resource is free" in note for note in plan.notes)


def test_gpu_plan_carries_gres_container_flag_and_gpu_module():
    plan = plan_workload(_config(device="gpu"), "wl")
    assert plan.gres == "gpu:1"
    assert plan.container_exec_flags == ("--nv",)
    assert plan.module_loads == ("runtime_mod", "accel_mod")
    assert plan.tool_flags == ()
    assert "#SBATCH --gres=gpu:1" in plan.sbatch_directives
    assert plan.device_flag_verified is True


def test_cpu_plan_carries_no_gpu_anything_and_adds_device_cpu():
    plan = plan_workload(_config(device="cpu"), "wl")
    assert plan.gres is None
    assert plan.container_exec_flags == ()
    assert plan.module_loads == ("runtime_mod",)
    assert plan.tool_flags == ("--device", "cpu")
    assert not any("--gres" in line for line in plan.sbatch_directives)
    assert plan.device_flag_verified is True


def test_cpu_plan_uses_its_own_resource_block():
    plan = plan_workload(_config(device="cpu"), "wl")
    assert (plan.cpus, plan.memory, plan.time_limit) == (8, "16G", "05:00:00")
    gpu = plan_workload(_config(device="gpu"), "wl")
    assert (gpu.cpus, gpu.memory, gpu.time_limit) == (4, "8G", "01:00:00")


def test_unknown_image_tag_refuses_a_cpu_plan():
    """An unrecognised image tag is never assumed to support ``--device cpu``."""

    with pytest.raises(ResourcePlanError) as exc:
        plan_workload(_config(device="cpu", image="fastsurfer-mystery-v9.9.9.sif"), "wl")
    message = str(exc.value)
    assert "fastsurfer-mystery-v9.9.9.sif" in message
    assert "--device cpu" in message
    # The message must name the versions that *are* verified.
    assert "2.5.4" in message
    assert "No unverified" in message


def test_unparseable_image_name_refuses_a_cpu_plan():
    with pytest.raises(ResourcePlanError) as exc:
        plan_workload(_config(device="cpu", image="some-other-tool.sif"), "wl")
    assert "some-other-tool.sif" in str(exc.value)


def test_missing_image_refuses_a_cpu_plan():
    config = _config(device="cpu")
    config["hpc"]["singularity_images"] = {}
    with pytest.raises(ResourcePlanError) as exc:
        plan_workload(config, "wl")
    assert "(not configured)" in str(exc.value)


def test_unknown_image_does_not_block_a_gpu_plan():
    plan = plan_workload(
        _config(device="gpu", image="fastsurfer-mystery-v9.9.9.sif"), "wl"
    )
    assert plan.device == "gpu"
    assert plan.tool_flags == ()
    assert plan.device_flag_verified is True


def test_pinned_current_image_still_plans_a_cpu_workload():
    plan = plan_workload(
        _config(device="cpu", image="fastsurfer-cu128-v2.5.4.sif"), "wl"
    )
    assert plan.device == "cpu"
    assert plan.tool_flags == ("--device", "cpu")
    assert plan.device_flag_verified is True


def test_known_unsupported_image_refuses_a_cpu_plan(monkeypatch):
    monkeypatch.setitem(
        hr.FASTSURFER_DEVICE_SUPPORT, "9.9.9", frozenset({"cuda"})
    )
    with pytest.raises(ResourcePlanError) as exc:
        plan_workload(_config(device="cpu", image="fastsurfer-v9.9.9.sif"), "wl")
    assert "--device cpu" in str(exc.value)


def test_no_plan_is_ever_produced_with_an_unverified_device_flag():
    """``device_flag_verified`` is only ever True on a returned plan."""

    for device, image in (
        ("gpu", "fastsurfer-cu128-v2.5.4.sif"),
        ("cpu", "fastsurfer-cu128-v2.5.4.sif"),
    ):
        plan = plan_workload(_config(device=device, image=image), "wl")
        assert plan.device_flag_verified is True


def test_no_runtime_gpu_failure_rerun_is_offered():
    plan = plan_workload(_config(device="gpu"), "wl")
    payload = plan.to_dict()
    assert "retry" not in payload
    assert "rerun" not in payload
    assert plan.cpu_fallback_used is False
    assert "cpu" not in plan.partitions


def test_missing_resource_key_is_actionable():
    config = _config(device="cpu")
    del config["hpc"]["resources"]["workloads"]["wl"]["cpu"]["time"]
    with pytest.raises(ResourcePlanError) as exc:
        plan_workload(config, "wl")
    assert "time" in str(exc.value)


# ---------------------------------------------------------------------------
# No real cluster facts in the generic source or the shipped defaults
# ---------------------------------------------------------------------------


def _forbidden_cluster_names():
    # Assembled from parts so this test file does not itself carry the names it
    # forbids in the generic module and the neutral defaults.
    return [
        "shared" + "_cpu",
        "shared" + "_gpu_l40",
        "shared" + "_gpu_h20",
        "ps_" + "clivewong",
        "edu" + "hk",
    ]


def test_generic_module_and_defaults_name_no_real_cluster():
    module_source = MODULE_PATH.read_text(encoding="utf-8")
    for name in _forbidden_cluster_names():
        assert name not in module_source, name

    # Only the blocks this stage owns are asserted here. The pre-existing
    # ``hpc.slurm.partition`` default is deliberately left untouched by this
    # change and is reported separately rather than silently rewritten.
    data = yaml.safe_load(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    owned = yaml.safe_dump(
        {"resources": data["hpc"]["resources"], "fastsurfer": data["fastsurfer"]}
    )
    for name in _forbidden_cluster_names():
        assert name not in owned, name


def test_default_config_pools_are_empty():
    data = yaml.safe_load(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    resources = data["hpc"]["resources"]
    assert resources["allowed_partitions"] == []
    assert resources["gpu_partitions"] == []
    assert resources["cpu_partitions"] == []
    assert resources["workloads"] == {}
    assert data["fastsurfer"]["allow_cpu_fallback"] is False


def test_partition_info_round_trips_to_a_display_row():
    info = PartitionInfo(
        name="pool_a",
        is_default=True,
        availability="up",
        states=("idle",),
        nodes=1,
        cpus_allocated=0,
        cpus_idle=8,
        cpus_other=0,
        cpus_total=8,
        gres=("gpu:m:1",),
        gpu_count=1,
        time_limit="1-00:00:00",
    )
    assert info.to_dict()["name"] == "pool_a"
    assert "pool_a (default)" in info.summary_line()
