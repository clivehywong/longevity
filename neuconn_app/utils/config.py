"""
Configuration loading and persistence helpers.

This module keeps the existing YAML-backed workflow, then hydrates that
configuration with repository-specific derived paths and XCP-D defaults from
``neuconn_app/config.py``.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Sequence, Tuple, Union
import importlib.util
import json
import os
import shutil
import stat
import warnings

import jsonschema
import yaml

_PROJECT_CONFIG_PATH = Path(__file__).parent.parent / "config.py"
_PROJECT_CONFIG_SPEC = importlib.util.spec_from_file_location(
    "neuconn_project_config",
    _PROJECT_CONFIG_PATH,
)
if _PROJECT_CONFIG_SPEC is None or _PROJECT_CONFIG_SPEC.loader is None:
    raise ImportError(f"Could not load project config facade: {_PROJECT_CONFIG_PATH}")
project_config = importlib.util.module_from_spec(_PROJECT_CONFIG_SPEC)
_PROJECT_CONFIG_SPEC.loader.exec_module(project_config)

#: Shipped template that every project document is layered on top of.
DEFAULT_CONFIG_PATH = Path(__file__).parent.parent / "config" / "default_config.yaml"

#: Suffix of the advisory lock file that guards every conflict-safe write.
LOCK_SUFFIX = ".lock"

#: Default bounded wait for the per-file configuration lock, in seconds.
DEFAULT_LOCK_TIMEOUT = 10.0

#: Marker for "the caller did not pass expected_sha256" in :func:`save_config`.
_UNSET = object()

#: Structural bounds applied to every candidate document before it is hydrated.
#: A real project document is about six levels deep and a few hundred nodes, so
#: these bounds are far above anything legitimate. They exist only so a YAML
#: anchor cycle or an alias bomb is refused with a bounded, actionable message
#: instead of exhausting the interpreter stack or the process memory.
MAX_CONFIG_DEPTH = 32

#: Maximum number of container nodes visited while checking a candidate.
MAX_CONFIG_NODES = 50_000


class ConfigError(RuntimeError):
    """Base class for configuration load/save failures."""


class ConfigFormatError(ConfigError, ValueError):
    """The document on disk (or supplied by a caller) is not a YAML mapping."""


class ConfigStructureError(ConfigFormatError):
    """The candidate document is recursive, too deep or too large to hydrate.

    Raised instead of letting a YAML anchor cycle reach the recursive merge /
    expansion helpers, where it would surface as an uncaught ``RecursionError``.
    """


class ConfigValidationError(ConfigError, ValueError):
    """The candidate document does not hydrate into a valid configuration."""


class ConfigConflictError(ConfigError):
    """The target changed since the caller read it; nothing was written."""


class ConfigTargetError(ConfigError):
    """The write target is not a regular file that may be replaced."""


class _DeleteSentinel:
    """Marker value that removes the addressed key from the raw document."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "DELETE"

    def __bool__(self) -> bool:
        return False


#: Update value that deletes the addressed key instead of setting it.
DELETE = _DeleteSentinel()

#: An update key is a dotted string or an explicit tuple of path segments.
UpdatePath = Union[str, Sequence[str]]


@dataclass(frozen=True)
class ConfigDocument:
    """A raw configuration document plus its hydrated, validated view.

    ``raw`` is exactly what the file contains (sparse, templates and ``~``
    preserved). ``hydrated`` is the fully expanded runtime configuration the
    rest of the application consumes. ``sha256`` is the digest of the bytes
    that were read, and is ``None`` when the file does not exist.
    """

    path: Path
    raw: Dict[str, Any]
    hydrated: Dict[str, Any]
    sha256: Optional[str]

    @property
    def exists(self) -> bool:
        return self.sha256 is not None


def _load_default_config() -> Dict[str, Any]:
    with open(DEFAULT_CONFIG_PATH, "r") as f:
        loaded = yaml.safe_load(f) or {}
    if not isinstance(loaded, dict):
        raise ConfigFormatError(
            f"{DEFAULT_CONFIG_PATH} must contain a YAML mapping"
        )
    return loaded


