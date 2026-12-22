"""Authentication, roles, and audit logging for NeuConn.

Passwords are stored as PBKDF2-HMAC-SHA256 hashes in a local YAML file. The
module is deliberately dependency-free (stdlib + PyYAML) and works both as a
core library and as Streamlit UI helpers.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import yaml

from utils import ui_help

from .paths import atomic_write_text, file_lock


PBKDF2_ITERATIONS = 600_000
PASSWORD_ALGORITHM = "pbkdf2_sha256"


def hash_password(password: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    if not password:
        raise ValueError("Password must not be empty")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "$".join(
        [
            PASSWORD_ALGORITHM,
            str(iterations),
            base64.b64encode(salt).decode("ascii"),
            base64.b64encode(digest).decode("ascii"),
        ]
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_b64, digest_b64 = encoded.split("$", 3)
        if algorithm != PASSWORD_ALGORITHM:
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, int(iterations)
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def _users_path(auth: Dict[str, Any]) -> Path:
    return Path(auth["users_file"]).expanduser().resolve()


def _audit_path(auth: Dict[str, Any]) -> Path:
    return _users_path(auth).parent.parent / "audit" / "auth.jsonl"


def load_users(auth: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    path = _users_path(auth)
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    users = data.get("users", {})
    return users if isinstance(users, dict) else {}


def save_users(auth: Dict[str, Any], users: Dict[str, Dict[str, Any]]) -> None:
    path = _users_path(auth)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = yaml.safe_dump({"users": users}, sort_keys=True)
    atomic_write_text(path, payload, mode=0o600)


def public_user(username: str, record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "username": username,
        "display_name": record.get("display_name", username),
        "role": record.get("role", "ra"),
        "projects": list(record.get("projects", [])),
        "disabled": bool(record.get("disabled", False)),
        "permissions": list(user_permissions(record)),
    }


def audit_event(auth: Dict[str, Any], event: str, **fields: Any) -> None:
    path = _audit_path(auth)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"timestamp": _iso(_now()), "event": event}
    record.update(fields)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    with file_lock(path.with_suffix(".lock")):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())


def authenticate(
    auth: Dict[str, Any], username: str, password: str
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Return ``(public_user, error)``. Never reveals whether a user exists."""

    username = str(username or "").strip()
    if not username or not password:
        return None, "Enter both username and password."

    path = _users_path(auth)
    if not path.exists():
        return None, "No user accounts are configured yet."

    lock_path = path.with_suffix(".lock")
    with file_lock(lock_path):
        users = load_users(auth)
        record = users.get(username)
        now = _now()

        # To avoid username enumeration, run a dummy hash even for unknown users.
        if record is None:
            verify_password(password, hash_password("dummy", iterations=1000))
            return None, "Invalid username or password."

        if record.get("disabled"):
            return None, "This account is disabled."

        locked_until = record.get("locked_until")
        if locked_until:
            try:
                if _now() < datetime.fromisoformat(locked_until):
                    return None, "Too many failed attempts. Try again later."
            except ValueError:
                pass

        if not verify_password(password, str(record.get("password_hash", ""))):
            failures = int(record.get("failed_attempts", 0)) + 1
            record["failed_attempts"] = failures
            if failures >= int(auth.get("max_failed_attempts", 5)):
                record["locked_until"] = _iso(
                    now + timedelta(minutes=int(auth.get("lockout_minutes", 15)))
                )
                record["failed_attempts"] = 0
            users[username] = record
            save_users(auth, users)
            audit_event(auth, "login_failed", username=username)
            return None, "Invalid username or password."

        record["failed_attempts"] = 0
        record["locked_until"] = None
        record["last_login_at"] = _iso(now)
        users[username] = record
        save_users(auth, users)

    audit_event(auth, "login_success", username=username)
    return public_user(username, record), ""


def create_user(
    auth: Dict[str, Any],
    username: str,
    password: str,
    role: str = "ra",
    projects: Optional[list[str]] = None,
    display_name: Optional[str] = None,
) -> Dict[str, Any]:
    username = str(username).strip()
    if not username or not username.replace("_", "").replace("-", "").isalnum():
        raise ValueError("Username may contain letters, digits, underscores and hyphens.")
    if role not in ("admin", "ra"):
        raise ValueError("Role must be 'admin' or 'ra'.")
    min_length = int(auth.get("min_password_length", 10))
    if len(password) < min_length:
        raise ValueError(f"Password must be at least {min_length} characters.")

    path = _users_path(auth)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_suffix(".lock")):
        users = load_users(auth)
        if username in users:
            raise ValueError(f"User already exists: {username}")
        users[username] = {
            "password_hash": hash_password(password),
            "role": role,
            "projects": list(projects or []),
            "display_name": display_name or username,
            "disabled": False,
            "failed_attempts": 0,
            "locked_until": None,
            "created_at": _iso(_now()),
        }
        save_users(auth, users)
    audit_event(auth, "user_created", username=username, role=role, projects=list(projects or []))
    return public_user(username, users[username])


