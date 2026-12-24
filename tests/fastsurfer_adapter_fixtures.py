"""SYNTHETIC fixtures for the FastSurfer stage-2a workflow and adapter tests.

Everything here is synthetic: no real cluster, account, partition, image,
subject or path is named, and no real transport is ever opened.  The
:class:`FakeConnection` records every call and answers from a scripted queue;
it deliberately exposes **no** ``ssh`` / ``sftp`` attribute, so any attempt to
reach a real transport fails loudly.
"""

from __future__ import annotations

import base64
import hashlib
import posixpath
import shlex
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from neuconn_app.utils.fastsurfer_scheduler import (
    LimitSnapshot,
    ObservedTask,
    SchedulerSnapshot,
    SubmissionAction,
    plan_submissions,
)
from neuconn_app.utils.fastsurfer_slurm import AttemptRecord, StageDag, build_stage_dag
from neuconn_app.utils.fastsurfer_spec import (
    INTENT_PLAN,
    FastSurferSpec,
    ImagePin,
    T1Input,
)
from neuconn_app.utils.fastsurfer_state import SchedulerState, new_state
from neuconn_app.utils.fastsurfer_t1 import prep_bids_root_for
from neuconn_app.utils.fastsurfer_workflow import (
    build_fastsurfer_spec,
    build_image_pin,
)
from tests.fastsurfer_backend_fixtures import (
    SYNTH_CPU_A,
    SYNTH_GPU_A,
    SYNTH_IMAGE_PATH,
    SYNTH_IMAGE_VERSION,
    SYNTH_SIF_SHA,
    synthetic_config,
    synthetic_evidence,
    synthetic_pool,
    synthetic_session,
)

SYNTH_WORK_ROOT = "/srv/synthetic/work"
SYNTH_REMOTE_BIDS = "/srv/synthetic/project/bids"
SYNTH_INDEX_DIGEST = "sha256:" + "9" * 64
SYNTH_MANIFEST_DIGEST = "sha256:" + "a" * 64
SYNTH_ATTEMPT_ID = "attempt-01"
SYNTH_HOSTNAME = "synth-controller"
SYNTH_INVENTORY_HASH = "c" * 64
SYNTH_PREP_BIDS_ROOT = prep_bids_root_for(
    work_root=SYNTH_WORK_ROOT, inventory_hash=SYNTH_INVENTORY_HASH
)

SINFO_ROWS = (
    "synth_pool_gpu_a|up|idle|2|0/16/0/16|gpu:SynthGPU-A:4|1-00:00:00\n"
    "synth_pool_cpu_a|up|idle|3|0/48/0/48|(null)|2-00:00:00\n"
)


def adaptive_config(**overrides: Any) -> Dict[str, Any]:
    """A synthetic configuration carrying the non-duplicate ``hpc.fastsurfer``."""

    config = synthetic_config()
    config["hpc"]["remote_paths"]["work"] = SYNTH_WORK_ROOT
    config["hpc"]["fastsurfer"] = {
        "entrypoint": "run_fastsurfer.sh",
        "seg_extra_args": [],
        "surf_extra_args": [],
        "image": {
            "reference": "docker://deepmi/fastsurfer:cu126-v2.6.1",
            "image_version": SYNTH_IMAGE_VERSION,
            "registry_index_digest": SYNTH_INDEX_DIGEST,
            "manifest_digest": SYNTH_MANIFEST_DIGEST,
            "manifest_platform": "linux/amd64",
        },
        "t1_tool": {
            "method": "fsl_flirt_fslmerge_mean",
            "module": "fsl/6.0.7",
            "fsm_version_note": "verified module name from HPC skill",
        },
    }
    for key, value in overrides.items():
        config[key] = value
    return config


def adaptive_pin(
    *, intent: str = INTENT_PLAN, sif_sha256: str = SYNTH_SIF_SHA
) -> ImagePin:
    return build_image_pin(
        config=adaptive_config(),
        sif_path=SYNTH_IMAGE_PATH,
        sif_sha256=sif_sha256,
        intent=intent,
    )


def adaptive_sessions(
    subjects: Sequence[str] = ("sub-001", "sub-002"),
) -> Tuple[T1Input, ...]:
    return tuple(synthetic_session(subject=subject) for subject in subjects)


def adaptive_spec(
    *,
    config: Optional[Mapping[str, Any]] = None,
    sessions: Optional[Sequence[T1Input]] = None,
    pin: Optional[ImagePin] = None,
    prep_bids_root: str = SYNTH_PREP_BIDS_ROOT,
) -> FastSurferSpec:
    return build_fastsurfer_spec(
        config=config if config is not None else adaptive_config(),
        image_pin=pin if pin is not None else adaptive_pin(),
        sessions=sessions if sessions is not None else adaptive_sessions(),
        geometry_ledger_id="synthetic-geometry-ledger",
        identity_ledger_id="synthetic-identity-ledger",
        prep_bids_root=prep_bids_root,
    )


