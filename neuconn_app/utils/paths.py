"""Filesystem safety, locking, and atomic-write helpers for DICOM ingest.

All ingest writes go through these helpers so a failed or concurrent operation
cannot leave a half-written JSON file or escape the configured BIDS root.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional


class PathSafetyError(ValueError):
    """Raised when a user-supplied path would escape its allowed root."""


def ensure_within(base: Path, candidate: Path) -> Path:
    """Resolve *candidate* and assert it stays inside *base*.

    Returns the resolved path. Symlinks are resolved before the check, so a
    symlink pointing outside the root is rejected rather than followed.
    """

    base_resolved = Path(base).expanduser().resolve()
    candidate_resolved = Path(candidate).expanduser().resolve()
    try:
        candidate_resolved.relative_to(base_resolved)
    except ValueError as exc:
        raise PathSafetyError(
            f"Refusing path outside {base_resolved}: {candidate_resolved}"
        ) from exc
    return candidate_resolved


def validate_label(value: str, kind: str) -> str:
    """Validate a BIDS subject/session label (without the ``sub-`` prefix)."""

    value = str(value).strip()
    if not re.fullmatch(r"[A-Za-z0-9]+", value):
        raise PathSafetyError(
            f"Invalid {kind} label {value!r}: only letters and digits are allowed."
        )
    return value


def normalize_subject_id(raw: str, bids_dir: Path, width: int = 3) -> str:
    """Normalize a subject identifier against the existing BIDS directory.

    Accepts ``033``, ``sub-033``, or an existing custom label. If a numeric
    identifier is ambiguous or not found, the project's zero-padded width is
    used. The result always starts with ``sub-``.
    """

    raw = str(raw).strip()
    if not raw:
        raise PathSafetyError("Subject ID is required.")
    if raw.lower().startswith("sub-"):
        raw = raw[4:]
    raw = validate_label(raw, "subject")

    bids_dir = Path(bids_dir)
    existing = sorted(
        p.name[4:] for p in bids_dir.glob("sub-*") if p.is_dir()
    ) if bids_dir.exists() else []

    if raw in existing:
        return f"sub-{raw}"

    if raw.isdigit():
        candidates = []
        for candidate in existing:
            if candidate.isdigit() and int(candidate) == int(raw):
                candidates.append(candidate)
        if len(candidates) == 1:
            return f"sub-{candidates[0]}"
        padded = f"{int(raw):0{width}d}"
        return f"sub-{padded}"

    return f"sub-{raw}"


def normalize_session_id(raw: str, subject_dir: Path, width: int = 2) -> str:
    """Normalize a session identifier against existing sessions for a subject."""

    raw = str(raw).strip()
    if not raw:
        raise PathSafetyError("Session ID is required.")
    if raw.lower().startswith("ses-"):
        raw = raw[4:]
    raw = validate_label(raw, "session")

    subject_dir = Path(subject_dir)
    existing = sorted(
        p.name[4:] for p in subject_dir.glob("ses-*") if p.is_dir()
    ) if subject_dir.exists() else []

    if raw in existing:
        return f"ses-{raw}"

    if raw.isdigit():
        candidates = [c for c in existing if c.isdigit() and int(c) == int(raw)]
        if len(candidates) == 1:
            return f"ses-{candidates[0]}"
        return f"ses-{int(raw):0{width}d}"

    return f"ses-{raw}"


def next_session_id(subject_dir: Path, width: int = 2) -> str:
    """Return the next free numeric session label, without creating anything."""

    numbers = []
    if Path(subject_dir).exists():
        for p in Path(subject_dir).glob("ses-*"):
            if p.is_dir() and p.name[4:].isdigit():
                numbers.append(int(p.name[4:]))
    return f"ses-{max(numbers, default=0) + 1:0{width}d}"


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Return the SHA-256 of a file without loading it all into memory."""

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@contextmanager
def file_lock(
    path: Path, timeout_seconds: Optional[float] = None
) -> Iterator[None]:
    """Exclusive process-safe lock, optionally failing after a bounded wait."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as handle:
        if timeout_seconds is None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        else:
            deadline = time.monotonic() + max(0.0, float(timeout_seconds))
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"Timed out waiting for lock: {path}")
                    time.sleep(min(0.1, remaining))
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def atomic_write_text(path: Path, text: str, mode: int = 0o664) -> None:
    """Write text to *path* atomically using a same-directory temp file."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def json_payload_bytes(payload: Any) -> bytes:
    """Return exactly the bytes :func:`atomic_write_json` will write.

    Exposed so a caller that journals an atomic JSON write can record the
    digest the write *will* produce before it happens, which is what lets a
    crash immediately after the write be recovered deterministically instead of
    being reported as an unverifiable conflict.
    """

    return (
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode("utf-8")


def atomic_write_json(path: Path, payload: Any, mode: int = 0o664) -> None:
    atomic_write_bytes(path, json_payload_bytes(payload), mode=mode)


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o664) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def read_json(path: Path, default: Optional[Any] = None) -> Any:
    path = Path(path)
    if not path.exists():
        return default
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def chmod_private(path: Path) -> None:
    """Best-effort 0600 for files, 0700 for directories."""

    path = Path(path)
    try:
        if path.is_dir():
            os.chmod(path, 0o700)
        elif path.exists():
            os.chmod(path, 0o600)
    except OSError:
        pass
