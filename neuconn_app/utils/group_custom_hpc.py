"""Dry-run planner for the custom voxelwise group model HPC route (Stage 3).

This module is the **only** place that describes how a custom-voxel run *would*
reach the cluster.  It is deliberately small and additive: the existing voxel /
matrix / mixed-design routes of ``script/hpc_submit_group_level.py`` are
untouched.

**This route is a planner only.  Execution is disabled.**
-----------------------------------------------------------------
``prepare_custom_voxel_submission`` refuses every non-dry-run call.  There is no
live path here: no application configuration is loaded, no ``HPCConnection`` is
constructed, no capability preflight is executed, no file is uploaded, no log or
SLURM script is written and no subprocess is started.  The remote backend
script, the R script, the pinned pTFCE R library, FSL ``smoothest`` and every
subject-level map must already be provisioned on the cluster by an
administrator; nothing in this module deploys them, and the live route has
never been exercised.

``remote_capability_preflight`` and ``upload_required_inputs`` are **not** an
enabled execution route.  They are retained only as the documented shape of the
checks and of the transfer, directly unit-testable against a fake connection;
nothing in this module calls them.

CLI contract
------------
``script/hpc_submit_group_level.py --kind custom_voxel`` requires ``--spec`` on
the command line.  The ModelSpec is parsed, validated and gated **before** any
configuration file is read, so a spec (or an acknowledgement) supplied only
through ``--custom-voxel-config`` is refused rather than silently honoured.

What it guarantees
------------------
* the ModelSpec is parsed and validated and the research gate is applied
  **before** anything else happens -- before any configuration load, connection,
  preflight, upload, log/script write or subprocess;
* ``--output`` and ``--allowed-derivatives-root`` must be absolute remote paths
  without a ``..`` traversal segment, and the output must resolve strictly
  inside the allowed root -- validated before anything is planned;
* every required upload (model spec, map manifest, participant metadata, mask)
  is listed explicitly and a missing / unreadable local file **blocks** the
  plan; an optional session-metadata table and an optional external tool config
  are uploaded the same way and are **never** forwarded as a local path;
* an absent optimizer option emits **no** flag, so the remote backend keeps its
  own documented default (a literal ``None`` token is never forwarded);
* the remote capability preflight commands that *would* be run are produced for
  inspection (they check ``Rscript``, the pinned pTFCE package version, its R
  dependencies and FSL ``smoothest``), but they are never executed here;
* every remote path (R library, R script, ``smoothest``) is config-driven;
  nothing is hardcoded to a user, home directory or host;
* a dry-run returns the resolved upload plan, the preflight commands, the exact
  backend flags and the SLURM script and **never** uploads, never connects and
  never submits a job.
"""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

from .group_model_spec import (
    SUPPORTED_ESTIMATOR_INFERENCE,
    SUPPORTED_ESTIMATOR_RESPONSE,
    ModelSpec,
    ModelSpecError,
)
from .group_ptfce_adapter import PINNED_PTFCE_VERSION
from .group_voxel_research_gate import (
    RESEARCH_GATE_VERSION,
    assert_research_gate,
    calibration_stamp,
    requires_research_acknowledgement,
)

__all__ = [
    "CUSTOM_VOXEL_KIND",
    "REQUIRED_UPLOAD_KEYS",
    "OPTIONAL_UPLOAD_KEYS",
    "DRY_RUN_ONLY_MESSAGE",
    "CustomVoxelHPCError",
    "CustomVoxelUpload",
    "CustomVoxelGate",
    "load_model_spec",
    "resolve_acknowledgement",
    "enforce_research_gate",
    "validate_output_paths",
    "build_upload_plan",
    "build_backend_command",
    "build_preflight_commands",
    "remote_capability_preflight",
    "upload_required_inputs",
    "generate_slurm_script",
    "prepare_custom_voxel_submission",
]

#: ``--kind`` value that selects the custom voxel model route.
CUSTOM_VOXEL_KIND = "custom_voxel"

#: Option keys that must be present (and resolvable) before a plan is produced.
REQUIRED_UPLOAD_KEYS = ("spec", "map_manifest", "participants", "mask")

