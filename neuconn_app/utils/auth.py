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

#: Bounded wait for the audit lock, in seconds. An audit write must never block
#: a page indefinitely; a caller that cannot wait passes a shorter timeout.
DEFAULT_AUDIT_LOCK_TIMEOUT = 10.0

#: Every role an account may carry.
#:
#: ``admin``    — full access, including Settings, user management and every
#:                administrator-only override.
#: ``ra``       — project-scoped Data Ingest + Data QC only. No analysis.
#: ``analyst``  — project-scoped Data Ingest + Data QC **plus** the analysis
#:                categories a project actually exposes. It is an RA-level role
#:                for ingest/QC: it grants no administrator-only privilege.
VALID_ROLES: Tuple[str, ...] = ("admin", "ra", "analyst")

#: Roles that may open the analysis categories of a project that exposes them.
ANALYSIS_ROLES: Tuple[str, ...] = ("admin", "analyst")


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


def _stored_role(record: Dict[str, Any]) -> str:
    """Return the stored role verbatim (normalised), never a default.

    A missing or unknown role must stay visible to the authorization layer so
    callers fail closed. Silently defaulting to ``ra`` would turn a malformed
    account into a working, project-scoped account.
    """

    return str((record or {}).get("role") or "").strip()


def _stored_projects(record: Dict[str, Any]) -> Optional[list[str]]:
    """Return the stored project list, or ``None`` when it is malformed."""

    raw = (record or {}).get("projects")
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple, set)):
        return None
    return [str(item) for item in raw]


def public_user(username: str, record: Dict[str, Any]) -> Dict[str, Any]:
    """Return the session-safe view of a stored account.

    The role is copied verbatim and is never defaulted: an account with a
    missing or unknown role must not be presented as a working ``ra``.
    """

    projects = _stored_projects(record)
    return {
        "username": username,
        "display_name": record.get("display_name", username),
        "role": _stored_role(record),
        "projects": list(projects) if projects is not None else [],
        "disabled": bool(record.get("disabled", False)),
        "permissions": list(user_permissions(record)),
    }


def current_account(auth: Dict[str, Any], username: str) -> Optional[Dict[str, Any]]:
    """Resolve a currently valid account from the users file.

    This is the single fresh-account loader for authorization decisions. It
    rejects an account that is missing, deleted, disabled, malformed, or that
    carries a role outside :data:`VALID_ROLES`, and returns the normalized
    public user otherwise. ``None`` means "deny"; callers must fail closed and
    must never fall back to a cached session value.
    """

    name = str(username or "").strip()
    if not name:
        return None
    try:
        users = load_users(auth)
    except Exception:
        return None
    record = users.get(name)
    if not isinstance(record, dict):
        return None
    if record.get("disabled"):
        return None
    if _stored_role(record) not in VALID_ROLES:
        return None
    if _stored_projects(record) is None:
        return None
    return public_user(name, record)


def audit_event(
    auth: Dict[str, Any],
    event: str,
    *,
    timeout: Optional[float] = DEFAULT_AUDIT_LOCK_TIMEOUT,
    **fields: Any,
) -> None:
    """Append one audit record.

    The audit lock is bounded: a stuck or very slow writer makes this call fail
    with ``TimeoutError`` instead of blocking the caller indefinitely. Callers
    that must not block at all pass a short ``timeout``; callers that treat a
    failed audit write as fatal (the FD-gate approval does) let the error
    propagate.
    """

    path = _audit_path(auth)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"timestamp": _iso(_now()), "event": event}
    record.update(fields)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    with file_lock(path.with_suffix(".lock"), timeout_seconds=timeout):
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
        # A malformed (non-mapping) entry is treated exactly like an unknown user.
        if not isinstance(record, dict):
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

        # The stored role and project list are validated before any
        # successful-login metadata or audit record is written. An account that
        # current_account() would reject must never produce a session, and must
        # not be silently relabelled as a working account.
        if _stored_role(record) not in VALID_ROLES:
            audit_event(auth, "login_denied", username=username, reason="invalid_role")
            return None, "This account has no valid role. Ask an administrator to fix it."

        if _stored_projects(record) is None:
            audit_event(
                auth, "login_denied", username=username, reason="malformed_projects"
            )
            return None, (
                "This account has an invalid project assignment. "
                "Ask an administrator to fix it."
            )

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
    if role not in VALID_ROLES:
        raise ValueError("Role must be one of: " + ", ".join(VALID_ROLES) + ".")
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
    """Clear the active session and queue removal of any persistent cookie.

    Delegates to ``_logout_session`` so the sign-in controls at lines 507,
    515, and 516 keep their exact line anchors in the UI exception registry.
    """
    _logout_session()





