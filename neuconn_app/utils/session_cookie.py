"""Signed, expiring session cookies for NeuConn persistent login.

Security model and boundaries
-----------------------------
* **No password storage:** browser cookies never contain plaintext passwords or
  raw password hashes. Only a compact JSON payload carrying the username,
  active project ID, fixed expiration timestamp, a server-keyed password
  fingerprint (``HMAC-SHA256(secret, password_hash)[:16]``), version, and nonce
  is signed with HMAC-SHA256.
* **Per-auth-directory secret:** signing uses
  ``<users_file.parent>/session_secret`` created atomically with mode ``0o600``
  under ``file_lock`` **only** when minting a cookie. Verification never
  creates the secret file and fails closed if it is missing.
* **Immediate revocation & logout boundary:** rotating the secret, resetting a
  user's password (which changes the server-keyed password fingerprint without
  altering ``users.yaml``), disabling/deleting the account, or invalidating its
  role or project assignment immediately rejects the cookie on both restore and
  active-session refresh. Clicking Sign out clears the cookie in the current
  browser and marks the active session logged out; invalidating a *copied*
  cookie held elsewhere requires resetting the password, disabling/deleting the
  account, or rotating ``session_secret``.
* **Streamlit cookie-writing boundary:** Streamlit's WebSocket rerun model does
  not expose an HTTP response ``Set-Cookie`` header API to app code. Cookies
  are read server-side via ``st.context.cookies`` and written/cleared via
  same-origin ``st.components.v1.html`` (``Path=/; SameSite=Lax``, plus
  ``; Secure`` on HTTPS). Because JavaScript-written cookies cannot be marked
  ``HttpOnly``, persistent login is opt-in (unchecked by default for shared
  workstations), bounded by ``remember_days``, and strictly validated before
  rendering any script fragment.

This module intentionally contains **zero** Streamlit input widgets.
"""

from __future__ import annotations

import base64
import email.utils
import hashlib
import hmac
import json
import re
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional

from .paths import atomic_write_text, file_lock

TOKEN_VERSION = 1
DEFAULT_REMEMBER_DAYS = 14
MAX_REMEMBER_DAYS = 90
EXPIRY_SKEW_SECONDS = 60
MAX_TOKEN_LENGTH = 4096
DEFAULT_LOCK_TIMEOUT = 10.0

COOKIE_NAME_RE = re.compile(r"^neuconn_session_[0-9a-f]{8}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+\.[0-9a-f]{64}$")
PASSWORD_FP_RE = re.compile(r"^[0-9a-f]{16}$")
NONCE_RE = re.compile(r"^[0-9a-f]{16}$")
_EXPECTED_PAYLOAD_KEYS = frozenset({"v", "u", "p", "exp", "pf", "n"})


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _users_path(auth: Dict[str, Any]) -> Path:
    return Path(auth["users_file"]).expanduser().resolve()


def remember_days(auth: Dict[str, Any]) -> int:
    """Return the configured persistent-login window in days (``0`` disables)."""

    raw = auth.get("remember_days", DEFAULT_REMEMBER_DAYS)
    if isinstance(raw, bool):
        return 0
    try:
        days = int(raw)
    except (TypeError, ValueError):
        return 0
    if days <= 0:
        return 0
    return min(days, MAX_REMEMBER_DAYS)


def remember_timeout_seconds(auth: Dict[str, Any]) -> int:
    """Return the persistent-login window in seconds (``0`` disables)."""

    return remember_days(auth) * 86400


def cookie_name(auth: Dict[str, Any]) -> str:
    """Return a deterministic cookie name scoped to the resolved users file.

    Multiple NeuConn instances running on ``127.0.0.1`` with different ports
    share browser cookies; hashing the resolved ``users_file`` path isolates
    them without exposing filesystem paths to the browser.
    """

    digest = hashlib.sha256(str(_users_path(auth)).encode("utf-8")).hexdigest()[:8]
    return f"neuconn_session_{digest}"


def secret_path(auth: Dict[str, Any]) -> Path:
    """Return the signing-secret path alongside ``users.yaml``."""

    return _users_path(auth).parent / "session_secret"


