"""Connectivity-analysis HPC workflow state and submission orchestration."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
import json
from pathlib import Path
import re
import shlex
from typing import Dict, List, Optional, Literal, Any, Tuple
from uuid import uuid4

try:  # Support both package and Streamlit page-style imports.
    from .hpc import HPCConfig, HPCConnection
except ImportError:  # pragma: no cover - exercised by Streamlit path manipulation
    from hpc import HPCConfig, HPCConnection


def _load_path_component_validator():
    """Return ``group_matrix_results.validate_path_component``.

    Imported lazily so the (numpy/pandas-backed) results helper is only pulled
    in for network-matrix group commands.  There is no circular import:
    ``group_matrix_results`` imports neither this module nor ``hpc``.
    """
    try:
        from .group_matrix_results import validate_path_component
    except ImportError:  # pragma: no cover - Streamlit page-style import
        try:
            from utils.group_matrix_results import validate_path_component
        except ImportError:  # pragma: no cover - utils dir on sys.path
            from group_matrix_results import validate_path_component
    return validate_path_component

AnalysisType = Literal[
    "local_measures",
    "seed_connectivity",
    "network_connectivity",
    "group_stats",
]

VALID_ANALYSIS_TYPES = {
    "local_measures",
    "seed_connectivity",
    "network_connectivity",
    "group_stats",
}

# Mapping from workflow analysis type to --analysis flag value in the
# XCP-D-driven hpc_submit_subject_level.py
_ANALYSIS_FLAG_MAP = {
    "seed_connectivity": "seed",
    "network_connectivity": "network",
}

VALID_STATUSES = {"submitted", "running", "completed", "failed", "cancelled"}


# ---------------------------------------------------------------------------
# Legacy project-root guard
# ---------------------------------------------------------------------------
#
# ``script/hpc_submit_group_level.py`` has no default local or remote project
# root and refuses an unusable one before anything is logged, written,
# connected or submitted.  The rules below mirror its
# ``PLACEHOLDER_ROOT_TOKENS`` / ``PLACEHOLDER_ROOT_SEGMENTS`` /
# ``PLACEHOLDER_HOME_USERS`` and its ``..`` refusal so an invalid *active
# configuration* fails while the command is still being built -- before
# :meth:`ConnectivityWorkflowManager.submit` can open an ``HPCConnection``.
#
# They are duplicated rather than imported on purpose: the wrapper must stay
# usable standalone on the cluster, so the application must not depend on
# ``script/``.  ``tests/test_connectivity_workflow.py`` asserts that the two
# implementations agree on a shared corpus, so the copies cannot drift.

_PLACEHOLDER_ROOT_TOKENS = (
    "<",
    ">",
    "CHANGE_ME",
    "CHANGEME",
    "REPLACE_ME",
    "REPLACEME",
    "YOUR_",
    "YOURPROJECT",
    "/PATH/TO",
    "TODO",
)

#: Unambiguous placeholder path segments, compared case-insensitively against
#: the normalized segments.  A bare ``user`` or ``project`` segment is
#: deliberately *not* refused here, because real project roots use them.
_PLACEHOLDER_ROOT_SEGMENTS = frozenset(
    {
        "username",
        "user-name",
        "user_name",
        "your-username",
        "your_username",
        "yourusername",
        "your-user",
        "your_user",
        "youruser",
        "your-name",
        "your_name",
        "yourname",
        "your-project",
        "your_project",
        "change-me",
        "change_me",
        "replace-me",
        "replace_me",
        "placeholder",
    }
)

#: Placeholder *home-directory* account names.  A root sitting directly under
#: the home directory whose account segment is one of these is this project's
#: own documented example root (``AGENTS.md`` section 3 and
#: ``neuconn_app/config/default_config.yaml``), not a real location.  The bare
#: name ``user`` is refused only under the home directory, so a legitimate
#: ``/srv/user/project`` is still accepted.  Stored as plain words, never as a
#: full absolute path, so this module stays free of absolute user paths.
_PLACEHOLDER_HOME_USERS = frozenset(
    {
        "user",
        "username",
        "user-name",
        "user_name",
        "your-username",
        "your_username",
        "yourusername",
        "your-user",
        "your_user",
        "youruser",
        "your-name",
        "your_name",
        "yourname",
        "change-me",
        "change_me",
        "changeme",
        "replace-me",
        "replace_me",
        "replaceme",
        "placeholder",
        "example",
        "todo",
    }
)


def _normalize_project_root(value: str) -> str:
    """Collapse duplicate separators and drop ``.`` segments and a trailing ``/``.

    Case is preserved; callers compare case-insensitively.  ``..`` segments are
    **not** resolved -- a traversing root is refused, never silently rewritten.
    """
    collapsed = re.sub(r"/{2,}", "/", value.strip())
    parts = [part for part in collapsed.split("/") if part not in ("", ".")]
    prefix = "/" if collapsed.startswith("/") else ""
    return prefix + "/".join(parts)


def _legacy_root_problem(text: str, *, flag: str, remote: bool) -> Optional[str]:
    """Return why ``text`` is unusable as a legacy project root, else ``None``.

    The wrapper additionally requires the *local* root to already exist on the
    host that runs it; that check is deliberately not repeated here, because
    this command is executed on the cluster and the path is validated there.
    """
    if "${" in text:
        return (
            f"legacy group submissions require a resolved {flag}: the active "
            "configuration still contains an unexpanded variable"
        )

    upper = text.upper()
    for token in _PLACEHOLDER_ROOT_TOKENS:
        if token in upper:
            return (
                f"legacy group submissions refuse {flag}: it looks like a "
                f"placeholder rather than a real project root (matched {token!r})"
            )

    normalized = _normalize_project_root(text)
    segments = normalized.split("/")

    if (
        len(segments) >= 3
        and segments[0] == ""
        and segments[1].lower() == "home"
        and segments[2].lower() in _PLACEHOLDER_HOME_USERS
    ):
        return (
            f"legacy group submissions refuse {flag}: it is this project's own "
            "documented example root under the home directory (account segment "
            f"{segments[2]!r}), not a real location"
        )

    lowered = {segment.lower() for segment in segments if segment}
    matched = sorted(lowered & _PLACEHOLDER_ROOT_SEGMENTS)
    if matched:
        return (
            f"legacy group submissions refuse {flag}: it contains the "
            f"placeholder path segment {matched[0]!r}"
        )

    if not text.startswith("/"):
        return f"legacy group submissions require an absolute {flag}"

    if remote and ".." in segments:
        return (
            f"legacy group submissions refuse {flag}: it must not contain a "
            "'..' segment because the remote root is interpolated into the "
            "generated SLURM script"
        )

    return None


@dataclass
class ConnectivitySubmission:
    submission_id: str
    analysis_type: AnalysisType
    job_id: Optional[str]
    submitted_at: str
    options: Dict
    subjects: List[str]
    status: str
    output_dir: Optional[str]
    notes: Optional[str] = None
    execution_mode: str = "hpc"  # "hpc" or "local"


@dataclass
class ConnectivityWorkflowState:
    submissions: Dict[str, ConnectivitySubmission] = field(default_factory=dict)

    def to_dict(self) -> Dict:
        """Serialize state to a JSON-compatible dictionary."""
        return {
            "submissions": {
                submission_id: asdict(submission)
                for submission_id, submission in self.submissions.items()
            }
        }

    @classmethod
    def from_dict(cls, d: Dict) -> "ConnectivityWorkflowState":
        """Load state from a dict, skipping malformed submission entries."""
        state = cls()
        if not isinstance(d, dict):
            return state

        raw_submissions = d.get("submissions", {})
        if isinstance(raw_submissions, list):
            iterable = ((item.get("submission_id"), item) for item in raw_submissions if isinstance(item, dict))
        elif isinstance(raw_submissions, dict):
            iterable = raw_submissions.items()
        else:
            return state

        for key, raw in iterable:
            if not isinstance(raw, dict):
                continue
            try:
                submission_id = str(raw.get("submission_id") or key or "").strip()
                analysis_type = raw.get("analysis_type")
                if not submission_id or analysis_type not in VALID_ANALYSIS_TYPES:
                    continue
                status = raw.get("status") if raw.get("status") in VALID_STATUSES else "submitted"
                subjects = raw.get("subjects", [])
                if not isinstance(subjects, list):
                    subjects = []
                options = raw.get("options", {})
                if not isinstance(options, dict):
                    options = {}
                state.submissions[submission_id] = ConnectivitySubmission(
                    submission_id=submission_id,
                    analysis_type=analysis_type,
                    job_id=raw.get("job_id"),
                    submitted_at=str(raw.get("submitted_at") or ""),
                    options=options,
                    subjects=[str(subject) for subject in subjects],
                    status=status,
                    output_dir=raw.get("output_dir"),
                    notes=raw.get("notes"),
                    execution_mode=raw.get("execution_mode", "hpc"),
                )
            except Exception:
                continue
        return state

    def add(self, sub: ConnectivitySubmission) -> None:
        self.submissions[sub.submission_id] = sub

    def update_status(
        self,
        submission_id: str,
        status: str,
        job_id: Optional[str] = None,
    ) -> None:
        if submission_id not in self.submissions:
            raise KeyError(f"Unknown connectivity submission: {submission_id}")
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid submission status: {status}")

        submission = self.submissions[submission_id]
        submission.status = status
        if job_id is not None:
            submission.job_id = job_id

    def list_by_type(self, analysis_type: AnalysisType) -> List[ConnectivitySubmission]:
        return [
            submission
            for submission in self.submissions.values()
            if submission.analysis_type == analysis_type
        ]


class ConnectivityWorkflowManager:
    """High-level connectivity-analysis HPC orchestrator using HPCConnection."""

    def __init__(self, config: Dict, connection=None):
        self.config = config or {}
        self.connection = connection
        self.hpc_config = HPCConfig.from_config(self.config)

    @property
    def state_file(self) -> Path:
        bids_raw = self.config.get("paths", {}).get("bids_dir") or ""
        if bids_raw and "${" not in str(bids_raw):
            bids_dir = self._expand_path(bids_raw)
        else:
            bids_dir = self._project_root() / "bids"
        state_dir = bids_dir.parent / ".neuconn"
        state_dir.mkdir(parents=True, exist_ok=True)
        return state_dir / "connectivity_workflow_state.json"

    def load_state(self) -> ConnectivityWorkflowState:
        try:
            if not self.state_file.exists():
                return ConnectivityWorkflowState()
            with open(self.state_file, "r", encoding="utf-8") as f:
                return ConnectivityWorkflowState.from_dict(json.load(f))
        except Exception:
            return ConnectivityWorkflowState()

    def save_state(self, state: ConnectivityWorkflowState) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(state.to_dict(), f, indent=2)

    def build_subject_level_command(
        self,
        analysis_type: AnalysisType,
        options: Dict,
        subjects: List[str],
    ) -> str:
        """Build the CLI command for script/hpc_submit_subject_level.py.

        ``local_measures`` is no longer submitted as a separate job (XCP-D
        produces those outputs natively).  Passing ``local_measures`` raises
        :class:`ValueError`.

        The command uses the XCP-D-driven ``--analysis {seed|network}`` flag
        together with ``--pipeline``, ``--measures``, repeated ``--seed`` /
        ``--atlas`` flags, ``--bids-root``, and ``--out-root``.
        """
        if analysis_type == "group_stats":
            raise ValueError("Use build_group_level_command for group_stats submissions")
        if analysis_type not in VALID_ANALYSIS_TYPES:
            raise ValueError(f"Unsupported analysis type: {analysis_type}")
        if analysis_type == "local_measures":
            raise ValueError(
                "local_measures is now produced by XCP-D; no subject-level "
                "submission is needed.  Use seed_connectivity or network_connectivity."
            )

        options = options or {}
        script_path = self._script_path("hpc_submit_subject_level.py", options)
        analysis_flag = _ANALYSIS_FLAG_MAP[analysis_type]
        # Use python3 explicitly (HPC environments may not have 'python' in PATH)
        parts = ["python3", shlex.quote(str(script_path)), "--analysis", shlex.quote(analysis_flag)]

        # Core XCP-D flags
        scalar_options = [
            ("pipeline", "--pipeline"),
            ("measures", "--measures"),
            ("bids_root", "--bids-root"),
            ("out_root", "--out-root"),
            ("tr", "--tr"),
            ("max_parallel", "--max-parallel"),
            ("time", "--time"),
            ("memory", "--memory"),
            ("partition", "--partition"),
            ("account", "--account"),
            ("cpus", "--cpus"),
            ("log_dir", "--log-dir"),
            ("output_dir", "--output-dir"),
            ("conda_env", "--conda-env"),
            ("bold_variant", "--bold"),
        ]
        for key, flag in scalar_options:
            self._append_option(parts, flag, options.get(key))

        # Subjects filter
        self._append_option(parts, "--subjects", subjects)

        # Repeatable --seed flags (seed analysis)
        seeds = options.get("seeds") or options.get("seed") or []
        if isinstance(seeds, str):
            seeds = [s.strip() for s in seeds.split(",") if s.strip()]
        for seed in seeds:
            if seed:
                parts.extend(["--seed", shlex.quote(str(seed))])

        # Repeatable --atlas flags (network analysis)
        atlases = options.get("atlases") or options.get("atlas")
        if atlases is not None:
            if isinstance(atlases, str):
                atlases = [a.strip() for a in atlases.split(",") if a.strip()]
            for atlas in atlases:
                if atlas:
                    parts.extend(["--atlas", shlex.quote(str(atlas))])

        # Boolean flags
        for key, flag in (
            ("test_mode", "--test-mode"),
            ("dry_run", "--dry-run"),
            ("force", "--force"),
            ("validate", "--validate"),
            ("summary", "--summary"),
        ):
            if options.get(key) is True:
                parts.append(flag)

        return " ".join(parts)

    @staticmethod
    def _require_explicit_matrix_kind(options: Dict) -> None:
        """Refuse a ``kind == "matrix"`` group command that declares no matrix kind.

        ``matrix_kind`` selects which backend input a matrix run reads and which
        canonical output directory it writes:

        * ``network`` is addressed by atlas, so it must pass the atlas guard in
          :meth:`_require_network_matrix_atlas`;
        * ``seed`` is addressed by seed and keeps its existing behaviour.

        Without an explicit ``matrix_kind`` the network guard cannot fire at all
        (it has nothing to key on), so a direct ``build_group_level_command``
        call could emit a matrix command with a generic ``--out`` and no usable
        ``--atlas``.  This builder therefore fails closed: the kind is never
        inferred, never defaulted and never normalized.  ``script/
        hpc_submit_group_level.py`` forwards ``--matrix-kind`` verbatim and
        ``script/group_matrix_stats.py`` requires ``--kind``, so a guess here
        would only move the failure onto the cluster.

        Voxel and legacy (no ``kind``) commands are untouched.
        """
        kind = options.get("kind")
        if not isinstance(kind, str) or kind.strip().lower() != "matrix":
            return

        matrix_kind = options.get("matrix_kind")
        if not isinstance(matrix_kind, str) or not matrix_kind:
            raise ValueError(
                "matrix group runs require an explicit matrix_kind: pass "
                "options['matrix_kind'] as 'network' (atlas-addressed, and the "
                "atlas is validated) or 'seed' (seed-addressed). The matrix kind "
                "is never inferred or defaulted, because a network run without a "
                "validated atlas would otherwise bypass the network atlas guard "
                f"entirely (got {matrix_kind!r})"
            )
        if matrix_kind not in ("network", "seed"):
            raise ValueError(
                "matrix group runs require options['matrix_kind'] to be exactly "
                f"'network' or 'seed' (got {matrix_kind!r}); the value is forwarded "
                "verbatim as --matrix-kind, so it is never normalized and an "
                "unrecognised kind is refused here rather than on the cluster"
            )

    @staticmethod
    def _require_network_matrix_atlas(options: Dict) -> None:
        """Reject a network-matrix group command whose atlas is unusable.

        The atlas selection is discovered from XCP-D outputs and is allowed to
        be empty (nothing is pre-selected when no outputs exist), so this is the
        single choke point that keeps an unusable atlas from producing a command
        with a generic ``--out`` and no usable ``--atlas``.

        Two classes of value are refused, and nothing is ever normalized
        silently:

        * blank — missing, ``None``, ``""`` or whitespace-only;
        * invalid — anything that is not a single safe path component
          (leading/trailing whitespace, ``/`` or ``\\`` separators, NUL bytes,
          ``.`` / ``..`` traversal).  This is the same contract the canonical
          run path uses, enforced through
          ``group_matrix_results.validate_path_component`` so the guard and the
          canonical output path can never disagree.

        A network run is addressed by exactly one atlas, so a collection is
        accepted only when it holds exactly one usable entry; multi-valued
        atlases are refused rather than joined.

        Seed-matrix, voxel and legacy options are untouched.
        """
        matrix_kind = options.get("matrix_kind")
        if not isinstance(matrix_kind, str) or matrix_kind.strip().lower() != "network":
            return

        atlas = options.get("atlas")
        if isinstance(atlas, (list, tuple, set)):
            entries = [
                item for item in atlas if item is not None and str(item).strip()
            ]
            if len(entries) != 1:
                raise ValueError(
                    "network matrix group runs require exactly one atlas; got "
                    f"{len(entries)} usable entries"
                )
            atlas = entries[0]

        if atlas is None or not str(atlas).strip():
            raise ValueError(
                "network matrix group runs require a non-empty atlas: select one "
                "from the discovered XCP-D atlases or enter the atlas ID manually"
            )

        try:
            validate_path_component = _load_path_component_validator()
        except ImportError as exc:  # pragma: no cover - defensive, fail closed
            raise ValueError(
                "cannot validate the network matrix atlas: "
                f"{exc}"
            ) from exc

        try:
            validate_path_component(atlas, "atlas")
        except ValueError as exc:
            raise ValueError(
                "network matrix group runs require a single safe atlas path "
                f"component (no surrounding whitespace, path separators, NUL "
                f"bytes or traversal): {exc}"
            ) from exc

    def _resolve_legacy_project_roots(self, options: Dict) -> None:
        """Fill ``project_dir`` / ``remote_project_dir`` for the legacy route.

        ``script/hpc_submit_group_level.py`` carries no default local or remote
        project root: both are mandatory, explicit and validated by the wrapper
        before anything is logged, written, connected or submitted.  Rather than
        emit a legacy command the wrapper would refuse, both roots are resolved
        here from the active configuration and the build fails closed when no
        usable root exists.

        The legacy command is executed on the cluster over SSH, so the wrapper's
        "local" root is also a cluster path: both roots resolve against the
        configured ``hpc.remote_paths.base`` unless the caller passed an
        explicit value.

        The same refusals the wrapper applies are applied here, so an invalid
        active configuration fails while the command is still being *built* —
        before :meth:`submit` can open an :class:`HPCConnection`: a blank root,
        an unexpanded ``${...}`` variable, a relative root, a documentation
        placeholder (including this project's own documented example root under
        the home directory) and a ``..`` segment in the remote root.  Nothing is
        invented and no host, user or home path is assumed.
        """
        remote_root = options.get("remote_project_dir") or self.hpc_config.remote_base
        for flag, value, is_remote in (
            ("--remote-project-dir", remote_root, True),
            ("--project-dir", options.get("project_dir") or remote_root, False),
        ):
            if value is None or not str(value).strip():
                raise ValueError(
                    f"legacy group submissions require an explicit {flag}: the "
                    "wrapper has no default project root and the active "
                    "configuration does not provide hpc.remote_paths.base"
                )
            text = str(value).strip()
            problem = _legacy_root_problem(text, flag=flag, remote=is_remote)
            if problem is not None:
                raise ValueError(problem)
        options["remote_project_dir"] = str(remote_root).strip()
        options["project_dir"] = str(
            options.get("project_dir") or remote_root
        ).strip()

    def build_group_level_command(self, options: Dict) -> str:
        """Build the CLI command for script/hpc_submit_group_level.py.

        Supports both the new XCP-D-driven ``--kind {voxel,matrix}`` path and
        the legacy path (no ``--kind``).

        Network-matrix runs are addressed by atlas (both the inputs they read
        and the canonical output directory they must write), so a missing, blank
        or invalid atlas can never yield a usable command.  This builder
        therefore fails closed for ``matrix_kind == "network"``: every caller —
        command preview, dry-run and real submit — is protected, and no atlas is
        ever invented, defaulted or silently normalized.  Voxel, seed-matrix and
        legacy commands are unaffected.

        A ``kind == "matrix"`` command must also declare an explicit
        ``matrix_kind`` (``network`` or ``seed``) — see
        :meth:`_require_explicit_matrix_kind`.  Without it the network atlas
        guard above has nothing to key on, so the build refuses instead of
        emitting a matrix command whose branch was never validated.

        The legacy template route (no ``--kind``) is addressed by two project
        roots, and the wrapper has **no** default for either.  They are
        resolved here from the active configuration and the build fails closed
        when no usable root exists — see :meth:`_resolve_legacy_project_roots`.
        """
        options = options or {}
        self._require_explicit_matrix_kind(options)
        self._require_network_matrix_atlas(options)
        if not options.get("kind"):
            options = dict(options)
            self._resolve_legacy_project_roots(options)
        script_path = self._script_path("hpc_submit_group_level.py", options)
        # Use python3 explicitly (HPC environments may not have 'python' in PATH)
        parts = ["python3", shlex.quote(str(script_path))]

        # New XCP-D routing flag
        if options.get("kind"):
            self._append_option(parts, "--kind", options.get("kind"))

        # Shared XCP-D arguments
        xcpd_option_map = [
            ("bids_root", "--bids-root"),
            ("pipeline", "--pipeline"),
            ("measure", "--measure"),
            ("contrast", "--contrast"),
            ("method", "--method"),
            ("group_csv", "--group-csv"),
            ("out", "--out"),
            # voxel-specific
            ("mask", "--mask"),
            # matrix-specific
            ("matrix_kind", "--matrix-kind"),
            ("atlas", "--atlas"),
            ("seed_id", "--seed-id"),
            ("threshold", "--threshold"),
            ("alpha", "--alpha"),
            ("n_permutations", "--n-permutations"),
            # SLURM resources
            ("time", "--time"),
            ("memory", "--memory"),
            ("partition", "--partition"),
            ("account", "--account"),
            ("cpus", "--cpus"),
            ("log_dir", "--log-dir"),
            # mixed_design / delta specific
            ("seed", "--seed"),
            ("stat_map", "--stat-map"),
            ("n_perm", "--n-perms"),
            ("correction", "--correction"),
            ("canonical_order_csv", "--canonical-order-csv"),
            ("participants_tsv", "--participants-tsv"),
            ("mask_path", "--mask-path"),
            ("conda_env", "--conda-env"),
            # custom_voxel specific (structured custom voxelwise group model)
            ("spec", "--spec"),
            ("map_manifest", "--map-manifest"),
            ("participants", "--participants"),
            ("output", "--output"),
            ("allowed_derivatives_root", "--allowed-derivatives-root"),
            ("external_tool_config", "--external-tool-config"),
            ("ptfce_directions", "--ptfce-directions"),
            ("nonfinite_policy", "--nonfinite-policy"),
            ("chunk_size", "--chunk-size"),
        ]
        for key, flag in xcpd_option_map:
            self._append_option(parts, flag, options.get(key))

        # Legacy options (kept for backward compatibility)
        legacy_option_map = [
            ("subject_job_id", "--subject-job-id"),
            ("config", "--config"),
            ("analysis_source", "--analysis-source"),
            ("measures", "--measures"),
            ("seeds", "--seeds"),
            ("network_grouping", "--network-grouping"),
            ("model_formula", "--model-formula"),
            ("covariates", "--covariates"),
            ("correction_method", "--correction-method"),
            ("cluster_forming_p", "--cluster-forming-p"),
            ("cluster_p", "--cluster-p"),
            ("q_threshold", "--q-threshold"),
            ("custom_mask", "--custom-mask"),
            ("min_subjects_pct", "--min-subjects-pct"),
            ("manifest_path", "--manifest"),
            ("max_parallel", "--max-parallel"),
            ("project_dir", "--project-dir"),
            ("remote_project_dir", "--remote-project-dir"),
        ]
        for key, flag in legacy_option_map:
            self._append_option(parts, flag, options.get(key))

        if options.get("test_mode") is True:
            parts.append("--test-mode")
        if options.get("dry_run") is True:
            parts.append("--dry-run")
        if options.get("overwrite") is True and options.get("kind") == "custom_voxel":
            parts.append("--overwrite")

        return " ".join(parts)

    def submit(
        self,
        analysis_type: AnalysisType,
        options: Dict,
        subjects: List[str],
        dry_run: bool = False,
        execution_mode: str = "hpc",
    ) -> ConnectivitySubmission:
        """Submit, or dry-run, a connectivity analysis and persist its record."""
        if analysis_type not in VALID_ANALYSIS_TYPES:
            raise ValueError(f"Unsupported analysis type: {analysis_type}")

        options_copy = dict(options or {})
        command = (
            self.build_group_level_command(options_copy)
            if analysis_type == "group_stats"
            else self.build_subject_level_command(analysis_type, options_copy, subjects)
        )

        job_id: Optional[str] = "DRY_RUN" if dry_run else None
        status = "submitted"
        notes = None
        if dry_run:
            options_copy["command_preview"] = command
        else:
            stdout, stderr, exit_code = self._execute(command, timeout=int(options_copy.get("timeout", 120)))
            job_id = self._extract_job_id(stdout) or self._extract_job_id(stderr)
            if exit_code != 0:
                status = "failed"
                notes = (stderr or stdout or f"Submission command failed with exit code {exit_code}").strip()
            elif not job_id:
                notes = (stdout or stderr or "Submission completed but no SLURM job ID was detected").strip()

        submission = ConnectivitySubmission(
            submission_id=self._new_submission_id(),
            analysis_type=analysis_type,
            job_id=job_id,
            submitted_at=datetime.now().isoformat(),
            options=options_copy,
            subjects=list(subjects or []),
            status=status,
            output_dir=self._output_dir(analysis_type, options_copy),
            notes=notes,
            execution_mode=execution_mode,
        )
        state = self.load_state()
        state.add(submission)
        self.save_state(state)
        return submission

    def refresh_status(self, submission_id: str) -> str:
        """Query SLURM for current status and persist the normalized result."""
        state = self.load_state()
        submission = state.submissions.get(submission_id)
        if submission is None:
            raise KeyError(f"Unknown connectivity submission: {submission_id}")
        if not submission.job_id:
            return submission.status
        if submission.job_id == "DRY_RUN":
            return submission.status

        job_id = shlex.quote(str(submission.job_id))
        sacct_cmd = f"sacct -j {job_id} -X --noheader --format=State --parsable2"
        stdout, _, exit_code = self._execute(sacct_cmd, timeout=30)
        raw_lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]

        if exit_code != 0 or not raw_lines:
            squeue_cmd = f"squeue -h -j {job_id} -o %T"
            stdout, _, _ = self._execute(squeue_cmd, timeout=30)
            raw_lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]

        normalized = self._aggregate_slurm_states(raw_lines)
        state.update_status(submission_id, normalized)
        self.save_state(state)
        return normalized

    def cancel(self, submission_id: str) -> bool:
        """Cancel a SLURM job with scancel and mark it cancelled on success."""
        state = self.load_state()
        submission = state.submissions.get(submission_id)
        if submission is None:
            raise KeyError(f"Unknown connectivity submission: {submission_id}")
        if not submission.job_id or submission.job_id == "DRY_RUN":
            state.update_status(submission_id, "cancelled")
            self.save_state(state)
            return True

        _, stderr, exit_code = self._execute(f"scancel {shlex.quote(str(submission.job_id))}", timeout=30)
        if exit_code == 0:
            state.update_status(submission_id, "cancelled")
            self.save_state(state)
            return True
        submission.notes = (stderr or "scancel failed").strip()
        self.save_state(state)
        return False

    def list_submissions(self) -> List[ConnectivitySubmission]:
        return sorted(
            self.load_state().submissions.values(),
            key=lambda submission: submission.submitted_at,
            reverse=True,
        )

    def _execute(self, command: str, timeout: int = 60) -> Tuple[str, str, int]:
        connection = self.connection
        created_connection = False
        if connection is None:
            connection = HPCConnection(self.hpc_config)
            created_connection = True

        try:
            if hasattr(connection, "is_connected") and not connection.is_connected:
                connection.connect()
            elif hasattr(connection, "connect") and not hasattr(connection, "is_connected"):
                connection.connect()
            return connection.execute(command, timeout=timeout)
        finally:
            if created_connection and hasattr(connection, "disconnect"):
                connection.disconnect()

    def _script_path(self, script_name: str, options: Dict) -> Path:
        """Resolve the script path for the submit command.

        For HPC runs the path must be a remote path (resolved against
        ``remote_project_dir`` or the configured ``remote_base``).  When the
        caller has explicitly opted into running from the app-resident
        ``neuconn_app/scripts/connectivity/`` directory (``options['use_app_scripts']``)
        or no remote root is available, fall back to the local symlinked
        directory inside the app — this keeps the app self-contained.
        """
        project_root = options.get("remote_project_dir") or options.get("project_root")
        if project_root:
            return Path(str(project_root)).expanduser() / "script" / script_name
        if options.get("use_app_scripts") or not self.hpc_config.remote_base:
            app_scripts = (
                Path(__file__).resolve().parent.parent
                / "scripts" / "connectivity" / script_name
            )
            if app_scripts.exists():
                return app_scripts
        if self.hpc_config.remote_base:
            return Path(self.hpc_config.remote_base).expanduser() / "script" / script_name
        return self._project_root() / "script" / script_name

    def _project_root(self) -> Path:
        configured = self.config.get("paths", {}).get("project_root") or self.config.get("project_root")
        if configured and "${" not in str(configured):
            return self._expand_path(configured)
        return Path(__file__).resolve().parents[2]

    @staticmethod
    def _expand_path(path_value: Any) -> Path:
        return Path(str(path_value)).expanduser()

    @staticmethod
    def _append_option(parts: List[str], flag: str, value: Any) -> None:
        if value is None or value == "" or value == [] or value == ():
            return
        if isinstance(value, bool):
            if value:
                parts.append(flag)
            return
        if isinstance(value, (list, tuple, set)):
            value = ",".join(str(item) for item in value if item is not None and str(item) != "")
            if not value:
                return
        parts.extend([flag, shlex.quote(str(value))])

    @staticmethod
    def _extract_job_id(output: str) -> Optional[str]:
        if not output:
            return None
        match = re.search(r"Submitted batch job\s+(\d+)", output)
        if match:
            return match.group(1)
        match = re.search(r"\b(\d+)(?:_[\d-]+)?\b", output.strip())
        return match.group(1) if match else None

    @staticmethod
    def _normalize_slurm_state(slurm_state: str) -> str:
        state = (slurm_state or "").strip().upper().split()[0]
        if state in {"COMPLETED"}:
            return "completed"
        if state in {"RUNNING", "COMPLETING", "CONFIGURING", "RESIZING"}:
            return "running"
        if state in {"PENDING", "SUSPENDED", "REQUEUED"}:
            return "submitted"
        if state in {"CANCELLED", "CANCELLED+"}:
            return "cancelled"
        if state in {"FAILED", "TIMEOUT", "NODE_FAIL", "OUT_OF_MEMORY", "PREEMPTED", "BOOT_FAIL", "DEADLINE"}:
            return "failed"
        return "failed" if state else "submitted"

    @classmethod
    def _aggregate_slurm_states(cls, raw_lines: List[str]) -> str:
        """Aggregate per-task SLURM states across an entire job or job array."""
        states = [cls._normalize_slurm_state(ln) for ln in raw_lines if ln and ln.strip()]
        if not states:
            return "submitted"
        if "running" in states:
            return "running"
        if "submitted" in states:
            # Mid-flight throttled array: some tasks finished/failed while others wait.
            return "running" if any(s != "submitted" for s in states) else "submitted"
        if "failed" in states:
            return "failed"
        if "cancelled" in states:
            return "cancelled"
        return "completed"

    def _output_dir(self, analysis_type: AnalysisType, options: Dict) -> Optional[str]:
        if options.get("output_dir"):
            return str(options["output_dir"])
        paths = self.config.get("paths", {})
        if analysis_type == "group_stats":
            # An explicit --out is the real destination of a group run; the
            # configured group_level_dir is unrelated to it and must not
            # override it.
            out = options.get("out")
            if out:
                return str(out)
            return paths.get("group_level_dir")
        return paths.get("subject_level_dir") or paths.get("derivatives_dir")

    @staticmethod
    def _new_submission_id() -> str:
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        return f"conn-{timestamp}-{uuid4().hex[:8]}"
