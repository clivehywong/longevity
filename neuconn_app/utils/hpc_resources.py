"""Config-driven HPC resource discovery and workload planning.

Two responsibilities, both deliberately free of cluster-specific facts:

1. **Read-only partition discovery.** One fixed, read-only ``sinfo`` command is
   executed through an *existing* :class:`utils.hpc.HPCConnection` (never a
   subprocess, never a second SSH client, never on page render) and parsed into
   :class:`PartitionInfo` records.

2. **Deterministic workload planning.** :func:`plan_workload` turns the
   ``hpc.resources`` configuration block into a :class:`ResourcePlan` — the
   partitions to request, the SBATCH directives, the module loads and the
   container/tool flags — without ever submitting anything.

Design rules
------------
* **No capability inference from names.** A partition is GPU-capable only when
  the scheduler's own GRES field reports a GPU. A partition called
  ``..._gpu_...`` that reports no GRES is not GPU-capable, and a partition with
  a GPU GRES is GPU-capable whatever it is called.
* **Discovery is not capacity proof.** ``sinfo`` reports partition metadata. It
  does not prove that a resource is free, so nothing here gates on idle CPUs,
  and the plan always says so.
* **No silent degradation.** A CPU plan is only produced for ``auto`` mode when
  CPU fallback is explicitly enabled *and* a successful discovery proves that no
  configured GPU partition is usable. A failed or absent discovery never
  triggers a CPU fallback.
* **No runtime retry.** There is no GPU-failure → CPU rerun path. A plan is
  chosen before submission and stays fixed.
* **Fail closed on unverified tool flags.** A CPU FastSurfer plan needs
  ``--device cpu``. If the pinned image tag cannot be verified against a known
  ``--device`` value list, planning is refused with an actionable error instead
  of emitting an unverified flag. There is no administrator override here.
* **Empty defaults mean "not configured".** The shipped default configuration
  carries empty pools, so planning fails with an actionable message instead of
  inventing a partition.

Nothing in this module names a real cluster, user, path or partition.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "SINFO_COMMAND",
    "DEFAULT_DISCOVERY_TIMEOUT",
    "DEVICE_MODES",
    "FASTSURFER_DEVICE_SUPPORT",
    "ResourceError",
    "ResourceDiscoveryError",
    "ResourcePlanError",
    "PartitionInfo",
    "ResourcePlan",
    "parse_sinfo_output",
    "discover_partitions",
    "plan_workload",
    "fastsurfer_device_values",
]


# ---------------------------------------------------------------------------
# The one fixed read-only discovery command
# ---------------------------------------------------------------------------

#: The single read-only command used for discovery. ``-h`` suppresses the header
#: row and the pipe-delimited format keeps every field unambiguous, including
#: partition names and GRES strings that contain spaces or parentheses.
#:
#: Fields: partition (with the scheduler's default marker), availability, state,
#: node count, CPUs as ``A/I/O/T``, GRES, and the partition time limit.
#:
#: This command is never assembled from user input and never runs on render.
SINFO_COMMAND = "sinfo -h -o '%P|%a|%T|%D|%C|%G|%l'"

#: Number of pipe-delimited fields :data:`SINFO_COMMAND` emits.
_SINFO_FIELDS = 7

#: Default wall-clock budget, in seconds, for the single discovery command.
DEFAULT_DISCOVERY_TIMEOUT = 30

#: Accepted workload device modes.
DEVICE_MODES: Tuple[str, ...] = ("gpu", "cpu", "auto")

#: States that make a partition unusable even when it reports as available.
#: Compared against a match-only normalisation of the raw state token; the raw
#: token itself is always preserved on :class:`PartitionInfo`.
_BLOCKED_STATE_TOKENS = frozenset(
    {
        "down",
        "drain",
        "drained",
        "draining",
        "fail",
        "failing",
        "inval",
        "invalid",
        "maint",
        "maintenance",
        "not_responding",
        "unknown",
    }
)

#: GRES placeholders the scheduler emits when a node has no generic resources.
_EMPTY_GRES_TOKENS = frozenset({"", "(null)", "null", "none", "n/a", "na", "-"})

#: ``--device`` values supported by the pinned FastSurfer image tags this module
#: knows about. Keyed by the version parsed out of the image file name. A tag
#: that is absent from this table is *unverified* and is never assumed: a CPU
#: plan that would need ``--device cpu`` is refused for such a tag.
FASTSURFER_DEVICE_SUPPORT: Mapping[str, frozenset] = {
    "2.5.4": frozenset({"auto", "cuda", "cpu", "mps"}),
}

_FASTSURFER_VERSION_RE = re.compile(r"fastsurfer.*?v?(\d+\.\d+(?:\.\d+)?)", re.IGNORECASE)
_STATE_TOKEN_RE = re.compile(r"^[a-z_]+")
_GRES_COUNT_RE = re.compile(r"^(\d+)")


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ResourceError(RuntimeError):
    """Base class for every resource discovery / planning failure."""


class ResourceDiscoveryError(ResourceError):
    """Raised when partition discovery cannot produce a trustworthy inventory."""


class ResourcePlanError(ResourceError):
    """Raised when a workload cannot be planned from the configuration."""


# ---------------------------------------------------------------------------
# Partition inventory
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PartitionInfo:
    """One scheduler partition as reported by the read-only discovery command.

    Rows for the same partition (the scheduler emits one row per node-state
    group) are merged by :func:`parse_sinfo_output`, preserving first-seen order.
    """

    name: str
    is_default: bool
    availability: str
    states: Tuple[str, ...]
    nodes: int
    cpus_allocated: int
    cpus_idle: int
    cpus_other: int
    cpus_total: int
    gres: Tuple[str, ...]
    gpu_count: int
    time_limit: str

    @property
    def available(self) -> bool:
        """True when the scheduler reports the partition as available."""

        return self.availability.strip().lower().startswith("up")

    @property
    def has_gpu(self) -> bool:
        """True only when the scheduler's GRES field reports a GPU."""

        return self.gpu_count > 0

    @property
    def usable(self) -> bool:
        """True when the partition is available and not wholly blocked."""

        if not self.available:
            return False
        if not self.states:
            return False
        return any(
            _state_token(state) not in _BLOCKED_STATE_TOKENS for state in self.states
        )

    def to_dict(self) -> Dict[str, Any]:
        """Serialise for display or caching."""

        return {
            "name": self.name,
            "is_default": self.is_default,
            "availability": self.availability,
            "available": self.available,
            "usable": self.usable,
            "states": list(self.states),
            "nodes": self.nodes,
            "cpus_allocated": self.cpus_allocated,
            "cpus_idle": self.cpus_idle,
            "cpus_other": self.cpus_other,
            "cpus_total": self.cpus_total,
            "gres": list(self.gres),
            "gpu_count": self.gpu_count,
            "time_limit": self.time_limit,
        }

    def summary_line(self) -> str:
        """One deterministic, human-readable row for a read-only table."""

        marker = " (default)" if self.is_default else ""
        return (
            f"{self.name}{marker} · {self.availability or '?'} · "
            f"{self.nodes} nodes · "
            f"CPUs(A/I/O/T) {self.cpus_allocated}/{self.cpus_idle}/"
            f"{self.cpus_other}/{self.cpus_total} · "
            f"GRES {', '.join(self.gres) if self.gres else 'none'} · "
            f"limit {self.time_limit or 'unset'}"
        )