def reset_password(auth: Dict[str, Any], username: str, password: str) -> None:
    min_length = int(auth.get("min_password_length", 10))
    if len(password) < min_length:
        raise ValueError(f"Password must be at least {min_length} characters.")
    path = _users_path(auth)
    with file_lock(path.with_suffix(".lock")):
        users = load_users(auth)
        if username not in users:
            raise KeyError(f"Unknown user: {username}")
        users[username]["password_hash"] = hash_password(password)
        users[username]["failed_attempts"] = 0
        users[username]["locked_until"] = None
        save_users(auth, users)
    audit_event(auth, "password_reset", username=username)


def set_display_name(auth: Dict[str, Any], username: str, display_name: str) -> None:
    """Update a user's cosmetic display name."""
    path = _users_path(auth)
    with file_lock(path.with_suffix(".lock")):
        users = load_users(auth)
        if username not in users:
            raise KeyError(f"Unknown user: {username}")
        users[username]["display_name"] = display_name.strip() or username
        save_users(auth, users)
    audit_event(auth, "user_display_name_updated", username=username, display_name=display_name)


def set_projects(
    auth: Dict[str, Any], username: str, projects: list[str]
) -> None:
    """Update the projects assigned to an existing user."""
    path = _users_path(auth)
    with file_lock(path.with_suffix(".lock")):
        users = load_users(auth)
        if username not in users:
            raise KeyError(f"Unknown user: {username}")
        users[username]["projects"] = list(dict.fromkeys(projects))
        save_users(auth, users)
    audit_event(auth, "user_projects_updated", username=username, projects=list(projects))


def set_disabled(auth: Dict[str, Any], username: str, disabled: bool) -> None:
    path = _users_path(auth)
    with file_lock(path.with_suffix(".lock")):
        users = load_users(auth)
        if username not in users:
            raise KeyError(f"Unknown user: {username}")
        users[username]["disabled"] = bool(disabled)
        save_users(auth, users)
    audit_event(auth, "user_disabled" if disabled else "user_enabled", username=username)


VALID_PERMISSIONS: Tuple[str, ...] = ("identity_confirm",)


def user_permissions(user: Optional[Dict[str, Any]]) -> Tuple[str, ...]:
    """Return recognized optional capabilities, ignoring malformed entries."""

    raw = (user or {}).get("permissions") or []
    if not isinstance(raw, (list, tuple, set)):
        return ()
    values = {str(item).strip() for item in raw}
    return tuple(permission for permission in VALID_PERMISSIONS if permission in values)


def set_permissions(
    auth: Dict[str, Any], username: str, permissions: list[str]
) -> None:
    """Replace an account's optional capabilities without changing its role."""

    normalized: list[str] = []
    for item in permissions:
        permission = str(item).strip()
        if not permission:
            continue
        if permission not in VALID_PERMISSIONS:
            raise ValueError(
                f"Unknown permission: {permission}. "
                "Valid permissions: " + ", ".join(VALID_PERMISSIONS) + "."
            )
        if permission not in normalized:
            normalized.append(permission)

    path = _users_path(auth)
    with file_lock(path.with_suffix(".lock")):
        users = load_users(auth)
        if username not in users:
            raise KeyError(f"Unknown user: {username}")
        users[username]["permissions"] = normalized
        save_users(auth, users)
    audit_event(
        auth, "user_permissions_updated", username=username, permissions=normalized
    )


def init_admin(
    auth: Dict[str, Any],
    username: str = "admin",
    password: Optional[str] = None,
    projects: Optional[list[str]] = None,
) -> str:
    password = password or secrets.token_urlsafe(18)
    create_user(
        auth,
        username=username,
        password=password,
        role="admin",
        projects=list(projects or []),
        display_name="Administrator",
    )
    return password


# ---------------------------------------------------------------------------
# Streamlit UI helpers
# ---------------------------------------------------------------------------


def _session_timeout_seconds(auth: Dict[str, Any]) -> int:
    return int(float(auth.get("session_hours", 8)) * 3600)


def current_user() -> Optional[Dict[str, Any]]:
    import streamlit as st

    user = st.session_state.get("auth_user")
    expires = st.session_state.get("auth_expires_at")
    if not user:
        return None
    if expires and time.time() > float(expires):
        logout()
        return None
    return user


def logout() -> None:
    import streamlit as st

    user = st.session_state.get("auth_user")
    st.session_state.pop("auth_user", None)
    st.session_state.pop("auth_expires_at", None)
    st.session_state.pop("active_project", None)
    if user:
        try:
            audit_event(st.session_state.get("auth_settings", {}), "logout", username=user["username"])
        except Exception:
            pass


def login_session(
    user: Dict[str, Any], auth: Dict[str, Any], project_id: Optional[str] = None
) -> None:
    import streamlit as st

    st.session_state["auth_user"] = user
    st.session_state["auth_settings"] = auth
    st.session_state["auth_expires_at"] = time.time() + _session_timeout_seconds(auth)
    if project_id:
        st.session_state["active_project"] = project_id
    else:
        st.session_state.pop("active_project", None)