def _read_secret(path: Path) -> Optional[bytes]:
    """Read an existing secret without creating it; strip one trailing newline."""

    if not path.exists():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if data.endswith(b"\n"):
        data = data[:-1]
    if not data.strip():
        return None
    return data


def read_secret(auth: Dict[str, Any]) -> Optional[bytes]:
    """Public read-only accessor for the existing signing secret (never creates it)."""

    return _read_secret(secret_path(auth))


def get_or_create_secret(auth: Dict[str, Any]) -> bytes:
    """Load the signing secret, creating it atomically at mode ``0o600`` if absent."""

    path = secret_path(auth)
    existing = _read_secret(path)
    if existing is not None:
        return existing
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_suffix(".lock"), timeout_seconds=DEFAULT_LOCK_TIMEOUT):
        existing = _read_secret(path)
        if existing is not None:
            return existing
        secret_text = secrets.token_hex(32)
        atomic_write_text(path, secret_text + "\n", mode=0o600)
        return secret_text.encode("ascii")


def password_fingerprint(secret: bytes, password_hash: str) -> str:
    """Return a 16-hex-char server-keyed fingerprint of the stored password hash."""

    return hmac.new(
        secret,
        b"pw_fp:" + str(password_hash).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:16]


def _token_signature(secret: bytes, encoded: str) -> str:
    return hmac.new(
        secret,
        b"tok:" + encoded.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def create_session_token_with_secret(
    secret: bytes,
    auth: Dict[str, Any],
    *,
    username: str,
    project_id: Optional[str],
    expires_at: float,
    password_hash: str,
    now: Optional[float] = None,
) -> str:
    """Mint an HMAC-SHA256 signed session cookie token using an already-loaded secret."""

    max_ttl = remember_timeout_seconds(auth)
    if max_ttl <= 0:
        raise ValueError("Persistent session cookies are disabled.")
    if not secret or not secret.strip():
        raise ValueError("Signing secret must not be empty.")
    clean_user = str(username or "").strip()
    if not clean_user:
        raise ValueError("Username must not be empty.")
    if not password_hash:
        raise ValueError("Password hash must not be empty.")

    current_ts = time.time() if now is None else float(now)
    exp = int(expires_at)
    if exp <= current_ts:
        raise ValueError("Session expiration must be in the future.")
    if exp > current_ts + max_ttl + EXPIRY_SKEW_SECONDS:
        raise ValueError("Session expiration exceeds the configured remember window.")

    payload = {
        "v": TOKEN_VERSION,
        "u": clean_user,
        "p": str(project_id or ""),
        "exp": exp,
        "pf": password_fingerprint(secret, password_hash),
        "n": secrets.token_hex(8),
    }
    encoded = _b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature = _token_signature(secret, encoded)
    token = f"{encoded}.{signature}"
    if len(token) > MAX_TOKEN_LENGTH:
        raise ValueError("Session token exceeds maximum allowed length.")
    return token


def create_session_token(
    auth: Dict[str, Any],
    *,
    username: str,
    project_id: Optional[str],
    expires_at: float,
    password_hash: str,
    now: Optional[float] = None,
) -> str:
    """Mint an HMAC-SHA256 signed session cookie token."""

    max_ttl = remember_timeout_seconds(auth)
    if max_ttl <= 0:
        raise ValueError("Persistent session cookies are disabled.")
    secret = get_or_create_secret(auth)
    return create_session_token_with_secret(
        secret,
        auth,
        username=username,
        project_id=project_id,
        expires_at=expires_at,
        password_hash=password_hash,
        now=now,
    )


def verify_session_token(
    auth: Dict[str, Any],
    token: str,
    *,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Verify signature, schema, and expiry of a session cookie token.

    Never creates the signing-secret file and returns ``None`` for any invalid,
    tampered, malformed, expired, or out-of-window token.
    """

    max_ttl = remember_timeout_seconds(auth)
    if max_ttl <= 0:
        return None
    if (
        not isinstance(token, str)
        or len(token) > MAX_TOKEN_LENGTH
        or not TOKEN_RE.fullmatch(token)
    ):
        return None
    secret = read_secret(auth)
    if secret is None:
        return None

    encoded, signature = token.rsplit(".", 1)
    expected = _token_signature(secret, encoded)
    if not hmac.compare_digest(signature, expected):
        return None

    try:
        payload = json.loads(_b64decode(encoded).decode("utf-8"))
    except Exception:
        return None

    if not isinstance(payload, dict) or set(payload) != _EXPECTED_PAYLOAD_KEYS:
        return None
    version = payload.get("v")
    if isinstance(version, bool) or not isinstance(version, int) or version != TOKEN_VERSION:
        return None
    username = payload.get("u")
    if not isinstance(username, str) or not username or username.strip() != username:
        return None
    project_id = payload.get("p")
    if not isinstance(project_id, str):
        return None
    pf = payload.get("pf")
    if not isinstance(pf, str) or not PASSWORD_FP_RE.fullmatch(pf):
        return None
    nonce = payload.get("n")
    if not isinstance(nonce, str) or not NONCE_RE.fullmatch(nonce):
        return None
    exp = payload.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, int):
        return None

    current_ts = time.time() if now is None else float(now)
    if not (current_ts < exp <= current_ts + max_ttl + EXPIRY_SKEW_SECONDS):
        return None
    return payload


def read_browser_cookie(name: str) -> Optional[str]:
    """Read *name* from ``st.context.cookies``, returning ``None`` if unavailable."""

    try:
        import streamlit as st

        value = st.context.cookies.get(name)
    except Exception:
        return None
    if value is None:
        return None
    text = str(value)
    return text if text else None


def build_set_cookie_html(
    name: str,
    token: str,
    expires_at: float,
    *,
    now: Optional[float] = None,
) -> str:
    """Build a zero-height same-origin script that sets the signed cookie."""

    if not isinstance(name, str) or not COOKIE_NAME_RE.fullmatch(name):
        raise ValueError(f"Invalid session cookie name: {name!r}")
    if (
        not isinstance(token, str)
        or len(token) > MAX_TOKEN_LENGTH
        or not TOKEN_RE.fullmatch(token)
    ):
        raise ValueError("Invalid session cookie token.")

    current_ts = time.time() if now is None else float(now)
    max_age = int(expires_at - current_ts)
    if max_age <= 0:
        raise ValueError("Cookie expiration must be in the future.")
    expires_gmt = email.utils.formatdate(int(expires_at), usegmt=True)
    return (
        "<script>\n"
        "try {\n"
        f"  const name = {json.dumps(name)};\n"
        f"  const token = {json.dumps(token)};\n"
        f"  const maxAge = {json.dumps(max_age)};\n"
        f"  const expiresGmt = {json.dumps(expires_gmt)};\n"
        "  const secure = window.parent.location.protocol === 'https:' ? '; Secure' : '';\n"
        "  window.parent.document.cookie = name + '=' + token + '; Path=/; Max-Age=' + "
        "maxAge + '; Expires=' + expiresGmt + '; SameSite=Lax' + secure;\n"
        "} catch (e) { console.debug('session cookie set skipped', e); }\n"
        "</script>\n"
    )


def build_clear_cookie_html(name: str) -> str:
    """Build a zero-height same-origin script that deletes the signed cookie."""

    if not isinstance(name, str) or not COOKIE_NAME_RE.fullmatch(name):
        raise ValueError(f"Invalid session cookie name: {name!r}")

    return (
        "<script>\n"
        "try {\n"
        f"  const name = {json.dumps(name)};\n"
        "  const secure = window.parent.location.protocol === 'https:' ? '; Secure' : '';\n"
        "  window.parent.document.cookie = name + '=; Path=/; Max-Age=0; "
        "Expires=Thu, 01 Jan 1970 00:00:00 GMT; SameSite=Lax' + secure;\n"
        "} catch (e) { console.debug('session cookie clear skipped', e); }\n"
        "</script>\n"
    )


def render_cookie_sync(pending: Dict[str, Any]) -> None:
    """Emit a zero-height component iframe to apply one queued cookie mutation."""

    import streamlit as st

    action = pending.get("action")
    if action == "set":
        html = build_set_cookie_html(
            pending["name"],
            pending["token"],
            float(pending["expires_at"]),
        )
        st.components.v1.html(html, height=0)
    elif action == "clear":
        html = build_clear_cookie_html(pending["name"])
        st.components.v1.html(html, height=0)