def _state_token(raw: str) -> str:
    """Match-only normalisation of a raw state token.

    The stored value is never rewritten. Only the blocked-state comparison
    ignores a trailing scheduler flag character (for example ``down*``).
    """

    match = _STATE_TOKEN_RE.match(str(raw).strip().lower())
    return match.group(0) if match else ""


def _parse_int(raw: str, *, field_name: str, line_number: int, line: str) -> int:
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise ResourceDiscoveryError(
            "partition discovery returned a malformed "
            f"{field_name} value {raw!r} on output line {line_number}: {line!r}. "
            "The scheduler did not answer in the expected format; re-run the "
            "query, and if it persists the cluster's sinfo format has changed "
            "and the parser must be updated."
        ) from exc


def _parse_cpus(raw: str, *, line_number: int, line: str) -> Tuple[int, int, int, int]:
    parts = [part.strip() for part in str(raw).split("/")]
    if len(parts) != 4:
        raise ResourceDiscoveryError(
            "partition discovery returned a malformed CPU field "
            f"{raw!r} on output line {line_number}: {line!r}. Expected "
            "'allocated/idle/other/total'."
        )
    values = tuple(
        _parse_int(part, field_name="CPU", line_number=line_number, line=line)
        for part in parts
    )
    return values  # type: ignore[return-value]


