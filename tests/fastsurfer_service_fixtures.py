"""SYNTHETIC fixtures for the FastSurfer stage-2b-i service tests.

Everything here is synthetic: no real cluster, account, partition, image,
subject or path is named, and no transport is ever opened.  Subject labels are
deliberately outside the audited real study ranges (``sub-901`` and above), and
every remote path uses a ``/srv/synthetic`` prefix.

The configuration is the **real** ``default_config.yaml`` deep-merged with the
real ``longevity_config.yaml`` (so the key layout the services read is the real
one) with every host, user, port, account, remote base and container path
replaced by a synthetic value.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import posixpath
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
for _extra in (REPO_ROOT, REPO_ROOT / "neuconn_app"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from neuconn_app.utils import identity_ledger  # noqa: E402
from neuconn_app.utils.fastsurfer_approvals import hash_payload  # noqa: E402
from neuconn_app.utils.fastsurfer_spec import (  # noqa: E402
    DEVICE_CLASS_CPU,
    DEVICE_CLASS_GPU,
    EVIDENCE_SYNTHETIC,
    ImageCapabilityEvidence,
    NodeCapability,
    PoolCapability,
)
from neuconn_app.utils.projects import Project  # noqa: E402
from tests.fastsurfer_adapter_fixtures import FakeConnection  # noqa: E402

__all__ = [
    "SYNTH_PROJECT_ID",
    "RecordingFakeConnection",
    "SYNTH_BASE",
    "SYNTH_WORK_ROOT",
    "SYNTH_REMOTE_BIDS",
    "SYNTH_SIF_PATH",
    "SYNTH_SIF_SHA",
    "SYNTH_SUBJECTS",
    "SYNTH_USERS",
    "ExplodingConnection",
    "ServiceFakeConnection",
    "deep_merge",
    "service_config",
    "make_project",
    "write_users",
    "auth_settings",
    "make_bids_tree",
    "snapshot_tree",
    "config_image_metadata",
    "config_pools",
    "config_evidence_record",
    "record_identity_decision",
    "write_json",
    "run_file_hashes",
]

SYNTH_PROJECT_ID = "synthproj"
SYNTH_BASE = "/srv/synthetic/project"
SYNTH_WORK_ROOT = f"{SYNTH_BASE}/work"
SYNTH_REMOTE_BIDS = f"{SYNTH_BASE}/bids"
SYNTH_SIF_PATH = "/srv/synthetic/software/fastsurfer-synth.sif"
SYNTH_SIF_SHA = "b" * 64
SYNTH_SUBJECTS: Tuple[str, ...] = ("sub-901", "sub-902")

#: Synthetic accounts written into the temporary users file.
SYNTH_USERS: Dict[str, Dict[str, Any]] = {
    "synth_admin": {
        "role": "admin",
        "projects": [],
        "display_name": "Synthetic Admin",
        "disabled": False,
        "permissions": [],
    },
    "synth_analyst": {
        "role": "analyst",
        "projects": [SYNTH_PROJECT_ID],
        "display_name": "Synthetic Analyst",
        "disabled": False,
        "permissions": [],
    },
    "synth_ra": {
        "role": "ra",
        "projects": [SYNTH_PROJECT_ID],
        "display_name": "Synthetic RA",
        "disabled": False,
        "permissions": [],
    },
    "synth_other": {
        "role": "analyst",
        "projects": ["otherproj"],
        "display_name": "Other Project Analyst",
        "disabled": False,
        "permissions": [],
    },
    "synth_disabled": {
        "role": "admin",
        "projects": [],
        "display_name": "Disabled Admin",
        "disabled": True,
        "permissions": [],
    },
    "synth_confirm": {
        "role": "analyst",
        "projects": [SYNTH_PROJECT_ID],
        "display_name": "Identity Confirmer",
        "disabled": False,
        "permissions": ["identity_confirm"],
    },
}


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def deep_merge(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> Dict[str, Any]:
    """Recursively merge *overlay* over *base* without mutating either."""

    merged: Dict[str, Any] = dict(copy.deepcopy(dict(base)))
    for key, value in dict(overlay).items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _load_real_config() -> Dict[str, Any]:
    config_dir = REPO_ROOT / "neuconn_app" / "config"
    with open(config_dir / "default_config.yaml", "r", encoding="utf-8") as handle:
        default = yaml.safe_load(handle) or {}
    with open(config_dir / "longevity_config.yaml", "r", encoding="utf-8") as handle:
        project = yaml.safe_load(handle) or {}
    return deep_merge(default, project)


def service_config(
    *,
    project_root: Any = None,
    base: str = SYNTH_BASE,
    account: str = "synth_account",
    group: str = "synth_group",
    umask: str = "002",
    **overrides: Any,
) -> Dict[str, Any]:
    """The real merged configuration with every sensitive value replaced."""

    config = _load_real_config()
    root = str(project_root) if project_root is not None else base
    config["project_root"] = root

    hpc = config.setdefault("hpc", {})
    hpc["host"] = "synthetic-host"
    hpc["user"] = "synthuser"
    hpc["port"] = 2222
    hpc["ssh_key"] = None
    remote = hpc.setdefault("remote_paths", {})
    remote["base"] = base
    remote["bids"] = "${base}/bids"
    remote["work"] = "${base}/work"
    remote["fastsurfer"] = "${base}/derivatives/preprocessing/fastsurfer"
    images = hpc.setdefault("singularity_images", {})
    images["fastsurfer"] = SYNTH_SIF_PATH
    images["freesurfer_license"] = "/srv/synthetic/software/license.txt"
    for key in list(images):
        if key not in ("fastsurfer", "freesurfer_license"):
            images[key] = f"/srv/synthetic/software/{key}.sif"
    slurm = hpc.setdefault("slurm", {})
    slurm["account"] = account
    slurm["file_group"] = group
    slurm["umask"] = umask

    paths = config.setdefault("paths", {})
    paths["temp_dir"] = "/tmp/synthetic-neuconn"
    paths["cache_dir"] = "/tmp/synthetic-neuconn-cache"

    for key, value in overrides.items():
        config[key] = value
    return config


def config_image_metadata(config: Mapping[str, Any]) -> Dict[str, str]:
    """The configured image version and manifest digest hex."""

    image = config["hpc"]["fastsurfer"]["image"]
    manifest = str(image["manifest_digest"]).lower()
    return {
        "image_version": str(image["image_version"]),
        "manifest_digest": manifest,
        "image_sha256": manifest.split(":", 1)[1],
    }


def config_pools(
    config: Mapping[str, Any],
    *,
    gpu_verified: bool = True,
    cpu_verified: bool = True,
    gpu_time: str = "1-00:00:00",
    cpu_time: str = "2-00:00:00",
) -> Tuple[PoolCapability, ...]:
    """Verified synthetic pools named after the configured partitions."""

    resources = config["hpc"]["resources"]
    pools: List[PoolCapability] = []
    for index, name in enumerate(resources["gpu_partitions"]):
        pools.append(
            PoolCapability(
                partition=str(name),
                device_class=DEVICE_CLASS_GPU,
                verified=gpu_verified,
                verification_hash="d" * 64 if gpu_verified else "",
                time_limit=gpu_time,
                gres="gpu:1",
                nodes=(
                    NodeCapability(
                        name=f"{name}-node-0{index}",
                        gpu_model="SynthGPU-A",
                        gpu_count=4,
                        driver_version="999.99",
                        runtime_version="12.9",
                    ),
                ),
                notes=("SYNTHETIC pool record.",),
            )
        )
    for index, name in enumerate(resources["cpu_partitions"]):
        pools.append(
            PoolCapability(
                partition=str(name),
                device_class=DEVICE_CLASS_CPU,
                verified=cpu_verified,
                verification_hash="e" * 64 if cpu_verified else "",
                time_limit=cpu_time,
                gres="",
                nodes=(
                    NodeCapability(
                        name=f"{name}-node-0{index}",
                        gpu_model="",
                        gpu_count=0,
                    ),
                ),
                notes=("SYNTHETIC pool record.",),
            )
        )
    return tuple(pools)


def config_evidence_record(
    config: Mapping[str, Any],
    *,
    device: str,
    supports_nv: bool,
    surfaces_supported: bool,
    evidence_kind: str = EVIDENCE_SYNTHETIC,
    sif_sha256: str = SYNTH_SIF_SHA,
    verification_evidence_hash: str = "",
) -> ImageCapabilityEvidence:
    """One capability evidence record bound to the configured image."""

    metadata = config_image_metadata(config)
    return ImageCapabilityEvidence(
        image_version=metadata["image_version"],
        image_sha256=metadata["image_sha256"],
        sif_sha256=sif_sha256,
        device=device,
        supports_nv=supports_nv,
        surfaces_supported=surfaces_supported,
        verification_evidence_hash=verification_evidence_hash or hash_payload(
            {"device": device, "kind": evidence_kind}
        ),
        evidence_kind=evidence_kind,
        verified_at="2026-01-01T00:00:00+00:00",
        notes=("SYNTHETIC test evidence; not a real verification run.",),
    )


# ---------------------------------------------------------------------------
# Project, auth and filesystem
# ---------------------------------------------------------------------------


def make_project(tmp_path: Any, *, project_id: str = SYNTH_PROJECT_ID) -> Project:
    """Build a real :class:`Project` inside *tmp_path* with its ingest layout."""

    root = Path(tmp_path) / "project"
    project = Project(
        id=project_id,
        label="Synthetic Project",
        root=root,
        config_path=root / "config.yaml",
        bids_dir=root / "bids",
        dicom_dir=root / "dicom",
        ingest_dir=root / ".neuconn" / "ingest",
        archive_dir=root / ".neuconn" / "dicom_archive",
        rules_path=root / "ingest_rules.yaml",
        roles=("admin", "analyst"),
        description="SYNTHETIC project for service tests.",
        expected_sessions=("ses-01", "ses-02"),
    )
    project.ensure_layout()
    shutil.copy(
        REPO_ROOT / "neuconn_app" / "config" / "ingest_rules_longevity.yaml",
        project.rules_path,
    )
    return project


def write_users(path: Any, users: Optional[Mapping[str, Mapping[str, Any]]] = None) -> Path:
    """Write a synthetic users file (no password hash is ever verified)."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"users": {name: dict(record) for name, record in (users or SYNTH_USERS).items()}}
    with open(target, "w", encoding="utf-8") as handle:
        yaml.safe_dump(payload, handle, sort_keys=True)
    return target