#: Option keys that are uploaded **only when supplied**.  They are validated,
#: collision-checked and referenced by their *remote* path exactly like a
#: required upload, so a local path can never leak into the remote command.
OPTIONAL_UPLOAD_KEYS = ("session_metadata", "external_tool_config")

#: The single, explicit refusal used for every non-dry-run request.
DRY_RUN_ONLY_MESSAGE = (
    "the custom voxelwise HPC route is a DRY-RUN PLANNER ONLY: execution is "
    "disabled and this route has never been exercised against a live cluster. "
    "Re-run with --dry-run (dry_run=True) to inspect the resolved upload plan, "
    "the preflight commands, the exact backend flags and the SLURM script. "
    "Nothing was connected, nothing was uploaded, no log or script was written "
    "and no job was submitted."
)


class CustomVoxelHPCError(RuntimeError):
    """Raised when a required upload, the gate or the planner contract fails."""


@dataclass(frozen=True)
class CustomVoxelUpload:
    """One required local file and the remote path it must land on."""

    key: str
    local_path: str
    remote_path: str

    def to_dict(self) -> dict[str, str]:
        return {
            "key": self.key,
            "local_path": self.local_path,
            "remote_path": self.remote_path,
        }


@dataclass(frozen=True)
class CustomVoxelGate:
    """The resolved, validated ModelSpec identity and gate decision."""

    spec: ModelSpec
    estimator: str
    inference: str
    acknowledged: bool
    gated: bool
    spec_hash: str
    statistical_hash: str
    calibration: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "estimator": self.estimator,
            "inference": self.inference,
            "response_unit": self.spec.response_unit,
            "research_gate_version": RESEARCH_GATE_VERSION,
            "gated_combination": self.gated,
            "research_acknowledged": self.acknowledged,
            "spec_hash": self.spec_hash,
            "statistical_hash": self.statistical_hash,
            "calibration": dict(self.calibration),
        }


@dataclass(frozen=True)
class CustomVoxelSubmission:
    """The resolved, validated (dry-run only) submission description."""

    kind: str
    backend_command: str
    slurm_script: str
    uploads: tuple[CustomVoxelUpload, ...]
    preflight_commands: tuple[str, ...]
    dry_run: bool
    remote_dir: str
    preflight_result: Mapping[str, Any] = field(default_factory=dict)
    estimator: str = ""
    inference: str = ""
    spec_hash: str = ""
    statistical_hash: str = ""
    research_acknowledged: bool = False
    gated_combination: bool = False
    calibration: Mapping[str, Any] = field(default_factory=dict)
    backend_command_tokens: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "backend_command": self.backend_command,
            "backend_command_tokens": list(self.backend_command_tokens),
            "slurm_script": self.slurm_script,
            "uploads": [upload.to_dict() for upload in self.uploads],
            "preflight_commands": list(self.preflight_commands),
            "dry_run": self.dry_run,
            "remote_dir": self.remote_dir,
            "preflight_result": dict(self.preflight_result),
            "estimator": self.estimator,
            "inference": self.inference,
            "spec_hash": self.spec_hash,
            "statistical_hash": self.statistical_hash,
            "research_acknowledged": self.research_acknowledged,
            "gated_combination": self.gated_combination,
            "research_gate_version": RESEARCH_GATE_VERSION,
            "calibration": dict(self.calibration),
            "execution": "disabled (dry-run planner only)",
        }