def _parse_gres(raw: str) -> Tuple[Tuple[str, ...], int]:
    """Return the GRES tokens and the total GPU count they report."""

    tokens: List[str] = []
    gpu_count = 0
    for chunk in str(raw).split(","):
        token = chunk.strip()
        if token.lower() in _EMPTY_GRES_TOKENS:
            continue
        if token not in tokens:
            tokens.append(token)
        components = token.split(":")
        if components and components[0].strip().lower() == "gpu":
            amount = 1
            if len(components) >= 3:
                match = _GRES_COUNT_RE.match(components[2].strip())
                if match:
                    amount = int(match.group(1))
            gpu_count += amount
    return tuple(tokens), gpu_count


def parse_sinfo_output(text: str) -> List[PartitionInfo]:
    """Parse the output of :data:`SINFO_COMMAND` into merged partitions.

    Raises:
        ResourceDiscoveryError: when the output is empty or any row is
            malformed. Every message names the offending line so the failure is
            actionable rather than silently dropped.
    """

    if text is None or not str(text).strip():
        raise ResourceDiscoveryError(
            "partition discovery returned no rows. The scheduler answered with "
            "an empty result, so no partition can be trusted; check that the "
            "account can run 'sinfo' on this cluster."
        )

    order: List[str] = []
    merged: Dict[str, Dict[str, Any]] = {}

    for line_number, raw_line in enumerate(str(text).splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        fields = line.split("|")
        if len(fields) != _SINFO_FIELDS:
            raise ResourceDiscoveryError(
                "partition discovery returned a malformed row on output line "
                f"{line_number}: {raw_line!r}. Expected {_SINFO_FIELDS} "
                "pipe-delimited fields; the cluster's sinfo output does not "
                "match the fixed discovery format."
            )

        raw_partition, availability, state, nodes, cpus, gres, time_limit = fields

        # The scheduler marks the default partition with a trailing '*'. That
        # marker is stripped here and nowhere else: a blanket strip would
        # corrupt every other field.
        partition_field = raw_partition.strip()
        is_default = partition_field.endswith("*")
        name = partition_field.rstrip("*").strip() if is_default else partition_field
        if not name:
            raise ResourceDiscoveryError(
                "partition discovery returned an empty partition name on output "
                f"line {line_number}: {raw_line!r}."
            )

        node_count = _parse_int(
            nodes, field_name="node count", line_number=line_number, line=raw_line
        )
        cpu_values = _parse_cpus(cpus, line_number=line_number, line=raw_line)
        gres_tokens, gpu_count = _parse_gres(gres)

        entry = merged.get(name)
        if entry is None:
            order.append(name)
            merged[name] = {
                "name": name,
                "is_default": is_default,
                "availability": availability.strip(),
                "states": [state.strip()] if state.strip() else [],
                "nodes": node_count,
                "cpus": list(cpu_values),
                "gres": list(gres_tokens),
                "gpu_count": gpu_count,
                "time_limit": time_limit.strip(),
            }
            continue

        # Merge a repeated row for the same partition.
        entry["is_default"] = entry["is_default"] or is_default
        if state.strip() and state.strip() not in entry["states"]:
            entry["states"].append(state.strip())
        entry["nodes"] += node_count
        entry["cpus"] = [a + b for a, b in zip(entry["cpus"], cpu_values)]
        for token in gres_tokens:
            if token not in entry["gres"]:
                entry["gres"].append(token)
        entry["gpu_count"] += gpu_count
        if not entry["time_limit"] and time_limit.strip():
            entry["time_limit"] = time_limit.strip()
        if not entry["availability"] and availability.strip():
            entry["availability"] = availability.strip()

    if not order:
        raise ResourceDiscoveryError(
            "partition discovery returned no usable rows. Every line was blank, "
            "so no partition can be trusted."
        )

    return [
        PartitionInfo(
            name=merged[name]["name"],
            is_default=merged[name]["is_default"],
            availability=merged[name]["availability"],
            states=tuple(merged[name]["states"]),
            nodes=merged[name]["nodes"],
            cpus_allocated=merged[name]["cpus"][0],
            cpus_idle=merged[name]["cpus"][1],
            cpus_other=merged[name]["cpus"][2],
            cpus_total=merged[name]["cpus"][3],
            gres=tuple(merged[name]["gres"]),
            gpu_count=merged[name]["gpu_count"],
            time_limit=merged[name]["time_limit"],
        )
        for name in order
    ]


def discover_partitions(
    connection: Any, timeout: int = DEFAULT_DISCOVERY_TIMEOUT
) -> List[PartitionInfo]:
    """Run the one read-only discovery command through *connection*.

    Args:
        connection: An already-connected object exposing
            ``execute(command, timeout=...) -> (stdout, stderr, exit_code)``.
            No SSH client, socket or subprocess is created here.
        timeout: Wall-clock budget for the single command, in seconds.

    Returns:
        The merged partition inventory, in scheduler order.

    Raises:
        ResourceDiscoveryError: on a non-zero exit status, an empty answer, a
            malformed row, or a transport failure.
    """

    if connection is None:
        raise ResourceDiscoveryError(
            "partition discovery needs an open connection; none was supplied. "
            "Open a connection first, then query."
        )

    try:
        stdout, stderr, exit_code = connection.execute(SINFO_COMMAND, timeout=timeout)
    except Exception as exc:  # transport / not-connected / timeout
        raise ResourceDiscoveryError(
            "partition discovery could not run the read-only query: "
            f"{exc}. No inventory is available, so no plan may fall back."
        ) from exc

    if exit_code != 0:
        detail = (stderr or "").strip() or "no error output"
        raise ResourceDiscoveryError(
            "partition discovery failed: the read-only query exited with status "
            f"{exit_code}: {detail}. No inventory is available, so no plan may "
            "fall back."
        )

    return parse_sinfo_output(stdout)


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


def fastsurfer_device_values(image: Optional[str]) -> Optional[frozenset]:
    """Return the ``--device`` values the pinned FastSurfer image supports.

    ``None`` means *unverified*: the image tag could not be matched against
    :data:`FASTSURFER_DEVICE_SUPPORT`, so nothing is assumed about it. The
    planner treats ``None`` as a hard refusal for a CPU plan; it never emits an
    unverified ``--device cpu``.
    """

    if not image:
        return None
    match = _FASTSURFER_VERSION_RE.search(str(image))
    if not match:
        return None
    return FASTSURFER_DEVICE_SUPPORT.get(match.group(1))


@dataclass(frozen=True)
class ResourcePlan:
    """A deterministic, submittable-shaped plan for one workload.

    The plan is data only. Nothing here submits, uploads, deletes or connects.
    """

    workload: str
    requested_mode: str
    device: str
    partitions: Tuple[str, ...]
    partition_arg: str
    cpus: int
    memory: str
    time_limit: str
    max_concurrent: int
    gres: Optional[str]
    module_loads: Tuple[str, ...]
    container_exec_flags: Tuple[str, ...]
    tool_flags: Tuple[str, ...]
    sbatch_directives: Tuple[str, ...]
    umask: str
    discovery: str
    cpu_fallback_used: bool
    fallback_reason: str
    device_flag_verified: bool
    notes: Tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> Dict[str, Any]:
        """Serialise for display, logging or a settings preview."""

        return {
            "workload": self.workload,
            "requested_mode": self.requested_mode,
            "device": self.device,
            "partitions": list(self.partitions),
            "partition_arg": self.partition_arg,
            "cpus": self.cpus,
            "memory": self.memory,
            "time_limit": self.time_limit,
            "max_concurrent": self.max_concurrent,
            "gres": self.gres,
            "module_loads": list(self.module_loads),
            "container_exec_flags": list(self.container_exec_flags),
            "tool_flags": list(self.tool_flags),
            "sbatch_directives": list(self.sbatch_directives),
            "umask": self.umask,
            "discovery": self.discovery,
            "cpu_fallback_used": self.cpu_fallback_used,
            "fallback_reason": self.fallback_reason,
            "device_flag_verified": self.device_flag_verified,
            "notes": list(self.notes),
        }


def _as_str_list(value: Any, *, label: str) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",")]
    elif isinstance(value, (list, tuple)):
        items = [str(part).strip() for part in value]
    else:
        raise ResourcePlanError(
            f"hpc.resources.{label} must be a list of partition names or a "
            f"comma-separated string, not {type(value).__name__}."
        )
    ordered: List[str] = []
    for item in items:
        if item and item not in ordered:
            ordered.append(item)
    return ordered