def normalize_update_path(path: UpdatePath) -> Tuple[str, ...]:
    """Return *path* as a non-empty tuple of key segments."""

    if isinstance(path, str):
        parts = tuple(segment for segment in path.split(".") if segment)
    else:
        parts = tuple(str(segment) for segment in path)
    if not parts:
        raise ValueError(f"Empty configuration update path: {path!r}")
    return parts


def apply_config_updates(
    raw: Mapping[str, Any], updates: Mapping[UpdatePath, Any]
) -> Dict[str, Any]:
    """Return a copy of *raw* with every update applied.

    Dicts are merged key by key along the path, lists and scalars replace the
    addressed leaf wholesale, and the :data:`DELETE` sentinel removes it.
    An update never mutates the mapping it was given.

    A :data:`DELETE` for a path that is not present is a no-op: it never
    creates the intermediate mappings that would be needed to reach the leaf,
    so deleting an absent key cannot materialise empty sections.
    """

    candidate: Dict[str, Any] = deepcopy(dict(raw))
    for path, value in updates.items():
        parts = normalize_update_path(path)

        if value is DELETE:
            node: Optional[Dict[str, Any]] = candidate
            for segment in parts[:-1]:
                child = node.get(segment) if node is not None else None
                if not isinstance(child, dict):
                    node = None
                    break
                node = child
            if node is not None:
                node.pop(parts[-1], None)
            continue

        node = candidate
        for segment in parts[:-1]:
            if segment not in node or node[segment] is None:
                node[segment] = {}
            child = node.get(segment)
            if not isinstance(child, dict):
                raise ConfigFormatError(
                    "Cannot set "
                    + ".".join(parts)
                    + f": {segment!r} is not a mapping in the document"
                )
            node = child
        node[parts[-1]] = deepcopy(value)
    return candidate