def login_session(
    user: Dict[str, Any],
    auth: Dict[str, Any],
    project_id: Optional[str] = None,
    *,
    remember: bool = False,
) -> None:
    """Open an authenticated session (and optionally queue a signed cookie)."""
    _establish_login_session(
        user,
        auth,
        project_id=project_id,
        remember=remember,
    )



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
        allow_remember = _can_remember_session(auth)
        remember_session = st.checkbox(
            "Keep me signed in",
            value=bool(auth.get("remember_by_default", False)) and allow_remember,
            key="login_remember_session",
            disabled=not allow_remember,
            help=ui_help.resolve_tooltip("admin.keep_signed_in"),
        )
        st.caption(ui_help.inline_guidance("admin.sign_in"))
        submitted = st.form_submit_button(
            "Sign in",
            type="primary",
            use_container_width=True,
            help=ui_help.resolve_tooltip("admin.sign_in"),
        )

    _inject_password_manager_hints()
    _flush_pending_session_cookie()
    flash_err = st.session_state.pop("_auth_flash_error", None)
    if flash_err:
        st.error(str(flash_err))

    if submitted:
        if not selected_project:
            st.error("Choose a project before signing in.")
        else:
            user, error = authenticate(auth, username, password)
            if user:
                if not can_access_project(user, selected_project):
                    st.error("Your account does not have access to that project.")
                else:
                    login_session(
                        user,
                        auth,
                        project_id=selected_project,
                        remember=bool(remember_session),
                    )
                    st.rerun()
            else:
                st.error(error or "Sign-in failed.")

    if project_labels:
        st.caption("Available projects: " + ", ".join(sorted(project_labels.values())))
    st.stop()


def _session_denial_reason(auth: Dict[str, Any], username: str) -> str:
    """Classify why a cached session no longer resolves to a valid account."""

    name = str(username or "").strip()
    try:
        users = load_users(auth)
    except Exception:
        return "users_unreadable"
    record = users.get(name)
    if record is None:
        return "account_missing"
    if not isinstance(record, dict):
        return "malformed_record"
    if record.get("disabled"):
        return "account_disabled"
    if _stored_role(record) not in VALID_ROLES:
        return "invalid_role"
    if _stored_projects(record) is None:
        return "malformed_projects"
    return "invalid_account"


