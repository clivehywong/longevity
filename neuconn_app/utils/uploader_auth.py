"""Signed, short-lived tokens for the standalone chunked uploader."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict

from .projects import Project


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def secret_path(project: Project) -> Path:
    path = Path(project.root) / ".neuconn" / "auth" / "uploader_secret"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def get_secret(project: Project) -> bytes:
    path = secret_path(project)
    if path.exists():
        data = path.read_bytes()
        # Legacy files contain raw bytes plus one appended newline. Do not use
        # strip(): random secrets may legitimately start/end with whitespace.
        return data[:-1] if data.endswith(b"\n") else data
    secret = secrets.token_hex(32).encode("ascii")
    path.write_bytes(secret + b"\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return secret


def create_token(
    project: Project,
    username: str,
    subject: str = "",
    session: str = "",
    batch: bool = False,
    ttl_seconds: int = 7200,
) -> str:
    payload = {
        "p": project.id,
        "u": username,
        "s": subject,
        "e": session,
        "b": bool(batch),
        "exp": int(time.time()) + int(ttl_seconds),
        "n": secrets.token_hex(8),
    }
    encoded = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(get_secret(project), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}"


def verify_token(project: Project, token: str) -> Dict[str, Any]:
    if not token or "." not in token:
        raise ValueError("Missing upload token.")
    encoded, signature = token.rsplit(".", 1)
    expected = hmac.new(
        get_secret(project), encoded.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise ValueError("Invalid upload token.")
    try:
        payload = json.loads(_b64decode(encoded).decode("utf-8"))
    except Exception as exc:
        raise ValueError("Malformed upload token.") from exc
    if payload.get("p") != project.id:
        raise ValueError("Upload token belongs to a different project.")
    if int(payload.get("exp", 0)) < int(time.time()):
        raise ValueError("Upload token has expired; generate a new link.")
    return payload