def adaptive_pools() -> Tuple[Any, ...]:
    from tests.fastsurfer_backend_fixtures import synthetic_pools

    return synthetic_pools()


def adaptive_dag(
    spec: FastSurferSpec,
    *,
    pools: Optional[Sequence[Any]] = None,
    attempt_id: str = SYNTH_ATTEMPT_ID,
    attempts: Optional[Mapping[str, AttemptRecord]] = None,
) -> StageDag:
    return build_stage_dag(
        spec=spec,
        pools=tuple(pools) if pools is not None else adaptive_pools(),
        evidence=synthetic_evidence(),
        attempts=dict(attempts) if attempts is not None else {},
        default_attempt=AttemptRecord(attempt_id=attempt_id),
        intent=INTENT_PLAN,
        existing_roots=(),
        protected_submission_keys=(),
    )


def adaptive_snapshot(
    spec: FastSurferSpec,
    *,
    pools: Optional[Sequence[Any]] = None,
    sequence: int = 1,
    tasks: Sequence[ObservedTask] = (),
    global_cap: int = 8,
) -> SchedulerSnapshot:
    return SchedulerSnapshot(
        sequence=sequence,
        spec_hash=spec.spec_hash,
        config_hash=spec.config_hash,
        pools=tuple(pools) if pools is not None else adaptive_pools(),
        limits=LimitSnapshot(configured_global_cap=global_cap),
        tasks=tuple(tasks),
    )


def first_action(
    spec: FastSurferSpec,
    dag: StageDag,
    *,
    state: Optional[SchedulerState] = None,
    sequence: int = 1,
) -> SubmissionAction:
    decision = plan_submissions(
        snapshot=adaptive_snapshot(spec, sequence=sequence),
        dag=dag,
        state=state,
    )
    if not decision.actions:
        raise AssertionError(f"no action was planned: {decision.blocked}")
    return decision.actions[0]


def fresh_state(spec: FastSurferSpec) -> SchedulerState:
    return new_state(spec_hash=spec.spec_hash, config_hash=spec.config_hash)


# ---------------------------------------------------------------------------
# Fake connection
# ---------------------------------------------------------------------------