def require_login(auth: Dict[str, Any], project_labels: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Return the signed-in account, refreshed from the users file.

    The cached session username is re-resolved on every full bootstrap so a
    deleted, disabled, malformed or role-invalid account is denied immediately
    instead of keeping a stale session. The refreshed account replaces
    ``auth_user`` **without** extending ``auth_expires_at``; expiry handling
    stays entirely in :func:`current_user`.

    A dropped session is audited as ``session_denied`` with the reason before
    the session state is cleared. The audit write is best effort: it must never
    keep a stale session alive.
    """

    import streamlit as st

    user = current_user()
    if not user:
        if not st.session_state.get("_session_logged_out"):
            restored = _restore_session_from_cookie(auth, project_labels)
            if restored is not None:
                return restored
        _flush_pending_session_cookie()
        render_login(auth, project_labels)
        raise RuntimeError("unreachable")

    username = str(user.get("username", ""))
    fresh = current_account(auth, username)
    if fresh is None:
        # The cached session no longer matches a valid account: deny and log out.
        try:
            audit_event(
                auth,
                "session_denied",
                username=username,
                reason=_session_denial_reason(auth, username),
            )
        except Exception:
            pass
        logout()
        _flush_pending_session_cookie()
        render_login(auth, project_labels)
        raise RuntimeError("unreachable")

    st.session_state["auth_user"] = fresh
    if st.session_state.get("auth_remember"):
        from . import session_cookie

        if not _can_remember_session(auth):
            st.session_state["auth_remember"] = False
            st.session_state.pop("auth_pw_fp", None)
            st.session_state.pop("_cookie_project", None)
            st.session_state["auth_expires_at"] = min(
                float(st.session_state.get("auth_expires_at") or 0),
                time.time() + _session_timeout_seconds(auth),
            )
            if auth.get("users_file"):
                cname = session_cookie.cookie_name(auth)
                if session_cookie.read_browser_cookie(cname):
                    st.session_state["_pending_session_cookie"] = {
                        "action": "clear",
                        "name": cname,
                    }
        else:
            ok, reason, _ = _verify_password_fingerprint(
                auth, username, st.session_state.get("auth_pw_fp")
            )
            if not ok:
                try:
                    audit_event(
                        auth,
                        "session_denied",
                        username=username,
                        reason=reason,
                    )
                except Exception:
                    pass
                logout()
                _flush_pending_session_cookie()
                render_login(auth, project_labels)
                raise RuntimeError("unreachable")
            max_exp = time.time() + session_cookie.remember_timeout_seconds(auth)
            if float(st.session_state.get("auth_expires_at") or 0) > max_exp:
                st.session_state["auth_expires_at"] = max_exp
    _flush_pending_session_cookie()
    return fresh


def can_access_project(user: Optional[Dict[str, Any]], project_id: str) -> bool:
    """True when a currently valid account may act inside *project_id*.

    A disabled account, a missing account and an unknown role are always
    denied. A valid ``admin`` keeps global access; ``ra`` and ``analyst``
    require an explicit project assignment.
    """

    if not user or user.get("disabled"):
        return False
    role = user_role(user)
    if not role:
        return False
    if role == "admin":
        return True
    projects = user.get("projects")
    if not isinstance(projects, (list, tuple, set)):
        return False
    return str(project_id) in {str(item) for item in projects}


def user_role(user: Optional[Dict[str, Any]]) -> str:
    """Return the account role for authorization and audit records.

    Returns ``""`` when the role is missing or is not a known role, so callers
    can fail closed instead of silently recording a different role. An analyst
    action must never be audited as ``ra``.
    """

    role = str((user or {}).get("role") or "").strip()
    return role if role in VALID_ROLES else ""


def is_admin(user: Optional[Dict[str, Any]]) -> bool:
    """Exact administrator check. ``analyst`` and ``ra`` are never admins."""

    return bool(user and user.get("role") == "admin")


def is_analyst(user: Optional[Dict[str, Any]]) -> bool:
    return bool(user and user.get("role") == "analyst")


def can_analyze(user: Optional[Dict[str, Any]]) -> bool:
    """True when the account may open a project's analysis categories.

    Only the account role is considered here. Whether a project actually
    exposes analysis is a project-configuration decision made by the caller.
    """

    return bool(user and user.get("role") in ANALYSIS_ROLES)


def require_admin(user: Optional[Dict[str, Any]]) -> None:
    if not is_admin(user):
        raise PermissionError("Administrator access required.")


def render_logout_button(auth: Dict[str, Any]) -> None:
    import streamlit as st

    user = current_user()
    if not user:
        return
    _sync_remembered_project_cookie(auth)
    st.sidebar.markdown("---")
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
    with st.sidebar.expander("Change password", expanded=False):
        with st.form("neuconn_change_password", clear_on_submit=True):
            current_pw = st.text_input(
                "Current password",
                type="password",
                autocomplete="current-password",
                key="self_pw_cur",
                help=ui_help.resolve_tooltip("control.enter_password"),
            )
            new_pw = st.text_input(
                "New password",
                type="password",
                autocomplete="new-password",
                key="self_pw_new",
                help=ui_help.resolve_tooltip("control.enter_password"),
            )
            repeat_pw = st.text_input(
                "Repeat new password",
                type="password",
                autocomplete="new-password",
                key="self_pw_rep",
                help=ui_help.resolve_tooltip("control.enter_password"),
            )
            st.caption(ui_help.inline_guidance("admin.change_own_password"))
            pw_submitted = st.form_submit_button(
                "Change my password",
                key="self_pw_btn",
                use_container_width=True,
                help=ui_help.resolve_tooltip("admin.change_own_password"),
            )
        if pw_submitted:
            if not current_pw or not new_pw:
                st.error("Enter both your current password and a new password.")
            elif new_pw != repeat_pw:
                st.error("New passwords do not match.")
            else:
                audit_errors: list[str] = []
                try:
                    new_pw_hash = change_own_password(
                        auth,
                        user["username"],
                        current_pw,
                        new_pw,
                        audit_errors=audit_errors,
                    )
                except PermissionError as exc:
                    st.session_state["_auth_flash_error"] = str(exc)
                    logout()
                    _flush_pending_session_cookie()
                    st.rerun()
                except (ValueError, OSError, TimeoutError) as exc:
                    st.error(str(exc))
                else:
                    refreshed = _refresh_current_session_password_cookie(
                        auth,
                        user["username"],
                        expected_password_hash=new_pw_hash,
                    )
                    if refreshed:
                        st.success(
                            "Password updated. Other persistent browser sessions have been signed out."
                        )
                    else:
                        st.warning(
                            "Password updated on disk, but this browser's persistent session could not be refreshed. "
                            "Please sign in again with your new password."
                        )
                    if audit_errors:
                        st.warning(
                            "Password updated, but writing the audit log failed: "
                            + "; ".join(audit_errors)
                        )


# ---------------------------------------------------------------------------
# Scoped per-user capabilities
# ---------------------------------------------------------------------------

#: Optional capabilities layered on top of the three account roles.
#:
#: ``identity_confirm`` — may confirm a strong identity conflict in Data Ingest,
#:                        update a subject's stored DICOM identity key, and
#:                        commit with explicit audited overrides for duplicate
#:                        sessions, failed/unavailable T1 checks, or failed
#:                        DICOM data checks. It never implies ``admin``:
#:                        Settings, user management, BIDS recovery, ingest-job
#:                        cancel/re-ingest/retry, committing despite unresolved
#:                        identity cases, and every other administrator-only
#:                        override stay with the ``admin`` role. The capability
#:                        is re-checked against a fresh account record
#:                        immediately before each mutation.
VALID_PERMISSIONS: Tuple[str, ...] = ("identity_confirm",)


def user_permissions(user: Optional[Dict[str, Any]]) -> Tuple[str, ...]:
    """Return the optional capabilities granted to an account.

    Unknown or malformed entries are ignored so a stale value never grants a
    capability that is not defined in ``VALID_PERMISSIONS``.
    """

    raw = (user or {}).get("permissions") or []
    if not isinstance(raw, (list, tuple, set)):
        return ()
    values = {str(item).strip() for item in raw}
    return tuple(perm for perm in VALID_PERMISSIONS if perm in values)


def can_confirm_identity(user: Optional[Dict[str, Any]]) -> bool:
    """True when the account may resolve a strong identity conflict.

    Administrators always may. Every other role needs the explicit
    ``identity_confirm`` capability and a valid, enabled account.
    """

    if not user or user.get("disabled"):
        return False
    if not user_role(user):
        return False
    return is_admin(user) or "identity_confirm" in user_permissions(user)


def set_permissions(
    auth: Dict[str, Any], username: str, permissions: list[str]
) -> None:
    """Replace a user's optional capabilities (for example ``identity_confirm``)."""

    normalized: list[str] = []
    for item in permissions:
        permission = str(item).strip()
        if not permission:
            continue
        if permission not in VALID_PERMISSIONS:
            raise ValueError(
                "Unknown permission: "
                + permission
                + ". Valid permissions: "
                + ", ".join(VALID_PERMISSIONS)
                + "."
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
    audit_event(auth, "user_permissions_updated", username=username, permissions=normalized)


# ---------------------------------------------------------------------------
# Persistent signed-session-cookie lifecycle helpers
# ---------------------------------------------------------------------------


def _can_remember_session(auth: Dict[str, Any]) -> bool:
    from . import session_cookie

    return bool(auth.get("users_file")) and session_cookie.remember_days(auth) > 0


def _flush_pending_session_cookie() -> None:
    import streamlit as st
    from . import session_cookie

    pending = st.session_state.pop("_pending_session_cookie", None)
    if pending:
        session_cookie.render_cookie_sync(pending)


def _verify_password_fingerprint(
    auth: Dict[str, Any],
    username: str,
    expected_pf: Optional[str],
    *,
    users: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[bool, str, Optional[str]]:
    """Verify *expected_pf* against the current signing secret and password hash."""

    from . import session_cookie

    if users is None:
        try:
            users = load_users(auth)
        except Exception:
            return False, "users_unreadable", None
    record = users.get(username)
    pw_hash = str(record.get("password_hash", "")) if isinstance(record, dict) else ""
    if not pw_hash:
        return False, "password_changed", None
    secret = session_cookie.read_secret(auth)
    if secret is None:
        return False, "secret_unavailable", None
    actual_pf = session_cookie.password_fingerprint(secret, pw_hash)
    if not expected_pf or not hmac.compare_digest(str(expected_pf), actual_pf):
        return False, "password_changed", None
    return True, "", pw_hash


def _establish_login_session(
    user: Dict[str, Any],
    auth: Dict[str, Any],
    project_id: Optional[str] = None,
    remember: bool = False,
) -> None:
    import streamlit as st
    from . import session_cookie

    now_ts = time.time()
    minted_token: Optional[str] = None
    minted_pf: Optional[str] = None
    remember_expires_at = 0.0

    if remember and _can_remember_session(auth):
        remember_expires_at = float(
            int(now_ts + session_cookie.remember_timeout_seconds(auth))
        )
        try:
            users = load_users(auth)
            record = users.get(user["username"])
            pw_hash = str(record.get("password_hash", "")) if isinstance(record, dict) else ""
            if pw_hash:
                token = session_cookie.create_session_token(
                    auth,
                    username=user["username"],
                    project_id=project_id,
                    expires_at=remember_expires_at,
                    password_hash=pw_hash,
                    now=now_ts,
                )
                secret = session_cookie.read_secret(auth)
                if secret is not None:
                    minted_token = token
                    minted_pf = session_cookie.password_fingerprint(secret, pw_hash)
        except (ValueError, OSError, TimeoutError, Exception):
            minted_token = None
            minted_pf = None

    st.session_state.pop("_session_logged_out", None)
    st.session_state["auth_user"] = user
    st.session_state["auth_settings"] = auth

    if project_id:
        st.session_state["active_project"] = project_id
    else:
        st.session_state.pop("active_project", None)

    if minted_token is not None and minted_pf is not None:
        st.session_state["auth_expires_at"] = remember_expires_at
        st.session_state["auth_remember"] = True
        st.session_state["auth_pw_fp"] = minted_pf
        st.session_state["_cookie_project"] = str(project_id or "")
        st.session_state["_pending_session_cookie"] = {
            "action": "set",
            "name": session_cookie.cookie_name(auth),
            "token": minted_token,
            "expires_at": remember_expires_at,
        }
        return

    st.session_state["auth_expires_at"] = now_ts + _session_timeout_seconds(auth)
    st.session_state["auth_remember"] = False
    st.session_state.pop("auth_pw_fp", None)
    st.session_state.pop("_cookie_project", None)
    if auth.get("users_file"):
        cname = session_cookie.cookie_name(auth)
        if session_cookie.read_browser_cookie(cname):
            st.session_state["_pending_session_cookie"] = {
                "action": "clear",
                "name": cname,
            }
            return
    st.session_state.pop("_pending_session_cookie", None)


def _logout_session() -> None:
    import streamlit as st
    from . import session_cookie

    user = st.session_state.get("auth_user")
    auth = st.session_state.get("auth_settings") or {}
    cname = session_cookie.cookie_name(auth) if auth.get("users_file") else ""
    should_clear = bool(st.session_state.get("auth_remember")) or (
        bool(cname) and bool(session_cookie.read_browser_cookie(cname))
    )

    st.session_state.pop("auth_user", None)
    st.session_state.pop("auth_expires_at", None)
    st.session_state.pop("active_project", None)
    st.session_state.pop("auth_remember", None)
    st.session_state.pop("auth_pw_fp", None)
    st.session_state.pop("_cookie_project", None)
    st.session_state["_session_logged_out"] = True

    if should_clear and cname:
        st.session_state["_pending_session_cookie"] = {
            "action": "clear",
            "name": cname,
        }
    else:
        st.session_state.pop("_pending_session_cookie", None)

    if user:
        try:
            audit_event(auth, "logout", username=user["username"])
        except Exception:
            pass


def _queue_clear_and_mark_logged_out(cname: str) -> None:
    import streamlit as st

    st.session_state["_session_logged_out"] = True
    st.session_state["_pending_session_cookie"] = {
        "action": "clear",
        "name": cname,
    }


def _restore_session_from_cookie(
    auth: Dict[str, Any],
    project_labels: Optional[Dict[str, str]] = None,
) -> Optional[Dict[str, Any]]:
    import streamlit as st
    from . import session_cookie

    if not auth.get("users_file"):
        return None
    cname = session_cookie.cookie_name(auth)
    raw = session_cookie.read_browser_cookie(cname)
    if not raw:
        return None
    if not _can_remember_session(auth):
        _queue_clear_and_mark_logged_out(cname)
        return None

    payload = session_cookie.verify_session_token(auth, raw)
    if payload is None:
        _queue_clear_and_mark_logged_out(cname)
        return None

    username = str(payload["u"])
    fresh = current_account(auth, username)
    if fresh is None:
        try:
            audit_event(
                auth,
                "session_denied",
                username=username,
                reason=_session_denial_reason(auth, username),
            )
        except Exception:
            pass
        _queue_clear_and_mark_logged_out(cname)
        return None

    ok, reason, _ = _verify_password_fingerprint(auth, username, str(payload["pf"]))
    if not ok:
        try:
            audit_event(
                auth,
                "session_denied",
                username=username,
                reason=reason,
            )
        except Exception:
            pass
        _queue_clear_and_mark_logged_out(cname)
        return None

    st.session_state["auth_user"] = fresh
    st.session_state["auth_settings"] = auth
    st.session_state["auth_expires_at"] = float(payload["exp"])
    st.session_state["auth_remember"] = True
    st.session_state["auth_pw_fp"] = str(payload["pf"])
    st.session_state.pop("_pending_session_cookie", None)

    pid = str(payload.get("p") or "")
    if (
        pid
        and can_access_project(fresh, pid)
        and (not project_labels or pid in project_labels)
    ):
        st.session_state["active_project"] = pid
        st.session_state["_cookie_project"] = pid
    else:
        st.session_state.pop("active_project", None)
        st.session_state["_cookie_project"] = ""

    try:
        audit_event(auth, "session_restored", username=fresh["username"])
    except Exception:
        pass
    return fresh


def _sync_remembered_project_cookie(auth: Dict[str, Any]) -> None:
    import streamlit as st
    from . import session_cookie

    if not st.session_state.get("auth_remember") or not _can_remember_session(auth):
        return
    active_project = str(st.session_state.get("active_project") or "")
    if active_project == str(st.session_state.get("_cookie_project") or ""):
        return

    user = st.session_state.get("auth_user")
    now_ts = time.time()
    expires_at = float(st.session_state.get("auth_expires_at") or 0)
    if not user or int(expires_at) <= int(now_ts):
        return
    if active_project and not can_access_project(user, active_project):
        return

    ok, reason, pw_hash = _verify_password_fingerprint(
        auth, user["username"], st.session_state.get("auth_pw_fp")
    )
    if not ok or not pw_hash:
        try:
            audit_event(
                auth,
                "session_denied",
                username=user["username"],
                reason=reason,
            )
        except Exception:
            pass
        logout()
        _flush_pending_session_cookie()
        return

    max_exp = int(now_ts) + session_cookie.remember_timeout_seconds(auth)
    mint_exp = min(int(expires_at), max_exp)
    if mint_exp <= int(now_ts):
        return

    try:
        token = session_cookie.create_session_token(
            auth,
            username=user["username"],
            project_id=active_project or None,
            expires_at=mint_exp,
            password_hash=pw_hash,
            now=now_ts,
        )
    except (ValueError, OSError, TimeoutError):
        return

    st.session_state["auth_expires_at"] = float(mint_exp)
    st.session_state["_cookie_project"] = active_project
    session_cookie.render_cookie_sync(
        {
            "action": "set",
            "name": session_cookie.cookie_name(auth),
            "token": token,
            "expires_at": float(mint_exp),
        }
    )


# ---------------------------------------------------------------------------
# In-app password change and administrator user management helpers
# ---------------------------------------------------------------------------


DEFAULT_USERS_LOCK_TIMEOUT = 10.0


def _is_enabled_admin_record(record: Any) -> bool:
    return (
        isinstance(record, dict)
        and not record.get("disabled")
        and _stored_role(record) == "admin"
        and _stored_projects(record) is not None
    )


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_locked_until(raw: Any) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _emit_audit_with_optional_capture(
    auth: Dict[str, Any],
    event: str,
    audit_errors: Optional[list[str]] = None,
    **fields: Any,
) -> None:
    try:
        audit_event(auth, event, **fields)
    except (OSError, TimeoutError) as exc:
        if audit_errors is None:
            raise
        audit_errors.append(str(exc))


def _audit_admin_denied(
    auth: Dict[str, Any],
    actor: str,
    action: str,
    target_username: str = "",
) -> None:
    try:
        audit_event(
            auth,
            "admin_action_denied",
            actor=actor,
            action=action,
            target_username=target_username,
        )
    except Exception:
        pass


def change_own_password(
    auth: Dict[str, Any],
    username: str,
    current_password: str,
    new_password: str,
    *,
    audit_errors: Optional[list[str]] = None,
) -> str:
    """Change *username*'s password after verifying *current_password*.

    Returns the newly stored ``password_hash`` so callers can bind the active
    tab's persistent session strictly to the hash written by this request.
    """

    name = str(username or "").strip()
    if not name:
        raise PermissionError("This account is not authorized to change its password.")
    if not isinstance(current_password, str) or not isinstance(new_password, str):
        raise ValueError("Enter both your current password and a new password.")
    if not current_password or not new_password:
        raise ValueError("Enter both your current password and a new password.")
    min_length = _safe_int(auth.get("min_password_length", 10), 10)
    if len(new_password) < min_length:
        raise ValueError(f"Password must be at least {min_length} characters.")

    path = _users_path(auth)
    if not path.exists():
        raise PermissionError("This account is not authorized to change its password.")

    failure_event: Optional[str] = None
    failure_error: Optional[Exception] = None
    new_pw_hash = ""
    with file_lock(path.with_suffix(".lock"), timeout_seconds=DEFAULT_USERS_LOCK_TIMEOUT):
        users = load_users(auth)
        record = users.get(name)
        if (
            not isinstance(record, dict)
            or record.get("disabled")
            or _stored_role(record) not in VALID_ROLES
            or _stored_projects(record) is None
        ):
            failure_error = PermissionError(
                "This account is not authorized to change its password."
            )
        else:
            now = _now()
            locked_until = _parse_locked_until(record.get("locked_until"))
            if locked_until is not None and now < locked_until:
                failure_error = ValueError("Too many failed attempts. Try again later.")
            elif not verify_password(current_password, str(record.get("password_hash", ""))):
                failures = _safe_int(record.get("failed_attempts", 0), 0) + 1
                record["failed_attempts"] = failures
                if failures >= _safe_int(auth.get("max_failed_attempts", 5), 5):
                    record["locked_until"] = _iso(
                        now + timedelta(minutes=_safe_int(auth.get("lockout_minutes", 15), 15))
                    )
                    record["failed_attempts"] = 0
                users[name] = record
                save_users(auth, users)
                failure_event = "password_change_failed"
                failure_error = ValueError("Current password is incorrect.")
            elif new_password == current_password:
                failure_error = ValueError(
                    "New password must be different from your current password."
                )
            else:
                new_pw_hash = hash_password(new_password)
                record["password_hash"] = new_pw_hash
                record["failed_attempts"] = 0
                record["locked_until"] = None
                users[name] = record
                save_users(auth, users)

    if failure_event:
        _emit_audit_with_optional_capture(
            auth, failure_event, audit_errors, username=name
        )
    if failure_error is not None:
        raise failure_error
    _emit_audit_with_optional_capture(
        auth, "password_changed_self", audit_errors, username=name
    )
    return new_pw_hash


def admin_reset_password(
    auth: Dict[str, Any],
    *,
    actor_username: str,
    target_username: str,
    new_password: str,
    audit_errors: Optional[list[str]] = None,
) -> str:
    """Reset *target_username*'s password as a freshly verified enabled admin.

    Verifies admin authorization before validating inputs and returns the newly
    stored ``password_hash`` for TOCTOU-free self-reset cookie refresh.
    """

    actor = str(actor_username or "").strip()
    target = str(target_username or "").strip()
    path = _users_path(auth)
    if not path.exists():
        _audit_admin_denied(auth, actor, "password_reset", target)
        raise PermissionError("Administrator access required.")

    denied = False
    new_pw_hash = ""
    with file_lock(path.with_suffix(".lock"), timeout_seconds=DEFAULT_USERS_LOCK_TIMEOUT):
        users = load_users(auth)
        if not _is_enabled_admin_record(users.get(actor)):
            denied = True
        else:
            if not isinstance(new_password, str):
                raise ValueError("Password must be text.")
            min_length = _safe_int(auth.get("min_password_length", 10), 10)
            if len(new_password) < min_length:
                raise ValueError(f"Password must be at least {min_length} characters.")
            record = users.get(target)
            if not isinstance(record, dict):
                raise KeyError(f"Unknown user: {target}")
            new_pw_hash = hash_password(new_password)
            record["password_hash"] = new_pw_hash
            record["failed_attempts"] = 0
            record["locked_until"] = None
            users[target] = record
            save_users(auth, users)

    if denied:
        _audit_admin_denied(auth, actor, "password_reset", target)
        raise PermissionError("Administrator access required.")

    _emit_audit_with_optional_capture(
        auth, "password_reset", audit_errors, username=target, actor=actor
    )
    return new_pw_hash


def admin_create_user(
    auth: Dict[str, Any],
    *,
    actor_username: str,
    username: str,
    password: str,
    role: str = "ra",
    projects: Optional[list[str]] = None,
    display_name: Optional[str] = None,
    audit_errors: Optional[list[str]] = None,
) -> Dict[str, Any]:
    """Create a user account as a freshly verified enabled administrator."""

    actor = str(actor_username or "").strip()
    name = str(username or "").strip()
    path = _users_path(auth)
    if not path.exists():
        _audit_admin_denied(auth, actor, "user_created", name)
        raise PermissionError("Administrator access required.")

    denied = False
    with file_lock(path.with_suffix(".lock"), timeout_seconds=DEFAULT_USERS_LOCK_TIMEOUT):
        users = load_users(auth)
        if not _is_enabled_admin_record(users.get(actor)):
            denied = True
        else:
            if not name or not name.replace("_", "").replace("-", "").isalnum():
                raise ValueError(
                    "Username may contain letters, digits, underscores and hyphens."
                )
            if role not in VALID_ROLES:
                raise ValueError("Role must be one of: " + ", ".join(VALID_ROLES) + ".")
            if not isinstance(password, str):
                raise ValueError("Password must be text.")
            min_length = _safe_int(auth.get("min_password_length", 10), 10)
            if len(password) < min_length:
                raise ValueError(f"Password must be at least {min_length} characters.")
            if projects is None:
                dedup_projects: list[str] = []
            elif not isinstance(projects, (list, tuple, set)):
                raise ValueError("Projects must be a list of project IDs.")
            else:
                dedup_projects = list(dict.fromkeys(str(item) for item in projects))
            if name in users:
                raise ValueError(f"User already exists: {name}")
            clean_display = str(display_name or "").strip() or name
            users[name] = {
                "password_hash": hash_password(password),
                "role": role,
                "projects": dedup_projects,
                "display_name": clean_display,
                "disabled": False,
                "failed_attempts": 0,
                "locked_until": None,
                "created_at": _iso(_now()),
            }
            save_users(auth, users)
            created_view = public_user(name, users[name])

    if denied:
        _audit_admin_denied(auth, actor, "user_created", name)
        raise PermissionError("Administrator access required.")

    _emit_audit_with_optional_capture(
        auth,
        "user_created",
        audit_errors,
        username=name,
        role=role,
        projects=dedup_projects,
        actor=actor,
    )
    return created_view


def admin_update_user(
    auth: Dict[str, Any],
    *,
    actor_username: str,
    target_username: str,
    display_name: str,
    role: str,
    projects: list[str],
    permissions: list[str],
    disabled: bool,
    lift_lockout: bool = False,
    audit_errors: Optional[list[str]] = None,
) -> Dict[str, Any]:
    """Update a user account with fresh admin, self, and last-admin guards."""

    actor = str(actor_username or "").strip()
    target = str(target_username or "").strip()
    path = _users_path(auth)
    if not path.exists():
        _audit_admin_denied(auth, actor, "user_updated", target)
        raise PermissionError("Administrator access required.")

    denied = False
    lockout_cleared = False
    with file_lock(path.with_suffix(".lock"), timeout_seconds=DEFAULT_USERS_LOCK_TIMEOUT):
        users = load_users(auth)
        if not _is_enabled_admin_record(users.get(actor)):
            denied = True
        else:
            if role not in VALID_ROLES:
                raise ValueError("Role must be one of: " + ", ".join(VALID_ROLES) + ".")
            if not isinstance(projects, (list, tuple, set)):
                raise ValueError("Projects must be a list of project IDs.")
            if not isinstance(permissions, (list, tuple, set)):
                raise ValueError("Permissions must be a list of capability names.")

            normalized_perms: list[str] = []
            for item in permissions:
                perm = str(item).strip()
                if not perm:
                    continue
                if perm not in VALID_PERMISSIONS:
                    raise ValueError(
                        "Unknown permission: "
                        + perm
                        + ". Valid permissions: "
                        + ", ".join(VALID_PERMISSIONS)
                        + "."
                    )
                if perm not in normalized_perms:
                    normalized_perms.append(perm)

            dedup_projects = list(dict.fromkeys(str(item) for item in projects))
            clean_display = str(display_name or "").strip() or target

            record = users.get(target)
            if not isinstance(record, dict):
                raise KeyError(f"Unknown user: {target}")
            if target == actor and bool(disabled):
                raise ValueError("You cannot disable your own account.")
            if target == actor and role != "admin":
                raise ValueError("You cannot change your own administrator role.")
            if _is_enabled_admin_record(record) and (bool(disabled) or role != "admin"):
                other_admins = sum(
                    1
                    for uname, rec in users.items()
                    if uname != target and _is_enabled_admin_record(rec)
                )
                if other_admins == 0:
                    raise ValueError(
                        "Cannot disable or demote the last enabled administrator."
                    )

            locked_dt = _parse_locked_until(record.get("locked_until"))
            was_locked = locked_dt is not None and _now() < locked_dt
            record["display_name"] = clean_display
            record["role"] = role
            record["projects"] = dedup_projects
            record["permissions"] = normalized_perms
            record["disabled"] = bool(disabled)
            if lift_lockout:
                lockout_cleared = was_locked or bool(record.get("locked_until"))
                record["failed_attempts"] = 0
                record["locked_until"] = None
            users[target] = record
            save_users(auth, users)
            updated_view = public_user(target, record)

    if denied:
        _audit_admin_denied(auth, actor, "user_updated", target)
        raise PermissionError("Administrator access required.")

    _emit_audit_with_optional_capture(
        auth,
        "user_updated",
        audit_errors,
        username=target,
        actor=actor,
        display_name=clean_display,
        role=role,
        projects=dedup_projects,
        permissions=normalized_perms,
        disabled=bool(disabled),
        lift_lockout=bool(lift_lockout),
        lockout_cleared=lockout_cleared,
    )
    return updated_view


def list_user_summaries(auth: Dict[str, Any]) -> list[Dict[str, Any]]:
    """Return sorted, password-hash-free account summaries for UI display."""

    users = load_users(auth)
    now = _now()
    rows: list[Dict[str, Any]] = []
    for username in sorted(users):
        record = users[username]
        if not isinstance(record, dict):
            rows.append(
                {
                    "username": username,
                    "display_name": username,
                    "role": "",
                    "role_valid": False,
                    "projects": [],
                    "projects_valid": False,
                    "permissions": [],
                    "disabled": True,
                    "locked": False,
                    "locked_until": "",
                    "last_login_at": "",
                    "created_at": "",
                }
            )
            continue
        locked_until = str(record.get("locked_until") or "")
        locked_dt = _parse_locked_until(locked_until)
        is_locked = locked_dt is not None and now < locked_dt
        role = _stored_role(record)
        projects = _stored_projects(record)
        rows.append(
            {
                "username": username,
                "display_name": str(record.get("display_name") or username),
                "role": role,
                "role_valid": role in VALID_ROLES,
                "projects": list(projects) if projects is not None else [],
                "projects_valid": projects is not None,
                "permissions": list(user_permissions(record)),
                "disabled": bool(record.get("disabled", False)),
                "locked": is_locked,
                "locked_until": locked_until,
                "last_login_at": str(record.get("last_login_at") or ""),
                "created_at": str(record.get("created_at") or ""),
            }
        )
    return rows


def _mint_password_refresh_payload(
    auth: Dict[str, Any],
    username: str,
    *,
    expected_password_hash: str,
) -> Optional[Tuple[Dict[str, Any], str, float, str]]:
    """Build a cookie-sync payload strictly bound to *expected_password_hash*.

    Reads ``session_secret`` exactly once without creating a missing file and
    never re-reads ``users.yaml`` (preventing a concurrent admin password reset
    from being survived).
    """

    import streamlit as st
    from . import session_cookie

    if not _can_remember_session(auth) or not expected_password_hash:
        return None
    now_ts = time.time()
    expires_at = float(st.session_state.get("auth_expires_at") or 0)
    max_exp = int(now_ts) + session_cookie.remember_timeout_seconds(auth)
    mint_exp = min(int(expires_at), max_exp)
    if mint_exp <= int(now_ts):
        return None

    secret = session_cookie.read_secret(auth)
    if secret is None:
        return None

    active_project = str(st.session_state.get("active_project") or "")
    new_pf = session_cookie.password_fingerprint(secret, expected_password_hash)
    try:
        token = session_cookie.create_session_token_with_secret(
            secret,
            auth,
            username=username,
            project_id=active_project or None,
            expires_at=mint_exp,
            password_hash=expected_password_hash,
            now=now_ts,
        )
    except (ValueError, OSError, TimeoutError):
        return None

    pending = {
        "action": "set",
        "name": session_cookie.cookie_name(auth),
        "token": token,
        "expires_at": float(mint_exp),
    }
    return pending, new_pf, float(mint_exp), active_project


def _refresh_current_session_password_cookie(
    auth: Dict[str, Any],
    username: str,
    *,
    expected_password_hash: str,
) -> bool:
    """Re-bind and immediately emit the cookie for the active remembered tab.

    Returns ``True`` when no refresh was needed (non-remembered session) or when
    the remembered session cookie was refreshed; ``False`` when refresh failed.
    """

    import streamlit as st
    from . import session_cookie

    if not st.session_state.get("auth_remember"):
        return True
    built = _mint_password_refresh_payload(
        auth, username, expected_password_hash=expected_password_hash
    )
    if built is None:
        return False
    pending, new_pf, mint_exp, active_project = built
    try:
        session_cookie.render_cookie_sync(pending)
    except (ValueError, OSError, TimeoutError):
        return False

    st.session_state["auth_pw_fp"] = new_pf
    st.session_state["auth_expires_at"] = mint_exp
    st.session_state["_cookie_project"] = active_project
    return True


def _queue_refresh_current_session_password_cookie(
    auth: Dict[str, Any],
    username: str,
    *,
    expected_password_hash: str,
) -> bool:
    """Re-bind and queue the cookie mutation to survive an immediate ``st.rerun()``.

    Returns ``True`` when no refresh was needed or when queued; ``False`` when
    the remembered session could not be refreshed.
    """

    import streamlit as st

    if not st.session_state.get("auth_remember"):
        return True
    built = _mint_password_refresh_payload(
        auth, username, expected_password_hash=expected_password_hash
    )
    if built is None:
        return False
    pending, new_pf, mint_exp, active_project = built
    st.session_state["auth_pw_fp"] = new_pf
    st.session_state["auth_expires_at"] = mint_exp
    st.session_state["_cookie_project"] = active_project
    st.session_state["_pending_session_cookie"] = pending
    return True