def _resources_block(config: Mapping[str, Any]) -> Mapping[str, Any]:
    hpc = config.get("hpc") if isinstance(config, Mapping) else None
    if not isinstance(hpc, Mapping):
        raise ResourcePlanError(
            "the configuration has no 'hpc' section, so no resource pools can "
            "be read. Configure hpc.resources before planning a workload."
        )
    resources = hpc.get("resources")
    if not isinstance(resources, Mapping):
        raise ResourcePlanError(
            "hpc.resources is not configured. Add hpc.resources with "
            "allowed_partitions, gpu_partitions, cpu_partitions and workloads "
            "before planning a workload."
        )
    return resources


def _positive_int(value: Any, *, label: str, default: Optional[int] = None) -> int:
    if value is None:
        if default is None:
            raise ResourcePlanError(f"{label} is not configured.")
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ResourcePlanError(f"{label} must be an integer, not {value!r}.") from exc
    if number <= 0:
        raise ResourcePlanError(f"{label} must be greater than zero, not {number}.")
    return number


def _device_block(spec: Mapping[str, Any], device: str) -> Mapping[str, Any]:
    """Return the device-specific resource block, falling back to flat keys."""

    block = spec.get(device)
    if isinstance(block, Mapping):
        return block
    return {}


def _resource_value(
    spec: Mapping[str, Any],
    device_block: Mapping[str, Any],
    key: str,
    *,
    workload: str,
    device: str,
) -> Any:
    if key in device_block:
        return device_block[key]
    if key in spec:
        return spec[key]
    raise ResourcePlanError(
        f"hpc.resources.workloads.{workload} has no '{key}' for the {device} "
        f"device. Set hpc.resources.workloads.{workload}.{device}.{key} (or the "
        f"workload-level '{key}')."
    )