class FakeConnection:
    """A scripted stand-in for ``HPCConnection``.

    It implements the real ``execute(command, timeout=...) -> (stdout, stderr,
    exit_code)`` surface plus the optional ``write_file`` / ``read_file`` /
    ``mkdir_p`` helpers.  It has **no** ``ssh`` or ``sftp`` attribute and never
    opens anything.
    """

    def __init__(
        self,
        *,
        responses: Optional[Sequence[Any]] = None,
        default: Optional[Tuple[str, str, int]] = None,
        with_write_api: bool = True,
    ) -> None:
        self.calls: List[str] = []
        self.timeouts: List[int] = []
        self.responses: List[Any] = list(responses or [])
        self.default = default
        self.files: Dict[str, str] = {}
        self.remote_files: Dict[str, str] = {}
        self.dirs: List[str] = []
        self.writes: List[Tuple[str, str]] = []
        self.reads: List[str] = []
        self.removed: List[str] = []
        self.symlinks: Dict[str, str] = {}
        self.symlink_prefixes: Dict[str, str] = {}
        self.corrupt_remote_sha = False
        self.corrupt_sha_substrings: List[str] = []
        self.sha256_omit_paths: List[str] = []
        self.rm_failure = False
        self.rmdir_failure = False
        self.find_failure = False
        self.test_probe_failure = False
        self.find_output_override: Optional[str] = None
        #: Path of a sentinel the fake creates inside its own remote file system
        #: right before it evaluates the ``test`` half of a **compound**
        #: ``test ! -e <sentinel> && rm -rf -- <target>`` command, so a test can
        #: simulate a lock acquired between the separate diagnostic probe and the
        #: atomic removal.
        self.compound_lock_race_target: Optional[str] = None
        #: Optional hook invoked with ``(sentinel, target)`` right before the
        #: ``test`` half of a compound command is evaluated.
        self.on_before_compound_remove: Optional[Any] = None
        if with_write_api:
            self.write_file = self._write_file  # type: ignore[assignment]
            self.read_file = self._read_file  # type: ignore[assignment]
            self.mkdir_p = self._mkdir_p  # type: ignore[assignment]

    # -- real HPCConnection surface -------------------------------------
    def execute(self, command: str, timeout: int = 60) -> Tuple[str, str, int]:
        self.calls.append(command)
        self.timeouts.append(timeout)
        text = command.strip()
        parts = shlex.split(text)

        # The atomic cleanup form ``test ! -e <sentinel> && rm -rf -- <target>``
        # is recognised **without a shell**: it is tokenised and each half is
        # evaluated against the fake remote file system.  This branch must run
        # before the plain ``test ! -e `` handler, which would otherwise match
        # the prefix of the compound command.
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
            return self._execute_compound_remove(sentinel=parts[3], target=parts[8])

        # Fail closed on any other ``test`` or ``rm`` shape (extra tokens,
        # ``;`` / ``&&`` tails, missing ``--`` or repeated ``&&``): never let a
        # malformed destructive string fall through to a prefix handler.
        if text.startswith("test "):
            if len(parts) == 4 and parts[0] == "test" and parts[1] == "!" and parts[2] == "-e":
                path = parts[3]
                if self.test_probe_failure:
                    return ("", f"test: {path}: simulated probe failure", 1)
                return ("", "", 1 if self._path_exists(path) else 0)
            # The read-only regular-file probe of the download path.  It follows
            # symlinks exactly like POSIX ``test -f``: a declared file is a
            # regular file when its canonical target is a regular file.
            if len(parts) == 3 and parts[0] == "test" and parts[1] == "-f":
                path = parts[2]
                regular = self.files.get(path, self.remote_files.get(path))
                return ("", "", 0 if regular is not None else 1)
            return ("", f"unsupported or malformed test command in fixture: {text}", 1)

        if text.startswith("rm "):
            if len(parts) == 3 and parts[0] == "rm" and parts[1] == "--":
                path = parts[2]
                if path in self.files:
                    del self.files[path]
                    return ("", "", 0)
                return ("", f"rm: cannot remove '{path}': No such file", 1)
            if (
                len(parts) == 4
                and parts[0] == "rm"
                and parts[1] == "-rf"
                and parts[2] == "--"
            ):
                return self._simulate_remove(parts[3])
            return ("", f"unsupported or malformed rm command in fixture: {text}", 1)

        if text.startswith("sha256sum -- "):
            paths = parts[2:]
            lines: List[str] = []
            for path in paths:
                content = self.files.get(path, self.remote_files.get(path))
                if content is None:
                    return ("", f"sha256sum: {path}: No such file or directory", 1)
                digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
                if self.corrupt_remote_sha or any(
                    needle in path for needle in self.corrupt_sha_substrings
                ):
                    digest = "0" * 64
                if any(needle in path for needle in self.sha256_omit_paths):
                    continue
                lines.append(f"{digest}  {path}")
            return ("\n".join(lines) + "\n", "", 0)

        if text.startswith("mkdir -p -- "):
            self.dirs.append(parts[3])
            return ("", "", 0)

        if text.startswith("mkdir -- "):
            path = parts[2]
            if path in self.dirs:
                return ("", f"mkdir: cannot create directory '{path}': File exists", 1)
            self.dirs.append(path)
            return ("", "", 0)

        if text.startswith("rmdir -- "):
            path = parts[2]
            if self.rmdir_failure:
                return ("", f"rmdir: failed to remove '{path}'", 1)
            if path in self.dirs:
                self.dirs.remove(path)
                return ("", "", 0)
            return ("", f"rmdir: failed to remove '{path}'", 1)

        if text.startswith("mv -f -- "):
            source, destination = parts[3], parts[4]
            if source not in self.files:
                return ("", f"mv: cannot stat '{source}'", 1)
            self.files[destination] = self.files.pop(source)
            return ("", "", 0)

        if text.startswith("cat -- "):
            path = parts[2]
            content = self.files.get(path, self.remote_files.get(path))
            if content is not None:
                return (content, "", 0)
            return ("", f"cat: {path}: No such file or directory", 1)

        if text.startswith("find ") and "-printf" in text:
            directory = posixpath.normpath(parts[1])
            prefix = directory.rstrip("/") + "/"
            if self.find_failure:
                return ("", f"find: {directory}: simulated failure", 1)
            if self.find_output_override is not None:
                return (self.find_output_override, "", 0)
            known = set(self.files) | set(self.remote_files)
            names = sorted(
                path[len(prefix) :]
                for path in known
                if path.startswith(prefix) and "/" not in path[len(prefix) :]
            )
            return ("\n".join(names) + ("\n" if names else ""), "", 0)

        if text.startswith("realpath -m -- "):
            return (self._resolve(parts[3]) + "\n", "", 0)

        if text.startswith("realpath -- "):
            return (self._resolve(parts[2]) + "\n", "", 0)

        if text.startswith("printf %s ") and "| base64 -d >" in text:
            payload = parts[2]
            destination = parts[-1]
            self.files[destination] = base64.b64decode(payload).decode("utf-8")
            self.writes.append((destination, self.files[destination]))
            return ("", "", 0)

        if self.responses:
            item = self.responses.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        if self.default is not None:
            return self.default
        raise AssertionError(f"unexpected command: {command}")

    def _resolve(self, path: str) -> str:
        for lexical, canonical in self.symlink_prefixes.items():
            if path == lexical or path.startswith(lexical + "/"):
                return canonical + path[len(lexical) :]
        return self.symlinks.get(path, path)

    # -- fake remote file system ----------------------------------------
    def _path_exists(self, path: str) -> bool:
        """True when *path* exists in the fake remote file system."""

        known = set(self.files) | set(self.remote_files) | set(self.dirs)
        return path in known or any(item.startswith(path + "/") for item in known)

    def _remove_tree(self, path: str) -> None:
        """Remove *path* and everything below it from the fake remote FS."""

        prefix = path.rstrip("/") + "/"
        for store in (self.files, self.remote_files):
            for key in [item for item in store if item == path or item.startswith(prefix)]:
                del store[key]
        self.dirs[:] = [
            item for item in self.dirs if item != path and not item.startswith(prefix)
        ]

    def _simulate_remove(self, path: str) -> Tuple[str, str, int]:
        if self.rm_failure:
            return ("", "rm: simulated failure", 1)
        self.removed.append(path)
        self._remove_tree(path)
        return ("", "", 0)

    def _execute_compound_remove(
        self, *, sentinel: str, target: str
    ) -> Tuple[str, str, int]:
        """Evaluate ``test ! -e <sentinel> && rm -rf -- <target>`` without a shell.

        The optional ``on_before_compound_remove`` hook and the
        ``compound_lock_race_target`` attribute let a test create the sentinel
        **after** a separate diagnostic probe has already reported it absent, so
        the race between the probe and the atomic removal is really exercised.
        When the sentinel exists the whole command fails and **nothing** is
        removed.
        """

        if self.on_before_compound_remove is not None:
            self.on_before_compound_remove(sentinel, target)
        if self.compound_lock_race_target:
            race_path = str(self.compound_lock_race_target)
            if race_path not in self.dirs:
                self.dirs.append(race_path)
        if self.test_probe_failure:
            return ("", f"test: {sentinel}: simulated probe failure", 1)
        if self._path_exists(sentinel):
            return ("", "", 1)
        return self._simulate_remove(target)

    # -- public probes ----------------------------------------------------
    def path_exists(self, path: str) -> bool:
        """Public probe of the fake remote file system, for assertions."""

        return self._path_exists(path)

    # -- optional helpers ------------------------------------------------
    def _write_file(self, content: str, remote_path: str) -> None:
        self.files[remote_path] = content
        self.writes.append((remote_path, content))

    def _read_file(self, remote_path: str) -> str:
        self.reads.append(remote_path)
        content = self.files.get(remote_path, self.remote_files.get(remote_path))
        if content is None:
            raise FileNotFoundError(remote_path)
        return content

    def _mkdir_p(self, remote_path: str) -> None:
        if remote_path not in self.dirs:
            self.dirs.append(remote_path)

    # -- helpers ---------------------------------------------------------
    def calls_matching(self, needle: str) -> List[str]:
        return [command for command in self.calls if needle in command]

    def script(self, *responses: Any) -> "FakeConnection":
        self.responses.extend(responses)
        return self