def read_raw_config(config_path: Union[str, Path]) -> Tuple[Dict[str, Any], Optional[str]]:
    """Read the raw mapping and the SHA-256 of the bytes behind it.

    A missing file yields ``({}, None)``. A file that is not a YAML mapping
    raises :class:`ConfigFormatError`. Nothing is written or locked.
    """

    from .paths import sha256_bytes

    path = Path(config_path)
    if not path.exists():
        return {}, None
    data = path.read_bytes()
    digest = sha256_bytes(data)
    try:
        loaded = yaml.safe_load(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigFormatError(f"{path} is not readable YAML: {exc}") from exc
    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        raise ConfigFormatError(
            f"{path} must contain a YAML mapping, got {type(loaded).__name__}"
        )
    return loaded, digest


def _format_config_path(parts: Tuple[str, ...]) -> str:
    """Return a bounded, human-readable dotted path for an error message."""

    if not parts:
        return "the document root"
    return ".".join(parts)


def assert_document_structure(
    document: Any, *, source: str = "The configuration document"
) -> None:
    """Refuse a recursive, over-deep or over-large document.

    ``yaml.safe_load`` happily builds a self-referencing mapping from an anchor
    that points back at itself, and an alias bomb can expand a few lines into
    an enormous tree. Both reach the recursive merge / expansion helpers as an
    uncaught ``RecursionError`` or a hang, so they are refused here instead,
    before anything is merged, hydrated or written.

    A node is compared against the containers on its **current path**, so a
    plain shared alias (the same mapping reached twice without a loop) is still
    accepted; only a genuine cycle is refused. Every container visit is counted,
    so an alias bomb is bounded by :data:`MAX_CONFIG_NODES` rather than by
    memory. The walk itself is bounded by :data:`MAX_CONFIG_DEPTH`, which is
    what keeps this check from recursing without limit.

    Nothing is written and nothing is mutated.
    """

    if document is None:
        return
    if not isinstance(document, Mapping):
        raise ConfigStructureError(
            f"{source} must be a mapping, got {type(document).__name__}. "
            "Nothing was applied."
        )

    visited = 0

    def walk(node: Any, path: Tuple[str, ...], depth: int, ancestors: set) -> None:
        nonlocal visited

        if depth > MAX_CONFIG_DEPTH:
            raise ConfigStructureError(
                f"{source} nests deeper than {MAX_CONFIG_DEPTH} levels at "
                f"{_format_config_path(path)}. Nothing was applied."
            )

        if isinstance(node, Mapping):
            children = [(str(key), value) for key, value in node.items()]
        elif isinstance(node, (list, tuple)):
            children = [(f"[{index}]", value) for index, value in enumerate(node)]
        else:
            return

        marker = id(node)
        if marker in ancestors:
            raise ConfigStructureError(
                f"{source} contains a recursive alias at "
                f"{_format_config_path(path)}: a YAML anchor refers back to "
                "one of its own parents, which cannot be expanded. Nothing "
                "was applied."
            )

        ancestors.add(marker)
        try:
            for key, value in children:
                visited += 1
                if visited > MAX_CONFIG_NODES:
                    raise ConfigStructureError(
                        f"{source} expands to more than "
                        f"{MAX_CONFIG_NODES} nested entries at "
                        f"{_format_config_path(path + (key,))}, which usually "
                        "means repeated YAML aliases. Nothing was applied."
                    )
                walk(value, path + (key,), depth + 1, ancestors)
        finally:
            ancestors.discard(marker)

    walk(document, (), 0, set())


def validate_section_mappings(
    candidate: Mapping[str, Any],
    reference: Mapping[str, Any],
    *,
    source: str = "The candidate configuration",
    max_report: int = 5,
) -> None:
    """Refuse a candidate that replaces a mapping section with a non-mapping.

    *reference* is the configuration the candidate will be diffed against, so a
    path the reference holds as a mapping must still be a mapping in the
    candidate. Allowing anything else lets a malformed section reach the
    allowlisted diff, where every leaf below it reads as "absent" and Save then
    deletes the explicit values of that section from the project file.

    A section the candidate omits entirely is fine: the reference values are
    kept. A key the reference does not have is not inspected, so foreign keys
    stay ignored rather than becoming a new reason to refuse an upload.

    At most *max_report* offending paths are named, so the message stays
    bounded no matter how large the document is. Nothing is written and
    nothing is mutated.
    """

    problems: list[str] = []
    total = 0

    def walk(candidate_node: Any, reference_node: Any, path: Tuple[str, ...], depth: int) -> None:
        nonlocal total

        if depth > MAX_CONFIG_DEPTH:
            return
        if not isinstance(candidate_node, Mapping) or not isinstance(
            reference_node, Mapping
        ):
            return

        for key, reference_value in reference_node.items():
            if not isinstance(reference_value, Mapping):
                continue
            if key not in candidate_node:
                continue
            candidate_value = candidate_node[key]
            dotted = _format_config_path(path + (str(key),))
            if not isinstance(candidate_value, Mapping):
                total += 1
                if len(problems) < max_report:
                    described = (
                        "empty (null)"
                        if candidate_value is None
                        else type(candidate_value).__name__
                    )
                    problems.append(f"{dotted} ({described})")
                continue
            walk(candidate_value, reference_value, path + (str(key),), depth + 1)

    walk(candidate, reference, (), 0)

    if not total:
        return

    listed = "; ".join(problems)
    if total > len(problems):
        listed += f"; and {total - len(problems)} more"
    raise ConfigFormatError(
        f"{source} has {total} section(s) that must be a mapping but are not: "
        f"{listed}. Nothing was applied."
    )


def hydrate_config(raw: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Hydrate and validate a raw mapping entirely in memory.

    The shipped defaults, the project facade, ``${var}``/``~`` expansion and
    the required-key validation all run here. No target file is touched.
    """

    assert_document_structure(raw)
    raw_paths = (raw or {}).get("paths")
    explicit_path_keys = (
        {
            key
            for key, value in raw_paths.items()
            if not (key == "project_root" and value == "${project_root}")
        }
        if isinstance(raw_paths, Mapping)
        else set()
    )
    merged = merge_configs(_load_default_config(), dict(raw or {}))
    try:
        hydrated = project_config.ensure_project_defaults(
            merged, explicit_path_keys=explicit_path_keys
        )
        hydrated = expand_config_vars(hydrated)
        validate_config(hydrated)
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        raise ConfigValidationError(
            f"The candidate configuration does not hydrate into a valid "
            f"configuration: {exc}"
        ) from exc
    return hydrated


def load_config_document(config_path: Union[str, Path]) -> ConfigDocument:
    """Read *config_path* and return its raw mapping, hash and hydrated view."""

    path = Path(config_path)
    raw, digest = read_raw_config(path)
    hydrated = hydrate_config(raw)
    return ConfigDocument(path=path, raw=raw, hydrated=hydrated, sha256=digest)


def config_lock_path(config_path: Union[str, Path]) -> Path:
    """Return the advisory lock file that guards *config_path*."""

    path = Path(config_path)
    return path.with_name(f"{path.name}{LOCK_SUFFIX}")


def load_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    """Load, expand, and hydrate the NeuConn configuration."""
    raw: Dict[str, Any] = {}
    if config_path and Path(config_path).exists():
        raw, _ = read_raw_config(config_path)
    return hydrate_config(raw)


def _read_process_umask() -> int:
    """Return the process umask without leaving it changed.

    ``/proc/self/status`` is preferred because it needs no process-wide
    mutation at all; the ``os.umask`` probe is only a fallback.
    """

    try:
        with open("/proc/self/status", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("Umask:"):
                    return int(line.split()[1], 8)
    except (OSError, ValueError, IndexError):  # pragma: no cover - platform fallback
        pass
    current = os.umask(0)
    os.umask(current)
    return current


#: Process umask, read once at import. Reading it later with ``os.umask`` would
#: briefly change the umask for every thread in the process, which is a race
#: with any concurrent file creation.
_PROCESS_UMASK = _read_process_umask()


def _current_umask() -> int:
    """Return the cached process umask. Never mutates process state."""

    return _PROCESS_UMASK


def current_umask() -> int:
    """Public, cached process umask.

    Shared by the other writers so none of them has to probe ``os.umask``,
    which would briefly change the umask for every thread in the process.
    """

    return _PROCESS_UMASK


def _assert_writable_target(path: Path) -> None:
    """Fail closed when *path* is not a regular file we may replace.

    A symbolic link is refused rather than followed or replaced: writing
    through it would silently edit a different project, and replacing it would
    destroy the link the administrator created.
    """

    if path.is_symlink():
        raise ConfigTargetError(
            f"{path} is a symbolic link; refusing to replace it. Point the "
            "project registry at the real file instead."
        )
    if path.exists() and not path.is_file():
        raise ConfigTargetError(
            f"{path} exists but is not a regular file; refusing to write it."
        )


def serialize_raw_document(raw: Mapping[str, Any]) -> str:
    """Return exactly the YAML text :func:`_write_raw_document` will write."""

    return yaml.dump(dict(raw), default_flow_style=False, sort_keys=False)


def _write_raw_document(
    path: Path, raw: Mapping[str, Any], payload: Optional[str] = None
) -> None:
    """Serialise, back up and atomically replace *path* with *raw*.

    The caller owns any locking: this helper never acquires a lock, so it can
    be used from inside an already-held lock without deadlocking.
    """

    from .paths import atomic_write_text

    _assert_writable_target(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    if payload is None:
        payload = serialize_raw_document(raw)

    if path.exists():
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError:
            mode = 0o666 & ~_current_umask()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup_path = path.with_name(f"{path.name}.{stamp}.bak")
        # A failed backup aborts the save: the original is then untouched and
        # the caller sees the error instead of a silent partial success.
        shutil.copy2(path, backup_path)
    else:
        # A brand new file gets the permissions the process umask allows,
        # never a hardcoded group-writable mode.
        mode = 0o666 & ~_current_umask()

    atomic_write_text(path, payload, mode=mode)


def _conflict_safe_write(
    config_path: Union[str, Path],
    expected_sha256: Optional[str],
    timeout: float,
    build_candidate,
    before_write: Optional[Callable[[Path, bytes], None]] = None,
) -> ConfigDocument:
    """Read, verify, validate and write under a single bounded file lock.

    ``build_candidate`` receives the raw mapping currently on disk and returns
    the raw mapping to write (or ``None`` for "no change"). Every step happens
    while the lock is held, so the hash check, the write and the returned
    document cannot be split by another writer: the caller receives the
    document exactly as it was left on disk, with no post-write re-read race.

    ``before_write`` is an optional journal hook called inside the lock, after
    the candidate is validated and immediately before the replacement, with
    the exact bytes the replacement will install. It defaults to ``None``, so
    every existing caller is unchanged.
    """

    from .paths import file_lock

    path = Path(config_path)
    _assert_writable_target(path)
    with file_lock(config_lock_path(path), timeout_seconds=timeout):
        current_raw, current_sha = read_raw_config(path)
        if current_sha != expected_sha256:
            raise ConfigConflictError(
                f"{path} changed on disk since it was loaded "
                f"(expected sha256 {expected_sha256!r}, found {current_sha!r}). "
                "Nothing was written."
            )
        candidate = build_candidate(current_raw)
        if candidate is None or candidate == current_raw:
            return load_config_document(path)
        hydrate_config(candidate)
        payload = serialize_raw_document(candidate)
        if before_write is not None:
            before_write(path, payload.encode("utf-8"))
        _write_raw_document(path, candidate, payload=payload)
        # Re-read inside the lock so the returned document is the file this
        # writer produced, not whatever a later writer may have left behind.
        written_raw, written_sha = read_raw_config(path)
        return ConfigDocument(
            path=path,
            raw=written_raw,
            hydrated=hydrate_config(written_raw),
            sha256=written_sha,
        )


def patch_config(
    config_path: Union[str, Path],
    updates: Mapping[UpdatePath, Any],
    expected_sha256: Optional[str],
    timeout: float = DEFAULT_LOCK_TIMEOUT,
    before_write: Optional[Callable[[Path, bytes], None]] = None,
) -> ConfigDocument:
    """Apply every update to the raw YAML of *config_path* in one locked pass.

    All updates are applied to the raw document read *inside* the lock, so a
    second writer cannot interleave between them. The candidate is hydrated and
    validated in memory before anything is written; a validation failure, a
    stale ``expected_sha256`` or a failed backup leaves the target untouched
    and creates no backup.

    ``before_write`` is an optional journal hook called inside the lock with
    the exact bytes the replacement will install; see
    :func:`_conflict_safe_write`.
    """

    if not isinstance(updates, Mapping):
        raise TypeError("updates must be a mapping of path -> value")

    return _conflict_safe_write(
        config_path,
        expected_sha256,
        timeout,
        lambda current_raw: apply_config_updates(current_raw, updates),
        before_write=before_write,
    )


def replace_config(
    config_path: Union[str, Path],
    raw: Mapping[str, Any],
    expected_sha256: Optional[str],
    timeout: float = DEFAULT_LOCK_TIMEOUT,
    before_write: Optional[Callable[[Path, bytes], None]] = None,
) -> ConfigDocument:
    """Replace the whole raw document, guarded by hash and lock."""

    if not isinstance(raw, Mapping):
        raise ConfigFormatError(
            f"A configuration document must be a mapping, got {type(raw).__name__}"
        )

    candidate = deepcopy(dict(raw))
    return _conflict_safe_write(
        config_path,
        expected_sha256,
        timeout,
        lambda _current_raw: candidate,
        before_write=before_write,
    )


def save_config(
    config: Dict[str, Any],
    config_path: str,
    *,
    expected_sha256: Any = _UNSET,
    timeout: float = DEFAULT_LOCK_TIMEOUT,
) -> None:
    """Save configuration to YAML, atomically, keeping a timestamped backup.

    The document is serialised in memory first, written to a same-directory
    temporary file, fsynced, and only then moved over the target with
    ``os.replace``. A failure at any point therefore leaves the previous file
    completely intact: it can never be truncated or half-written, and no
    temporary file is left behind.

    When the target already exists it is copied to a timestamped ``.bak``
    sibling *before* the replacement, and the target's permission bits are
    reapplied to the new file. If the backup cannot be written the save is
    aborted and nothing changes.

    Note: the YAML is re-serialised from the in-memory mapping, so formatting
    is normalised and comments present in the previous file are **not**
    preserved. No extra dependency is introduced to keep them.

    Passing ``expected_sha256`` routes the write through :func:`replace_config`
    (bounded lock, re-read, hash check, in-memory validation). Omitting it keeps
    the legacy unlocked behaviour, which is retained only for compatibility
    with existing callers and tests and must not be used by new code.
    """

    if expected_sha256 is _UNSET:
        warnings.warn(
            "save_config() without expected_sha256 writes without a lock or a "
            "conflict check; use patch_config()/replace_config() instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        _write_raw_document(Path(config_path), config)
        return

    replace_config(config_path, config, expected_sha256, timeout=timeout)


def validate_config(config: Dict[str, Any]) -> bool:
    """Validate required top-level sections and key paths."""
    required_keys = ["project", "paths", "xcpd", "roi_config"]
    for key in required_keys:
        if key not in config:
            raise ValueError(f"Missing required config key: {key}")

    project_root = config.get("project_root") or config.get("paths", {}).get("project_root")
    if not project_root:
        raise ValueError("Missing project_root in configuration")

    paths = config.get("paths", {})
    for key in ("bids_dir", "derivatives_dir", "fmriprep_dir", "roi_config_path"):
        if key not in paths:
            raise ValueError(f"Missing required derived path: paths.{key}")

    return True


def merge_configs(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Deep merge two configuration dictionaries."""
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = merge_configs(result[key], value)
        else:
            result[key] = value
    return result


def expand_config_vars(config: Dict[str, Any]) -> Dict[str, Any]:
    """Expand ${var} references and ``~`` values in the config tree."""
    import re

    def _flatten(d: Dict[str, Any], prefix: str = "") -> Dict[str, Any]:
        flat: Dict[str, Any] = {}
        for key, value in d.items():
            if isinstance(value, str):
                flat.setdefault(key, value)
                if prefix:
                    flat.setdefault(f"{prefix}.{key}", value)
            elif isinstance(value, dict):
                for nested_key, nested_val in _flatten(value, key).items():
                    flat.setdefault(nested_key, nested_val)
        return flat

    global_flat: Dict[str, Any] = {}
    max_string_len = 8192
    max_total_bytes = 1_048_576
    total_expanded_bytes = 0

    def expand_value(value: Any, local_context: Dict[str, Any]) -> Any:
        nonlocal total_expanded_bytes
        if isinstance(value, str):
            def replace_var(match: re.Match[str]) -> str:
                var_name = match.group(1)
                token = match.group(0)
                if var_name in local_context and local_context[var_name] != token:
                    return str(local_context[var_name])
                if var_name in global_flat and global_flat[var_name] != token:
                    return str(global_flat[var_name])
                return os.environ.get(var_name, token)

            expanded = re.sub(r"\$\{(\w+)\}", replace_var, value)
            if len(expanded) > max_string_len:
                raise ValueError(
                    f"Expanded configuration value exceeds {max_string_len} characters "
                    "(possible recursive ${var} reference)."
                )
            total_expanded_bytes += len(expanded.encode("utf-8"))
            if total_expanded_bytes > max_total_bytes:
                raise ValueError(
                    f"Expanded configuration exceeds {max_total_bytes} bytes "
                    "(possible recursive ${var} reference)."
                )
            return os.path.expanduser(expanded)

        if isinstance(value, dict):
            return {k: expand_value(v, value) for k, v in value.items()}

        if isinstance(value, list):
            return [expand_value(item, local_context) for item in value]

        return value

    # Expand to a bounded fixed point with cycle detection (seen states) and
    # strict string/total byte caps so cyclic ${var} references fail loudly
    # instead of inflating exponentially.
    result = config
    max_passes = 10
    seen_snapshots = set()
    for _ in range(max_passes):
        total_expanded_bytes = 0
        global_flat = _flatten(result)
        next_result = expand_value(result, result)
        if next_result == result:
            return result
        snapshot = json.dumps(next_result, sort_keys=True, default=str)
        if snapshot in seen_snapshots:
            raise ValueError("Cyclic ${var} reference detected in configuration.")
        seen_snapshots.add(snapshot)
        result = next_result
    raise ValueError(
        f"Configuration variable expansion did not converge within {max_passes} passes "
        "(possible cyclic ${var} reference)."
    )


def dump_config_json(config: Dict[str, Any], output_path: str) -> None:
    """Write the current config to JSON for debugging or downstream tools."""
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with open(output, "w") as f:
        json.dump(config, f, indent=2, sort_keys=True)


def get_default_config() -> Dict[str, Any]:
    """Return the default hydrated configuration."""
    return load_config()


def requires_pipeline_rerun(key_path: str) -> bool:
    """Proxy for path invalidation checks used in the UI."""
    return project_config.requires_pipeline_rerun(key_path)