def load_model_spec(spec_path: Any) -> ModelSpec:
    """Parse and validate the ModelSpec JSON payload.

    This runs **before** any configuration load, connection, preflight, upload,
    log/script write or subprocess, so an invalid spec is refused with an
    actionable message and no traceback.
    """
    if spec_path is None or not str(spec_path).strip():
        raise CustomVoxelHPCError(
            "custom voxel submission requires --spec (the ModelSpec JSON payload); "
            "it is read and validated before anything else happens"
        )
    path = Path(str(spec_path)).expanduser()
    if not path.exists():
        raise CustomVoxelHPCError(
            f"the model spec does not exist locally: {path}"
        )
    if not path.is_file():
        raise CustomVoxelHPCError(f"the model spec is not a file: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CustomVoxelHPCError(f"cannot read the model spec {path}: {exc}") from exc
    try:
        spec = ModelSpec.from_dict(payload, "spec")
    except (ModelSpecError, ValueError, TypeError) as exc:
        raise CustomVoxelHPCError(f"invalid model spec {path}: {exc}") from exc

    supported_response = SUPPORTED_ESTIMATOR_RESPONSE.get(spec.estimator)
    if supported_response is not None and spec.response_unit not in supported_response:
        raise CustomVoxelHPCError(
            f"invalid model spec {path}: estimator {spec.estimator!r} does not "
            f"support response_unit {spec.response_unit!r}; supported response "
            f"units are {list(supported_response)}"
        )
    supported_inference = SUPPORTED_ESTIMATOR_INFERENCE.get(spec.estimator)
    if supported_inference is not None and spec.inference not in supported_inference:
        raise CustomVoxelHPCError(
            f"invalid model spec {path}: inference {spec.inference!r} is not "
            f"supported for estimator {spec.estimator!r}; supported methods are "
            f"{list(supported_inference)}"
        )
    return spec


def resolve_acknowledgement(value: Any) -> bool:
    """Coerce the acknowledgement option to the literal boolean it must be.

    ``None`` (absent) and ``False`` both mean "no acknowledgement".  Anything
    that is not a Python ``bool`` -- a string such as ``"true"``, an integer
    such as ``1`` or any other truthy object -- is **refused**: only an explicit
    boolean acknowledgement counts, and a truthy non-boolean must never be
    silently promoted into a flag.
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    raise CustomVoxelHPCError(
        "research_acknowledgement must be the literal boolean True or False; got "
        f"{value!r} ({type(value).__name__}). A truthy string or integer is not an "
        "acknowledgement and is refused."
    )


def enforce_research_gate(*, spec_path: Any, acknowledged: Any) -> CustomVoxelGate:
    """Parse the spec and apply the research gate before anything else.

    Every MixedLM run -- ``inference`` ``none``, ``fdr`` and ``ptfce`` alike --
    requires the literal boolean ``True``.  An ungated pooled / ANCOVA plan
    stays possible in a dry run.
    """
    spec = load_model_spec(spec_path)
    ack = resolve_acknowledgement(acknowledged)
    try:
        assert_research_gate(spec.estimator, spec.inference, ack)
    except ValueError as exc:  # ResearchGateError
        raise CustomVoxelHPCError(str(exc)) from exc
    return CustomVoxelGate(
        spec=spec,
        estimator=str(spec.estimator),
        inference=str(spec.inference),
        acknowledged=ack,
        gated=requires_research_acknowledgement(spec.estimator, spec.inference),
        spec_hash=spec.spec_hash,
        statistical_hash=spec.statistical_hash,
        calibration=calibration_stamp(
            spec.estimator, spec.inference, acknowledged=ack
        ),
    )


def _require(options: Mapping[str, Any], key: str) -> str:
    value = options.get(key)
    if value is None or not str(value).strip():
        raise CustomVoxelHPCError(
            f"custom voxel submission requires --{key.replace('_', '-')}"
        )
    return str(value)


def build_upload_plan(options: Mapping[str, Any], remote_dir: str) -> tuple[CustomVoxelUpload, ...]:
    """List the uploads, refusing a missing or unreadable local file.

    Every required key is listed; an optional key
    (:data:`OPTIONAL_UPLOAD_KEYS`) is listed only when it is actually supplied,
    and it is then validated exactly like a required upload so it can be
    referenced by its **remote** path.

    ``remote_dir`` describes the cluster filesystem, so it is validated
    lexically: it must be a non-empty **absolute** remote path with no ``..``
    traversal segment, and the remote target is built from the normalised path
    (:class:`PurePosixPath`), never from the local filesystem.

    Two files may legitimately share a basename (a project that keeps
    ``spec.json`` / ``participants.json`` / ``mask.json`` side by side, for
    example).  Because the remote path is derived from the basename, that would
    silently overwrite one upload with another, so a duplicate remote target is
    **refused with an actionable error before anything is uploaded**.
    """
    if not str(remote_dir).strip():
        raise CustomVoxelHPCError(
            "a remote upload directory is required (config-driven, no default)"
        )
    remote_root = _require_remote_dir(remote_dir)
    uploads: list[CustomVoxelUpload] = []
    for key in REQUIRED_UPLOAD_KEYS:
        local = _require(options, key)
        uploads.append(_upload_for(key, local, remote_root))
    for key in OPTIONAL_UPLOAD_KEYS:
        raw = options.get(key)
        if raw is None or not str(raw).strip():
            continue
        uploads.append(_upload_for(key, str(raw), remote_root))

    by_remote: dict[str, list[str]] = {}
    for upload in uploads:
        by_remote.setdefault(upload.remote_path, []).append(upload.key)
    collisions = {
        remote: keys for remote, keys in by_remote.items() if len(keys) > 1
    }
    if collisions:
        detail = "; ".join(
            f"{remote} <- {sorted(keys)}" for remote, keys in sorted(collisions.items())
        )
        raise CustomVoxelHPCError(
            "required uploads collide on the remote target (they share a "
            f"basename): {detail}. Rename the local files or upload into "
            "separate remote directories; nothing was uploaded."
        )
    return tuple(uploads)


def _upload_for(key: str, local: str, remote_root: PurePosixPath) -> CustomVoxelUpload:
    path = Path(local).expanduser()
    if not path.exists():
        raise CustomVoxelHPCError(
            f"required upload for {key!r} does not exist locally: {path}"
        )
    if not path.is_file():
        raise CustomVoxelHPCError(
            f"required upload for {key!r} is not a file: {path}"
        )
    return CustomVoxelUpload(
        key=key,
        local_path=str(path),
        remote_path=str(remote_root / path.name),
    )


def _optional_remote_path(
    options: Mapping[str, Any],
    remote_paths: Mapping[str, str],
    key: str,
) -> str | None:
    """The **remote** path of an optional upload, or ``None`` when unset.

    A supplied option with no resolved remote path is refused rather than
    forwarded: a local path must never reach the remote command line.
    """
    raw = options.get(key)
    if raw is None or not str(raw).strip():
        return None
    remote = remote_paths.get(key)
    if not remote:
        raise CustomVoxelHPCError(
            f"{key} was supplied but no remote upload path was resolved for it; "
            "the local path is never forwarded to the remote backend. List it in "
            "the upload plan (it is uploaded like a required input) or remove the "
            "option."
        )
    return str(remote)


def _optimizer_chain(value: Any) -> str:
    """Normalise an optimizer chain option, or ``""`` when it is absent.

    ``None`` means "not supplied" and must produce **no** flag: stringifying it
    would forward a literal ``None`` token to the remote backend.
    """
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        items = [str(item).strip() for item in value if str(item).strip()]
        return ",".join(items)
    if not isinstance(value, str):
        raise CustomVoxelHPCError(
            "mixedlm_methods must be a comma separated string, a sequence of "
            f"optimizer names, or None (absent); got {value!r} "
            f"({type(value).__name__})"
        )
    return value.strip()


def _int_option(value: Any, *, option: str) -> int:
    """Coerce an integer option, refusing anything that is not one.

    A bare ``int()`` would raise ``ValueError`` / ``TypeError`` and surface as a
    traceback, and a fractional float would be silently truncated; both are
    refused here with an actionable :class:`CustomVoxelHPCError` instead.
    """
    if isinstance(value, bool):
        raise CustomVoxelHPCError(
            f"{option} must be an integer, not a boolean; got {value!r}"
        )
    if isinstance(value, float) and not float(value).is_integer():
        raise CustomVoxelHPCError(
            f"{option} must be a whole number; got {value!r}"
        )
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise CustomVoxelHPCError(
            f"{option} must be an integer; got {value!r} "
            f"({type(value).__name__})"
        ) from exc


def _remote_pure_path(value: Any, *, flag: str) -> PurePosixPath:
    """Validate one **remote** path lexically and return it normalised.

    The paths describe the cluster filesystem, so validation must never touch
    the local filesystem: :class:`PurePosixPath` normalises ``.`` segments and
    duplicate separators purely lexically, so a local symlink cannot change the
    outcome.  Absolute is still required and a ``..`` segment is still refused.
    """
    text = "" if value is None else str(value).strip()
    if not text:
        raise CustomVoxelHPCError(f"{flag} is required and must not be empty")
    candidate = PurePosixPath(text)
    if not candidate.is_absolute():
        raise CustomVoxelHPCError(
            f"{flag} must be an absolute remote path; got {value!r}"
        )
    if ".." in candidate.parts:
        raise CustomVoxelHPCError(
            f"{flag} must not contain a '..' traversal segment; got {value!r}"
        )
    return candidate


def validate_output_paths(options: Mapping[str, Any]) -> None:
    """Refuse a relative, traversing or unconfined remote run directory.

    Both paths are **remote** paths: they must be absolute, must not carry a
    ``..`` traversal segment, and the run output must lie strictly inside the
    allowed derivatives root (never the root itself).  Containment is checked on
    the lexically normalised paths (:class:`PurePosixPath`), so no local
    symlink and no local filesystem state can influence a remote validation, and
    the paths are never required to exist.
    """
    output = _require(options, "output")
    allowed_root = _require(options, "allowed_derivatives_root")
    resolved_root = _remote_pure_path(
        allowed_root, flag="--allowed-derivatives-root"
    )
    resolved_output = _remote_pure_path(output, flag="--output")
    if resolved_output == resolved_root:
        raise CustomVoxelHPCError(
            f"--output {output!r} is the allowed derivatives root itself; a "
            "dedicated sub-directory is required"
        )
    if resolved_root not in resolved_output.parents:
        raise CustomVoxelHPCError(
            f"--output {output!r} resolves to {resolved_output} which is outside "
            f"the allowed derivatives root {resolved_root}; nothing was planned"
        )


def _require_remote_dir(remote_dir: Any) -> PurePosixPath:
    """The remote upload directory: non-empty, absolute and traversal-free."""
    if not str(remote_dir or "").strip():
        raise CustomVoxelHPCError(
            "a remote upload directory is required (config-driven, no default)"
        )
    return _remote_pure_path(remote_dir, flag="remote_dir")


def _require_backend_script(backend_script: Any) -> str:
    """The remote backend entry point must be a non-empty, actionable value."""
    text = "" if backend_script is None else str(backend_script).strip()
    if not text:
        raise CustomVoxelHPCError(
            "a config-driven backend_script is required (no default is "
            "provided): it is the remote path of the backend CLI that the "
            "planned command would run"
        )
    return text


def build_backend_command(
    options: Mapping[str, Any],
    *,
    remote_paths: Mapping[str, str],
    backend_script: str,
) -> str:
    """Build the remote ``group_custom_voxel_stats.py`` command.

    ``remote_paths`` maps every upload key to its remote path, so the command
    never points at a local path.

    The MixedLM optimizer options are **forwarded verbatim as canonical backend
    flags** -- no optimizer policy is resolved here.  The remote backend is the
    single place that turns ``--mixedlm-methods`` /
    ``--mixedlm-single-method`` / ``--mixedlm-maxiter`` /
    ``--mixedlm-reml`` / ``--no-mixedlm-reml`` into a :class:`MixedLMPolicy`.
    An option that is absent (``None``) emits **no** flag at all, so the backend
    keeps its own documented default; a literal ``None`` token is never
    forwarded.  ``mixedlm_reml`` uses a ``None`` sentinel so an explicit
    ``False`` survives and is emitted as ``--no-mixedlm-reml``.
    """
    validate_output_paths(options)
    parts = ["python3", shlex.quote(_require_backend_script(backend_script))]
    parts += ["--spec", shlex.quote(remote_paths["spec"])]
    parts += ["--map-manifest", shlex.quote(remote_paths["map_manifest"])]
    parts += ["--participants", shlex.quote(remote_paths["participants"])]
    session_metadata = _optional_remote_path(options, remote_paths, "session_metadata")
    if session_metadata:
        parts += ["--session-metadata", shlex.quote(session_metadata)]
    parts += ["--mask", shlex.quote(remote_paths["mask"])]
    parts += ["--output", shlex.quote(_require(options, "output"))]
    parts += [
        "--allowed-derivatives-root",
        shlex.quote(_require(options, "allowed_derivatives_root")),
    ]
    tool_config = _optional_remote_path(options, remote_paths, "external_tool_config")
    if tool_config:
        parts += ["--external-tool-config", shlex.quote(tool_config)]
    if options.get("nonfinite_policy"):
        parts += ["--nonfinite-policy", shlex.quote(str(options["nonfinite_policy"]))]
    if options.get("chunk_size"):
        parts += [
            "--chunk-size",
            str(_int_option(options["chunk_size"], option="chunk_size")),
        ]
    if options.get("ptfce_directions"):
        parts += [
            "--ptfce-directions",
            shlex.quote(str(options["ptfce_directions"])),
        ]

    chain = _optimizer_chain(options.get("mixedlm_methods"))
    if chain:
        parts += ["--mixedlm-methods", shlex.quote(chain)]
    raw_single = options.get("mixedlm_single_method")
    single = "" if raw_single is None else str(raw_single).strip()
    if single:
        parts += ["--mixedlm-single-method", shlex.quote(single)]
    maxiter = options.get("mixedlm_maxiter")
    if maxiter is not None:
        number = _int_option(maxiter, option="mixedlm_maxiter")
        if number < 1:
            raise CustomVoxelHPCError(
                f"mixedlm_maxiter must be >= 1; got {maxiter!r}"
            )
        parts += ["--mixedlm-maxiter", str(number)]
    reml = options.get("mixedlm_reml")
    if reml is not None:
        if not isinstance(reml, bool):
            raise CustomVoxelHPCError(
                "mixedlm_reml must be a boolean or None (absent); got "
                f"{reml!r} ({type(reml).__name__})"
            )
        parts.append("--mixedlm-reml" if reml else "--no-mixedlm-reml")

    acknowledgement = resolve_acknowledgement(options.get("research_acknowledgement"))
    if acknowledgement:
        parts.append("--research-acknowledgement")
    if options.get("overwrite") is True:
        parts.append("--overwrite")
    return " ".join(parts)


def build_preflight_commands(
    *,
    rscript: str,
    r_library: str | None,
    smoothest: str,
    pinned_ptfce_version: str = PINNED_PTFCE_VERSION,
) -> tuple[str, ...]:
    """The exact remote capability checks that **would** run before a submission.

    They are produced for inspection only: this module never executes them and
    the live route is disabled.  The remote ``Rscript``, the pinned pTFCE
    package, its R dependencies and FSL ``smoothest`` must already be
    provisioned on the cluster by an administrator; nothing here deploys them.
    """
    if not str(rscript).strip():
        raise CustomVoxelHPCError("a config-driven Rscript path is required")
    if not str(smoothest).strip():
        raise CustomVoxelHPCError("a config-driven FSL smoothest path is required")
    env_prefix = ""
    if r_library:
        env_prefix = f"R_LIBS_USER={shlex.quote(str(r_library))} "
    r_check = (
        f"{env_prefix}{shlex.quote(rscript)} -e "
        + shlex.quote(
            "cat(as.character(getRversion())); "
            "for (p in c('pTFCE','oro.nifti','mmand')) { "
            "ok <- requireNamespace(p, quietly=TRUE); "
            "cat('\\n', p, '=', if (ok) as.character(utils::packageVersion(p)) "
            "else 'MISSING', sep='') }; cat('\\n')"
        )
    )
    return (
        f"command -v {shlex.quote(rscript)}",
        f"command -v {shlex.quote(smoothest)}",
        r_check,
    )


def remote_capability_preflight(
    connection: Any,
    commands: Sequence[str],
    *,
    pinned_ptfce_version: str = PINNED_PTFCE_VERSION,
) -> dict[str, Any]:
    """Run the capability checks and refuse to continue on any failure.

    Not reachable from :func:`prepare_custom_voxel_submission`: the planner
    refuses every non-dry-run call, so this helper exists only as the documented
    shape of the check and is exercised against a fake connection in tests.

    ``connection`` only needs an ``execute(command) -> (stdout, stderr, code)``
    method, so a fake connection can be used in tests.
    """
    results: list[dict[str, Any]] = []
    for command in commands:
        stdout, stderr, code = connection.execute(command)
        results.append(
            {
                "command": command,
                "exit_code": int(code),
                "stdout": (stdout or "").strip(),
                "stderr": (stderr or "").strip(),
            }
        )
        if int(code) != 0:
            raise CustomVoxelHPCError(
                f"remote capability preflight failed (exit {code}): {command}\n"
                f"{(stderr or stdout or '').strip()[-1000:]}"
            )

    joined = "\n".join(item["stdout"] for item in results)
    if "pTFCE=" not in joined:
        raise CustomVoxelHPCError(
            "remote capability preflight did not report the pTFCE package version"
        )
    version = joined.split("pTFCE=", 1)[1].split("\n", 1)[0].strip()
    if version != pinned_ptfce_version:
        raise CustomVoxelHPCError(
            f"remote pTFCE version {version!r} does not match the pin "
            f"{pinned_ptfce_version!r}"
        )
    for package in ("oro.nifti", "mmand"):
        if f"{package}=MISSING" in joined:
            raise CustomVoxelHPCError(
                f"remote R dependency {package!r} is missing; refusing to submit"
            )
    return {"ok": True, "ptfce_version": version, "checks": results}


def upload_required_inputs(
    connection: Any,
    uploads: Sequence[CustomVoxelUpload],
) -> None:
    """Upload every required file; any failure blocks the submission.

    Not reachable from :func:`prepare_custom_voxel_submission`: the planner
    refuses every non-dry-run call, so nothing is ever uploaded by this route.

    A binary payload (the NIfTI mask) is transferred with ``upload_file`` when
    the connection provides it.  A connection that only offers the text
    ``write_file`` refuses a binary upload rather than silently corrupting it.
    """
    for upload in uploads:
        local = Path(upload.local_path)
        if not local.exists():
            raise CustomVoxelHPCError(
                f"required upload for {upload.key!r} disappeared: {local}"
            )
        uploader = getattr(connection, "upload_file", None)
        try:
            if callable(uploader):
                connection.mkdir_p(str(Path(upload.remote_path).parent))
                uploader(str(local), upload.remote_path)
                continue
            try:
                payload = local.read_bytes()
            except OSError as exc:
                raise CustomVoxelHPCError(
                    f"cannot read required upload {upload.key!r}: {local}: {exc}"
                ) from exc
            try:
                text = payload.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise CustomVoxelHPCError(
                    f"required upload {upload.key!r} ({local}) is binary and the "
                    "connection offers no binary upload method; refusing to send "
                    "a corrupted file"
                ) from exc
            connection.mkdir_p(str(Path(upload.remote_path).parent))
            connection.write_file(text, upload.remote_path)
        except CustomVoxelHPCError:
            raise
        except Exception as exc:  # noqa: BLE001 - any transport failure blocks
            raise CustomVoxelHPCError(
                f"upload of {upload.key!r} to {upload.remote_path} failed: {exc}"
            ) from exc


def generate_slurm_script(
    *,
    backend_command: str,
    job_name: str,
    log_dir: str,
    time_limit: str | None = None,
    memory: str | None = None,
    cpus: int | None = None,
    partition: str | None = None,
    conda_env: str | None = None,
) -> str:
    """Generate the single (non-array) SLURM script for a custom voxel run.

    The text is returned for inspection only; this route never writes it to
    disk and never submits it.
    """
    lines = [
        "#!/bin/bash",
        f"# SLURM custom voxelwise group model job ({job_name})",
        "",
        f"#SBATCH --job-name={job_name}",
    ]
    if time_limit:
        lines.append(f"#SBATCH --time={time_limit}")
    if memory:
        lines.append(f"#SBATCH --mem={memory}")
    if cpus:
        lines.append(f"#SBATCH --cpus-per-task={cpus}")
    if partition:
        lines.append(f"#SBATCH --partition={partition}")
    lines += [
        f"#SBATCH --output={log_dir}/{job_name}_%j.out",
        f"#SBATCH --error={log_dir}/{job_name}_%j.err",
        "",
        "set -euo pipefail",
        "",
    ]
    if conda_env:
        lines += [
            "if [ -f \"$HOME/miniconda3/etc/profile.d/conda.sh\" ]; then",
            "    source \"$HOME/miniconda3/etc/profile.d/conda.sh\"",
            "elif [ -f \"$HOME/anaconda3/etc/profile.d/conda.sh\" ]; then",
            "    source \"$HOME/anaconda3/etc/profile.d/conda.sh\"",
            "fi",
            f"conda activate {conda_env}",
            "",
        ]
    lines += [
        "log_info() { echo \"[$(date +'%Y-%m-%d %H:%M:%S')] [INFO] $*\"; }",
        "log_error() { echo \"[$(date +'%Y-%m-%d %H:%M:%S')] [ERROR] $*\"; }",
        "",
        "log_info \"Starting custom voxelwise group analysis\"",
        "",
        f"if {backend_command}; then",
        "    log_info \"SUCCESS: custom voxelwise group analysis completed\"",
        "else",
        "    log_error \"FAILED: custom voxelwise group analysis\"",
        "    exit 1",
        "fi",
        "",
    ]
    return "\n".join(lines)


def prepare_custom_voxel_submission(
    options: Mapping[str, Any],
    *,
    remote_dir: str,
    backend_script: str,
    rscript: str,
    smoothest: str,
    r_library: str | None = None,
    log_dir: str = "logs",
    job_name: str = "group_custom_voxel",
    time_limit: str | None = None,
    memory: str | None = None,
    cpus: int | None = None,
    partition: str | None = None,
    conda_env: str | None = None,
    connection: Any | None = None,
    dry_run: bool = True,
) -> CustomVoxelSubmission:
    """Resolve a **dry-run only** custom-voxel submission plan.

    Order of operations, and the reason for it:

    1. the ModelSpec is parsed and validated and the research gate is applied.
       This happens before any configuration load, connection, preflight,
       upload, log/script write or subprocess, so a gated MixedLM run without
       the literal boolean ``True`` acknowledgement -- and an invalid spec --
       is refused while nothing has been touched;
    2. anything that is not ``dry_run is True`` is refused: this route is a
       planner only and execution is disabled.  ``connection`` is accepted for
       signature compatibility and is **never** used;
    3. the remote ``--output`` / ``--allowed-derivatives-root`` pair, the remote
       upload directory and the remote backend script are validated (absolute,
       no traversal, output strictly inside the root, non-empty backend script)
       before any upload plan or command is built.

    A dry-run performs **no** connection, **no** upload, **no** log or script
    write and **no** job submission: it returns the resolved plan so a test can
    inspect the exact commands.
    """
    gate = enforce_research_gate(
        spec_path=options.get("spec"),
        acknowledged=options.get("research_acknowledgement"),
    )

    if dry_run is not True:
        raise CustomVoxelHPCError(DRY_RUN_ONLY_MESSAGE)

    # 3. the remote output / allowed root, the remote upload directory and the
    #    remote backend script are validated before anything is planned, so a
    #    relative path, a traversal, an unconfined run directory or a missing
    #    backend entry point never reaches the resolved plan.
    validate_output_paths(options)
    remote_root = _require_remote_dir(remote_dir)
    _require_backend_script(backend_script)

    uploads = build_upload_plan(options, str(remote_root))
    remote_paths = {upload.key: upload.remote_path for upload in uploads}
    backend_command = build_backend_command(
        options, remote_paths=remote_paths, backend_script=backend_script
    )
    preflight_commands = build_preflight_commands(
        rscript=rscript, r_library=r_library, smoothest=smoothest
    )
    script = generate_slurm_script(
        backend_command=backend_command,
        job_name=job_name,
        log_dir=log_dir,
        time_limit=time_limit,
        memory=memory,
        cpus=cpus,
        partition=partition,
        conda_env=conda_env,
    )

    return CustomVoxelSubmission(
        kind=CUSTOM_VOXEL_KIND,
        backend_command=backend_command,
        slurm_script=script,
        uploads=uploads,
        preflight_commands=preflight_commands,
        dry_run=True,
        remote_dir=str(remote_root),
        preflight_result={},
        estimator=gate.estimator,
        inference=gate.inference,
        spec_hash=gate.spec_hash,
        statistical_hash=gate.statistical_hash,
        research_acknowledged=gate.acknowledged,
        gated_combination=gate.gated,
        calibration=gate.calibration,
        backend_command_tokens=tuple(shlex.split(backend_command)),
    )


def submission_to_json(submission: CustomVoxelSubmission) -> str:
    return json.dumps(submission.to_dict(), indent=2, sort_keys=True)