def auth_settings(project: Project, users: Optional[Mapping[str, Mapping[str, Any]]] = None) -> Dict[str, Any]:
    """Auth settings pointing at a synthetic users file inside the project."""

    users_file = write_users(project.auth_root / "users.yaml", users)
    return {
        "users_file": str(users_file),
        "session_hours": 8,
        "max_failed_attempts": 5,
        "lockout_minutes": 15,
        "min_password_length": 10,
    }


def write_json(path: Any, payload: Any) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True)
    return target


def make_bids_tree(
    root: Any,
    subjects: Mapping[str, Sequence[str]],
    *,
    runs: Any = 2,
    seed: str = "synthetic",
) -> Dict[str, bytes]:
    """Create a synthetic BIDS tree and return ``{relative_path: bytes}``."""

    written: Dict[str, bytes] = {}
    base = Path(root)
    for subject, sessions in subjects.items():
        subject_runs = runs.get(subject, 2) if isinstance(runs, Mapping) else runs
        for session in sessions:
            anat = base / subject / session / "anat"
            anat.mkdir(parents=True, exist_ok=True)
            for index in range(1, int(subject_runs) + 1):
                name = f"{subject}_{session}_run-{index:02d}_T1w.nii.gz"
                content = f"{seed}-{subject}-{session}-{index}".encode("utf-8")
                (anat / name).write_bytes(content)
                written[f"{subject}/{session}/anat/{name}"] = content
    return written