def make_bids_tree(
    root: Path,
    subjects: Mapping[str, Sequence[str]],
    *,
    runs: int = 2,
) -> Path:
    """Create a synthetic BIDS tree with ``runs`` T1w runs per session."""

    for subject, sessions in subjects.items():
        for session in sessions:
            anat = root / subject / session / "anat"
            anat.mkdir(parents=True, exist_ok=True)
            for index in range(1, runs + 1):
                name = f"{subject}_{session}_run-{index:02d}_T1w.nii.gz"
                (anat / name).write_bytes(f"{subject}-{session}-{index}".encode("utf-8"))
    return root


__all__ = [
    "FakeConnection",
    "SINFO_ROWS",
    "SYNTH_ATTEMPT_ID",
    "SYNTH_CPU_A",
    "SYNTH_GPU_A",
    "SYNTH_HOSTNAME",
    "SYNTH_INDEX_DIGEST",
    "SYNTH_INVENTORY_HASH",
    "SYNTH_MANIFEST_DIGEST",
    "SYNTH_PREP_BIDS_ROOT",
    "SYNTH_REMOTE_BIDS",
    "SYNTH_WORK_ROOT",
    "adaptive_config",
    "adaptive_dag",
    "adaptive_pin",
    "adaptive_pools",
    "adaptive_sessions",
    "adaptive_snapshot",
    "adaptive_spec",
    "first_action",
    "fresh_state",
    "make_bids_tree",
    "synthetic_pool",
]