def _inject_password_manager_hints() -> None:
    """Give the login inputs stable names for browser password managers.

    Streamlit renders its form as divs, so browsers often do not recognize the
    credential fields. This same-origin hint only adds attributes; it does not
    handle or store the password itself.
    """
    import streamlit as st

    st.components.v1.html(
        """
        <script>
        try {
          const doc = window.parent.document;
          const u = doc.querySelector('input[aria-label="Username"]');
          const p = doc.querySelector('input[aria-label="Password"]');
          if (u) {
            u.setAttribute('name', 'username');
            u.setAttribute('autocomplete', 'username');
            u.setAttribute('autocapitalize', 'none');
            u.setAttribute('spellcheck', 'false');
          }
          if (p) {
            p.setAttribute('name', 'password');
            p.setAttribute('autocomplete', 'current-password');
            p.setAttribute('autocapitalize', 'none');
            p.setAttribute('spellcheck', 'false');
          }
        } catch (e) { console.debug('password-manager hint skipped', e); }
        </script>
        """,
        height=0,
    )


def render_login(auth: Dict[str, Any], project_labels: Optional[Dict[str, str]] = None) -> None:
    import streamlit as st

    st.markdown("## 🧠 NeuConn")
    st.caption("Sign in to continue")

    users_path = _users_path(auth)
    if not users_path.exists() or not load_users(auth):
        st.error("No user accounts are configured yet.")
        repo_root = Path(__file__).resolve().parents[2]
        st.code(
            f"cd {repo_root}\n"
            "python script/neuconn_users.py init --username admin",
            language="bash",
        )
        st.caption(f"User file: `{users_path}`")
        st.stop()

    project_ids = list((project_labels or {}).keys())
    if not project_ids:
        st.error("No projects are configured. Ask an administrator to check projects.yaml.")
        st.stop()

    def _project_label(project_id: str) -> str:
        return (project_labels or {}).get(project_id, project_id)

    with st.form("neuconn_login", clear_on_submit=False):
        selected_project = st.selectbox(
            "Project",
            project_ids,
            format_func=_project_label,
            index=None,
            placeholder="Select a project…",
            help="You must choose a project. Only projects assigned to your account are accepted.",
        )
        username = st.text_input("Username", autocomplete="username")
        password = st.text_input("Password", type="password", autocomplete="current-password")
        st.caption(ui_help.inline_guidance("admin.sign_in"))
        submitted = st.form_submit_button(
            "Sign in",
            type="primary",
            use_container_width=True,
            help=ui_help.resolve_tooltip("admin.sign_in"),
        )

    _inject_password_manager_hints()

    if submitted:
        if not selected_project:
            st.error("Choose a project before signing in.")
        else:
            user, error = authenticate(auth, username, password)
            if user:
                if not can_access_project(user, selected_project):
                    st.error("Your account does not have access to that project.")
                else:
                    login_session(user, auth, project_id=selected_project)
                    st.rerun()
            else:
                st.error(error or "Sign-in failed.")

    if project_labels:
        st.caption("Available projects: " + ", ".join(sorted(project_labels.values())))
    st.stop()


def require_login(auth: Dict[str, Any], project_labels: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    user = current_user()
    if not user:
        render_login(auth, project_labels)
        raise RuntimeError("unreachable")
    return user


def can_access_project(user: Optional[Dict[str, Any]], project_id: str) -> bool:
    if not user:
        return False
    if user.get("role") == "admin":
        return True
    return project_id in user.get("projects", [])


def is_admin(user: Optional[Dict[str, Any]]) -> bool:
    return bool(user and user.get("role") == "admin")


def can_confirm_identity(user: Optional[Dict[str, Any]]) -> bool:
    """Whether this enabled account may confirm a strong identity conflict.

    Administrators always may. Other recognized ingest roles need the explicit
    ``identity_confirm`` capability; it grants no other administrator privilege.
    """

    if not user or user.get("disabled"):
        return False
    role = str(user.get("role") or "").strip()
    if role == "admin":
        return True
    return role == "ra" and "identity_confirm" in user_permissions(user)


def require_admin(user: Optional[Dict[str, Any]]) -> None:
    if not is_admin(user):
        raise PermissionError("Administrator access required.")


def render_logout_button(auth: Dict[str, Any]) -> None:
    import streamlit as st

    user = current_user()
    if not user:
        return
    st.sidebar.caption(
        f"Signed in as **{user['display_name']}** "
        f"(`{user['username']}`, {user['role']})"
    )
    st.sidebar.caption(ui_help.inline_guidance("admin.sign_out"))
    if st.sidebar.button(
        "Sign out",
        use_container_width=True,
        help=ui_help.resolve_tooltip("admin.sign_out"),
    ):
        logout()
        st.rerun()