def run_file_hashes(written: Mapping[str, bytes]) -> Dict[str, str]:
    """``{relative_path: sha256}`` of the files written by :func:`make_bids_tree`."""

    return {
        path: hashlib.sha256(content).hexdigest() for path, content in written.items()
    }


def snapshot_tree(root: Any) -> Dict[str, Any]:
    """A deterministic snapshot of a tree, for zero-write assertions."""

    base = Path(root)
    snapshot: Dict[str, Any] = {"__root__": ("dir", base.stat().st_mtime_ns)}
    for path in sorted(base.rglob("*")):
        relative = path.relative_to(base).as_posix()
        stat = path.stat()
        if path.is_dir():
            snapshot[relative + "/"] = ("dir", stat.st_mtime_ns)
        else:
            snapshot[relative] = (
                "file",
                stat.st_size,
                stat.st_mtime_ns,
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
    return snapshot


def record_identity_decision(project: Project, **kwargs: Any) -> Dict[str, Any]:
    """Append one synthetic decision to the identity review ledger."""

    payload = {
        "case_id": "case-synthetic",
        "decision": "confirmed_same",
        "note": "synthetic identity review note",
        "actor": "synth_admin",
        "role": "admin",
        "evidence_sha": "a" * 64,
    }
    payload.update(kwargs)
    return identity_ledger.append_decision(project, **payload)


# ---------------------------------------------------------------------------
# Connections
# ---------------------------------------------------------------------------


class ExplodingConnection:
    """A connection that raises on **any** attribute access.

    It proves that a dry run (and every other zero-connection path) never reads
    a single attribute of the injected connection.
    """

    def __getattr__(self, name: str) -> Any:  # noqa: D105 - deliberate trap
        raise AssertionError(f"the connection must not be touched (attribute {name!r})")


class ServiceFakeConnection:
    """A binary-capable scripted stand-in for ``HPCConnection``.

    It implements ``execute(command, timeout=...) -> (stdout, stderr,
    exit_code)`` plus the optional ``read_file`` / ``write_file`` / ``mkdir_p``
    / ``upload_file`` helpers over an in-memory **bytes** remote file system.  It
    has no ``ssh`` and no ``sftp`` attribute and never opens anything.
    """

    def __init__(
        self,
        *,
        files: Optional[Mapping[str, bytes]] = None,
        dirs: Optional[Iterable[str]] = None,
        responses: Optional[Sequence[Any]] = None,
        sbatch_responses: Optional[Sequence[Any]] = None,
        squeue_responses: Optional[Sequence[Any]] = None,
        sacct_responses: Optional[Sequence[Any]] = None,
        with_write_api: bool = True,
        with_upload_file: bool = True,
        symlink_prefixes: Optional[Mapping[str, str]] = None,
        on_sbatch: Optional[Any] = None,
    ) -> None:
        self.calls: List[str] = []
        self.timeouts: List[int] = []
        self.files: Dict[str, bytes] = dict(files or {})
        self.dirs: List[str] = list(dirs or ())
        self.responses: List[Any] = list(responses or [])
        self.sbatch_responses: List[Any] = list(sbatch_responses or [])
        self.squeue_responses: List[Any] = list(squeue_responses or [])
        self.sacct_responses: List[Any] = list(sacct_responses or [])
        self.writes: List[Tuple[str, bytes]] = []
        self.reads: List[str] = []
        self.uploads: List[Tuple[str, str]] = []
        self.removed: List[str] = []
        self.symlink_prefixes: Dict[str, str] = dict(symlink_prefixes or {})
        self.fail_sha_substrings: List[str] = []
        self.omit_sha_substrings: List[str] = []
        self.rmdir_failure = False
        self.mkdir_failure = False
        #: Substrings whose matching command raises instead of answering.
        self.raise_on_substrings: List[str] = []
        #: Exceptions raised for those commands, in order.
        self.raise_exceptions: List[Any] = []
        #: Optional hook invoked as ``on_sbatch(connection, command)`` right
        #: before an ``sbatch`` command is answered.
        self.on_sbatch: Optional[Any] = on_sbatch
        #: A ``mkdir_p`` whose path contains one of these substrings raises.
        self.fail_mkdir_substrings: List[str] = []
        self.compound_lock_race_target: Optional[str] = None
        if with_write_api:
            self.read_file = self._read_file  # type: ignore[assignment]
            self.write_file = self._write_file  # type: ignore[assignment]
            self.mkdir_p = self._mkdir_p  # type: ignore[assignment]
        if with_upload_file:
            self.upload_file = self._upload_file  # type: ignore[assignment]

    # -- helpers ---------------------------------------------------------
    def _resolve(self, path: str) -> str:
        for lexical, canonical in self.symlink_prefixes.items():
            if path == lexical or path.startswith(lexical + "/"):
                return canonical + path[len(lexical) :]
        return path

    def _path_exists(self, path: str) -> bool:
        known = set(self.files) | set(self.dirs)
        return path in known or any(item.startswith(path + "/") for item in known)

    def _remove_tree(self, path: str) -> None:
        prefix = path.rstrip("/") + "/"
        for key in [item for item in self.files if item == path or item.startswith(prefix)]:
            del self.files[key]
        self.dirs[:] = [
            item for item in self.dirs if item != path and not item.startswith(prefix)
        ]

    def _next(self, queue: List[Any], command: str) -> Tuple[str, str, int]:
        if queue:
            item = queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        raise AssertionError(f"unexpected command: {command}")

    # -- real HPCConnection surface -------------------------------------
    def execute(self, command: str, timeout: int = 60) -> Tuple[str, str, int]:
        self.calls.append(command)
        self.timeouts.append(timeout)
        text = command.strip()
        if text.startswith("sbatch ") and self.on_sbatch is not None:
            self.on_sbatch(self, command)
        for needle in self.raise_on_substrings:
            if needle in text:
                if self.raise_exceptions:
                    raise self.raise_exceptions.pop(0)
                raise RuntimeError(f"simulated failure for {needle!r}")
        parts = shlex.split(text)

        if (
            len(parts) == 9
            and parts[0] == "test"
            and parts[1] == "!"
            and parts[2] == "-e"
            and parts[4] == "&&"
            and parts[5] == "rm"
            and parts[6] == "-rf"
            and parts[7] == "--"
        ):
            sentinel, target = parts[3], parts[8]
            if self.compound_lock_race_target and self.compound_lock_race_target not in self.dirs:
                self.dirs.append(self.compound_lock_race_target)
            if self._path_exists(sentinel):
                return ("", "", 1)
            self.removed.append(target)
            self._remove_tree(target)
            return ("", "", 0)

        if text.startswith("test "):
            if len(parts) == 4 and parts[0] == "test" and parts[1] == "!" and parts[2] == "-e":
                return ("", "", 1 if self._path_exists(parts[3]) else 0)
            if len(parts) == 3 and parts[0] == "test" and parts[1] in ("-f", "-d"):
                path = parts[2]
                if parts[1] == "-f":
                    return ("", "", 0 if path in self.files else 1)
                return ("", "", 0 if self._path_exists(path) and path not in self.files else 1)
            return ("", f"unsupported test command: {text}", 2)

        if text.startswith("rm "):
            if len(parts) == 3 and parts[0] == "rm" and parts[1] == "--":
                path = parts[2]
                if path in self.files:
                    del self.files[path]
                    return ("", "", 0)
                return ("", f"rm: cannot remove '{path}'", 1)
            if len(parts) == 4 and parts[0] == "rm" and parts[1] == "-f" and parts[2] == "--":
                self.files.pop(parts[3], None)
                return ("", "", 0)
            if len(parts) == 4 and parts[0] == "rm" and parts[1] == "-rf" and parts[2] == "--":
                self.removed.append(parts[3])
                self._remove_tree(parts[3])
                return ("", "", 0)
            return ("", f"unsupported rm command: {text}", 2)

        if text.startswith("sha256sum -- "):
            lines: List[str] = []
            for path in parts[2:]:
                content = self.files.get(path)
                if content is None:
                    return ("", f"sha256sum: {path}: No such file or directory", 1)
                digest = hashlib.sha256(content).hexdigest()
                if any(needle in path for needle in self.fail_sha_substrings):
                    digest = "0" * 64
                if any(needle in path for needle in self.omit_sha_substrings):
                    continue
                lines.append(f"{digest}  {path}")
            return ("\n".join(lines) + ("\n" if lines else ""), "", 0)

        if text.startswith("mkdir -p -- "):
            if len(parts) != 4:
                return ("", f"unsupported mkdir command: {text}", 2)
            if parts[3] not in self.dirs:
                self.dirs.append(parts[3])
            return ("", "", 0)

        if text.startswith("mkdir -- "):
            path = parts[2]
            if self.mkdir_failure or path in self.dirs:
                return ("", f"mkdir: cannot create directory '{path}'", 1)
            self.dirs.append(path)
            return ("", "", 0)

        if text.startswith("rmdir -- "):
            path = parts[2]
            if self.rmdir_failure:
                return ("", f"rmdir: failed to remove '{path}'", 1)
            if path not in self.dirs:
                return ("", f"rmdir: failed to remove '{path}'", 1)
            if any(item.startswith(path + "/") for item in self.files):
                return ("", f"rmdir: '{path}': Directory not empty", 1)
            self.dirs.remove(path)
            return ("", "", 0)

        if text.startswith("mv "):
            if len(parts) == 5 and parts[0] == "mv" and parts[1] in ("-f", "--"):
                source, destination = parts[3], parts[4]
            elif len(parts) == 4 and parts[0] == "mv" and parts[1] == "--":
                source, destination = parts[2], parts[3]
            else:
                return ("", f"unsupported mv command: {text}", 2)
            if source not in self.files:
                return ("", f"mv: cannot stat '{source}'", 1)
            self.files[destination] = self.files.pop(source)
            return ("", "", 0)

        if text.startswith("cat -- "):
            path = parts[2]
            content = self.files.get(path)
            if content is None:
                return ("", f"cat: {path}: No such file or directory", 1)
            return (content.decode("utf-8", "replace"), "", 0)

        if text.startswith("find "):
            directory = posixpath.normpath(parts[1])
            prefix = directory.rstrip("/") + "/"
            if "-printf" in text and "-maxdepth 1" in text:
                names = sorted(
                    path[len(prefix) :]
                    for path in self.files
                    if path.startswith(prefix) and "/" not in path[len(prefix) :]
                )
                return ("\n".join(names) + ("\n" if names else ""), "", 0)
            names = sorted(
                path for path in self.files if path.startswith(prefix)
            )
            return ("\n".join(names) + ("\n" if names else ""), "", 0)

        if text.startswith("realpath -m -- "):
            return (self._resolve(parts[3]) + "\n", "", 0)

        if text.startswith("realpath -- "):
            return (self._resolve(parts[2]) + "\n", "", 0)

        if "| base64 -d" in text:
            encoded = parts[2]
            redirect = parts[-2]
            destination = parts[-1]
            data = base64.b64decode(encoded)
            if redirect == ">":
                self.files[destination] = data
            else:
                self.files[destination] = self.files.get(destination, b"") + data
            self.writes.append((destination, self.files[destination]))
            return ("", "", 0)

        if text.startswith("sbatch "):
            return self._next(self.sbatch_responses, command)

        if text.startswith("squeue "):
            return self._next(self.squeue_responses, command)

        if text.startswith("sacct "):
            return self._next(self.sacct_responses, command)

        return self._next(self.responses, command)

    # -- optional helpers ------------------------------------------------
    def _read_file(self, remote_path: str) -> str:
        self.reads.append(remote_path)
        content = self.files.get(remote_path)
        if content is None:
            raise FileNotFoundError(remote_path)
        return content.decode("utf-8", "replace")

    def _write_file(self, content: str, remote_path: str) -> None:
        data = content.encode("utf-8")
        self.files[remote_path] = data
        self.writes.append((remote_path, data))

    def _mkdir_p(self, remote_path: str) -> None:
        if any(needle in remote_path for needle in self.fail_mkdir_substrings):
            raise RuntimeError(f"simulated mkdir failure for {remote_path}")
        if remote_path not in self.dirs:
            self.dirs.append(remote_path)

    def _upload_file(self, local_path: str, remote_path: str) -> None:
        with open(local_path, "rb") as handle:
            data = handle.read()
        self.files[remote_path] = data
        self.uploads.append((local_path, remote_path))

    # -- assertions ------------------------------------------------------
    def calls_matching(self, needle: str) -> List[str]:
        return [command for command in self.calls if needle in command]

    def path_exists(self, path: str) -> bool:
        return self._path_exists(path)


class RecordingFakeConnection(FakeConnection):
    """A :class:`FakeConnection` that records and can fail ``mkdir -p``.

    It adds three optional, default-off hooks and changes no default behaviour
    of the shared fixture:

    * ``on_sbatch`` -- called as ``on_sbatch(connection, command)`` immediately
      before an ``sbatch`` command is answered, so a test can assert the state
      of the fake remote file system at the exact moment ``sbatch`` runs;
    * ``fail_mkdir_substrings`` -- a ``mkdir -p`` whose path contains one of
      these substrings fails (a non-zero exit on the ``execute`` path, a raised
      error on the ``mkdir_p`` path);
    * a ``mkdir_p`` helper call is appended to ``calls`` as
      ``mkdir -p -- <path>`` so its ordering against ``sbatch`` is visible.
    """

    def __init__(self, **kwargs: Any) -> None:
        self.on_sbatch: Optional[Any] = kwargs.pop("on_sbatch", None)
        self.fail_mkdir_substrings: List[str] = list(
            kwargs.pop("fail_mkdir_substrings", ()) or ()
        )
        super().__init__(**kwargs)

    def _should_fail_mkdir(self, path: str) -> bool:
        return any(needle in path for needle in self.fail_mkdir_substrings)

    def _mkdir_p(self, remote_path: str) -> None:
        self.calls.append(f"mkdir -p -- {remote_path}")
        if self._should_fail_mkdir(remote_path):
            raise RuntimeError(f"simulated mkdir failure for {remote_path}")
        super()._mkdir_p(remote_path)

    def execute(self, command: str, timeout: int = 60) -> Tuple[str, str, int]:
        text = command.strip()
        if text.startswith("sbatch ") and self.on_sbatch is not None:
            self.on_sbatch(self, command)
        if text.startswith("mkdir -p -- "):
            parts = shlex.split(text)
            if len(parts) == 4 and self._should_fail_mkdir(parts[3]):
                self.calls.append(command)
                self.timeouts.append(timeout)
                return ("", f"mkdir: cannot create directory '{parts[3]}'", 1)
        return super().execute(command, timeout=timeout)