def plan_workload(
    config: Mapping[str, Any],
    workload: str,
    inventory: Optional[Sequence[PartitionInfo]] = None,
) -> ResourcePlan:
    """Plan *workload* from ``hpc.resources`` and an optional discovered inventory.

    Args:
        config: The hydrated application configuration.
        workload: Key under ``hpc.resources.workloads``.
        inventory: The result of a **successful** :func:`discover_partitions`
            call, or ``None`` when no discovery has succeeded. A failed or
            unknown discovery must be passed as ``None``; it can never trigger a
            CPU fallback.

    Returns:
        A deterministic :class:`ResourcePlan`.

    Raises:
        ResourcePlanError: when the pools are not configured, the workload is
            unknown, no eligible partition exists, or a pinned image is known
            not to support a required flag.
    """

    resources = _resources_block(config)
    hpc = config["hpc"]
    slurm = hpc.get("slurm") if isinstance(hpc.get("slurm"), Mapping) else {}

    workloads = resources.get("workloads")
    if not isinstance(workloads, Mapping) or not workloads:
        raise ResourcePlanError(
            "hpc.resources.workloads is empty, so no workload can be planned. "
            "Configure at least one workload entry."
        )
    if workload not in workloads:
        known = ", ".join(sorted(workloads)) or "(none)"
        raise ResourcePlanError(
            f"unknown workload {workload!r}; configured workloads: {known}."
        )

    spec = workloads[workload]
    if not isinstance(spec, Mapping):
        raise ResourcePlanError(
            f"hpc.resources.workloads.{workload} must be a mapping, not "
            f"{type(spec).__name__}."
        )

    mode = str(spec.get("device", "")).strip().lower()
    if mode not in DEVICE_MODES:
        raise ResourcePlanError(
            f"hpc.resources.workloads.{workload}.device must be one of "
            f"{', '.join(DEVICE_MODES)}; got {spec.get('device')!r}."
        )

    allow_cpu_fallback = bool(spec.get("allow_cpu_fallback", False))

    allowed = _as_str_list(resources.get("allowed_partitions"), label="allowed_partitions")
    gpu_pool = _as_str_list(resources.get("gpu_partitions"), label="gpu_partitions")
    cpu_pool = _as_str_list(resources.get("cpu_partitions"), label="cpu_partitions")

    if not gpu_pool and not cpu_pool:
        raise ResourcePlanError(
            "hpc.resources defines no partition pools. Configure "
            "hpc.resources.gpu_partitions and/or hpc.resources.cpu_partitions "
            "before planning a workload."
        )

    notes: List[str] = []
    discovery = "inventory" if inventory is not None else "none"
    if inventory is None:
        notes.append(
            "No successful partition discovery was supplied, so the plan uses "
            "the configured pools only."
        )
    else:
        notes.append(
            "Discovery reports partition metadata only; it is not proof that a "
            "resource is free. The scheduler decides placement."
        )

    by_name: Dict[str, PartitionInfo] = {}
    if inventory is not None:
        for info in inventory:
            by_name.setdefault(info.name, info)

    def _candidates(pool: List[str], *, need_gpu: bool) -> List[str]:
        eligible: List[str] = []
        for name in pool:
            if allowed and name not in allowed:
                continue
            if inventory is not None:
                info = by_name.get(name)
                if info is None or not info.usable:
                    continue
                if need_gpu and not info.has_gpu:
                    continue
            eligible.append(name)
        return eligible

    gpu_candidates = _candidates(gpu_pool, need_gpu=True)
    cpu_candidates = _candidates(cpu_pool, need_gpu=False)

    fallback_used = False
    fallback_reason = ""

    if mode == "gpu":
        device = "gpu"
        chosen = gpu_candidates
        if not chosen:
            raise ResourcePlanError(
                f"workload {workload!r} requires a GPU partition, but no "
                "configured GPU partition is eligible"
                + (
                    " after discovery filtering."
                    if inventory is not None
                    else " (no successful discovery was supplied)."
                )
                + " Configure hpc.resources.gpu_partitions, or switch the "
                "workload to 'auto' with allow_cpu_fallback."
            )
    elif mode == "cpu":
        device = "cpu"
        chosen = cpu_candidates
        if not chosen:
            raise ResourcePlanError(
                f"workload {workload!r} requires a CPU partition, but no "
                "configured CPU partition is eligible"
                + (
                    " after discovery filtering."
                    if inventory is not None
                    else " (no successful discovery was supplied)."
                )
            )
    else:  # auto
        if gpu_candidates:
            device = "gpu"
            chosen = gpu_candidates
        elif inventory is None:
            raise ResourcePlanError(
                f"workload {workload!r} is in 'auto' mode and no configured GPU "
                "partition is available, but no successful discovery was "
                "supplied. A CPU fallback requires a successful discovery that "
                "proves no configured GPU partition is usable; a failed or "
                "unknown discovery never triggers a fallback."
            )
        elif not allow_cpu_fallback:
            raise ResourcePlanError(
                f"workload {workload!r} is in 'auto' mode and discovery shows no "
                "usable configured GPU partition, but allow_cpu_fallback is "
                "false. Enable allow_cpu_fallback to permit a CPU plan."
            )
        elif not cpu_candidates:
            raise ResourcePlanError(
                f"workload {workload!r} is in 'auto' mode, discovery shows no "
                "usable configured GPU partition, and no configured CPU "
                "partition is eligible either."
            )
        else:
            device = "cpu"
            chosen = cpu_candidates
            fallback_used = True
            fallback_reason = (
                "a successful discovery proved that no configured GPU partition "
                "is usable"
            )
            notes.append(
                "CPU fallback was chosen before submission. There is no runtime "
                "GPU-failure to CPU rerun."
            )

    device_block = _device_block(spec, device)

    cpus = _positive_int(
        _resource_value(spec, device_block, "cpus", workload=workload, device=device),
        label=f"hpc.resources.workloads.{workload}.{device}.cpus",
    )
    memory = str(
        _resource_value(spec, device_block, "mem", workload=workload, device=device)
    ).strip()
    if not memory:
        raise ResourcePlanError(
            f"hpc.resources.workloads.{workload}.{device}.mem is empty."
        )
    time_limit = str(
        _resource_value(spec, device_block, "time", workload=workload, device=device)
    ).strip()
    if not time_limit:
        raise ResourcePlanError(
            f"hpc.resources.workloads.{workload}.{device}.time is empty."
        )

    max_concurrent = _positive_int(
        spec.get("max_concurrent", slurm.get("max_concurrent_jobs")),
        label=f"hpc.resources.workloads.{workload}.max_concurrent",
    )

    # --- device-specific execution options --------------------------------
    modules_cfg = resources.get("modules") if isinstance(resources.get("modules"), Mapping) else {}
    container_module = str(modules_cfg.get("container", "") or "").strip()
    gpu_module = str(modules_cfg.get("gpu", "") or "").strip()

    module_loads: List[str] = []
    if container_module:
        module_loads.append(container_module)
    if device == "gpu" and gpu_module:
        module_loads.append(gpu_module)

    gres: Optional[str] = None
    container_exec_flags: Tuple[str, ...] = ()
    tool_flags: Tuple[str, ...] = ()
    # True when every device-specific tool flag in this plan was verified
    # against a known-good source. A plan is only ever produced when this
    # holds: an unverifiable device flag refuses planning instead of being
    # emitted. It is also True for a GPU plan, which emits no device flag.
    device_flag_verified = True

    if device == "gpu":
        gres = str(device_block.get("gres", spec.get("gres", "gpu:1")) or "gpu:1")
        container_exec_flags = ("--nv",)
    else:
        # A CPU plan never requests a generic resource, never loads a GPU
        # module and never passes the GPU container flag.
        container_exec_flags = ()
        family = str(spec.get("device_flag_family", "") or "").strip().lower()
        if family == "fastsurfer":
            image_key = str(spec.get("container_image_key", "") or "").strip()
            images = hpc.get("singularity_images")
            image = ""
            if image_key and isinstance(images, Mapping):
                image = str(images.get(image_key, "") or "")
            supported = fastsurfer_device_values(image)
            if supported is None:
                # Fail closed. An unrecognised image tag is never assumed to
                # support '--device cpu'; no unverified plan is emitted.
                raise ResourcePlanError(
                    f"a CPU plan for workload {workload!r} needs the "
                    "'--device cpu' flag, but the pinned FastSurfer image "
                    f"{image or '(not configured)'!r} could not be verified "
                    "against a known --device value list. Verified image "
                    "versions: "
                    + (
                        ", ".join(sorted(FASTSURFER_DEVICE_SUPPORT))
                        or "(none)"
                    )
                    + ". Pin one of those versions under "
                    f"hpc.singularity_images.{image_key or '<container_image_key>'}"
                    ", or configure the workload for a GPU device mode. No "
                    "unverified '--device cpu' plan is produced."
                )
            if "cpu" not in supported:
                raise ResourcePlanError(
                    "the pinned FastSurfer image "
                    f"{image!r} does not support '--device cpu' "
                    f"(supported: {', '.join(sorted(supported))}). A CPU plan "
                    "cannot be produced for this image."
                )
            tool_flags = ("--device", "cpu")
            device_flag_verified = True

    directives: List[str] = [f"#SBATCH --partition={','.join(chosen)}"]
    account = str(slurm.get("account", "") or "").strip()
    if account:
        directives.append(f"#SBATCH --account={account}")
    if gres:
        directives.append(f"#SBATCH --gres={gres}")
    directives.append(f"#SBATCH --cpus-per-task={cpus}")
    directives.append(f"#SBATCH --mem={memory}")
    directives.append(f"#SBATCH --time={time_limit}")

    umask = str(slurm.get("umask", "") or "").strip()

    return ResourcePlan(
        workload=workload,
        requested_mode=mode,
        device=device,
        partitions=tuple(chosen),
        partition_arg=",".join(chosen),
        cpus=cpus,
        memory=memory,
        time_limit=time_limit,
        max_concurrent=max_concurrent,
        gres=gres,
        module_loads=tuple(module_loads),
        container_exec_flags=container_exec_flags,
        tool_flags=tool_flags,
        sbatch_directives=tuple(directives),
        umask=umask,
        discovery=discovery,
        cpu_fallback_used=fallback_used,
        fallback_reason=fallback_reason,
        device_flag_verified=device_flag_verified,
        notes=tuple(notes),
    )
