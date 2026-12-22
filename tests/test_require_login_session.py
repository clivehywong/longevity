"""Real-Streamlit coverage for ``auth.require_login`` session refresh.

These tests drive a synthetic Streamlit script through ``AppTest`` — a real
ScriptRunContext, real ``st.session_state`` and real ``st.stop()`` — so the
bootstrap refresh path is exercised without a browser and without the whole
app. Only synthetic accounts and an isolated users file are used.

What is locked here:

* a successful refresh replaces ``auth_user`` and does **not** extend
  ``auth_expires_at``;
* a stale role, project list or capability set is refreshed from the users file;
* a disabled, deleted, role-invalid or malformed-projects account drops the
  session, writes a ``session_denied`` audit record with the reason, and
  renders the login form;
* an expired session still logs out through ``current_user``;
* an anonymous session renders the login form.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

REPO_ROOT = Path(__file__).resolve().parents[1]
NEUCONN_APP = REPO_ROOT / "neuconn_app"
sys.path.insert(0, str(NEUCONN_APP))

from utils.auth import (  # noqa: E402
    create_user,
    load_users,
    save_users,
    set_disabled,
    set_permissions,
    set_projects,
)

PASSWORD = "session-password-1"
PROJECT_LABELS = {"longevity": "Synthetic Longevity"}


def _auth(tmp_path: Path) -> dict:
    return {
        "users_file": str(tmp_path / "auth" / "users.yaml"),
        "session_hours": 8,
        "max_failed_attempts": 5,
        "lockout_minutes": 15,
        "min_password_length": 10,
    }


def _probe_script(
    tmp_path: Path,
    auth: dict,
    session_user,
    expires_at,
) -> Path:
    """Write a script that seeds a session and calls ``require_login``."""

    script = tmp_path / "require_login_probe.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "from utils import auth as auth_mod\n"
        f"AUTH = {auth!r}\n"
        f"PROJECT_LABELS = {PROJECT_LABELS!r}\n"
        "st.session_state['probe_returned'] = None\n"
        # The seeded values are bound to a name first: an `is not None` test
        # against a *literal* (a float expiry, for instance) is a SyntaxWarning
        # and a SyntaxError under `-W error::SyntaxWarning`.  A name keeps the
        # probe's meaning identical without emitting a literal comparison.
        f"_SESSION_USER = {session_user!r}\n"
        "if _SESSION_USER is not None:\n"
        "    st.session_state['auth_user'] = _SESSION_USER\n"
        f"_EXPIRES_AT = {expires_at!r}\n"
        "if _EXPIRES_AT is not None:\n"
        "    st.session_state['auth_expires_at'] = _EXPIRES_AT\n"
        "st.session_state['auth_settings'] = AUTH\n"
        "user = auth_mod.require_login(AUTH, PROJECT_LABELS)\n"
        "st.session_state['probe_returned'] = user\n",
        encoding="utf-8",
    )
    return script


def _run(script: Path) -> AppTest:
    at = AppTest.from_file(str(script), default_timeout=60)
    at.run()
    assert not at.exception, [str(exc.value) for exc in at.exception]
    return at


def _session_key(at: AppTest, key: str):
    try:
        return at.session_state[key]
    except KeyError:
        return None


def _audit_events(auth: dict) -> list[dict]:
    path = Path(auth["users_file"]).parents[1] / "audit" / "auth.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _stale_user(**overrides) -> dict:
    user = {
        "username": "ra1",
        "display_name": "ra1",
        "role": "ra",
        "projects": [],
        "disabled": False,
        "permissions": [],
    }
    user.update(overrides)
    return user


def test_refresh_keeps_expiry_and_updates_projects_and_permissions(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    expires_at = 4_000_000_000.0

    at = _run(_probe_script(tmp_path, auth, _stale_user(), expires_at))

    returned = at.session_state["probe_returned"]
    assert returned["username"] == "ra1"
    assert returned["projects"] == ["longevity"]
    assert returned["permissions"] == ["identity_confirm"]
    # The refreshed account replaces the cached one …
    assert at.session_state["auth_user"] == returned
    # … without extending the session.
    assert at.session_state["auth_expires_at"] == expires_at


def test_demotion_is_reflected_on_the_next_bootstrap(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    script = _probe_script(
        tmp_path, auth, _stale_user(role="admin"), 4_000_000_000.0
    )

    at = _run(script)

    returned = at.session_state["probe_returned"]
    assert returned["role"] == "ra"
    assert at.session_state["auth_user"]["role"] == "ra"


@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda auth: set_disabled(auth, "ra1", True), "account_disabled"),
        (lambda auth: _delete(auth), "account_missing"),
        (lambda auth: _set_field(auth, role="viewer"), "invalid_role"),
        (lambda auth: _set_field(auth, role=None), "invalid_role"),
        (lambda auth: _set_field(auth, projects="longevity"), "malformed_projects"),
        (lambda auth: _set_record(auth, "not-a-mapping"), "malformed_record"),
    ],
)
def test_invalid_session_is_dropped_and_audited(tmp_path, mutate, reason):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    mutate(auth)

    at = _run(_probe_script(tmp_path, auth, _stale_user(), 4_000_000_000.0))

    assert at.session_state["probe_returned"] is None
    assert _session_key(at, "auth_user") is None
    assert _session_key(at, "auth_expires_at") is None
    events = _audit_events(auth)
    denied = [row for row in events if row["event"] == "session_denied"]
    assert len(denied) == 1
    assert denied[0]["username"] == "ra1"
    assert denied[0]["reason"] == reason
    # The login form is what the dropped session now sees.
    _assert_login_form(at)


def test_expired_session_logs_out_without_a_session_denied_event(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])

    at = _run(_probe_script(tmp_path, auth, _stale_user(), 1.0))

    assert at.session_state["probe_returned"] is None
    assert _session_key(at, "auth_user") is None
    events = [row["event"] for row in _audit_events(auth)]
    assert "session_denied" not in events
    assert "logout" in events


def test_anonymous_session_renders_the_login_form(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])

    at = _run(_probe_script(tmp_path, auth, None, None))

    assert at.session_state["probe_returned"] is None
    assert _session_key(at, "auth_user") is None
    _assert_login_form(at)


def _assert_login_form(at: AppTest) -> None:
    """The dropped session must be looking at the sign-in screen, not the app."""

    assert any("NeuConn" in str(item.value) for item in at.markdown)
    errors = [str(item.value) for item in at.error]
    if any("No user accounts are configured yet." in value for value in errors):
        # Every account was removed; the sign-in screen says so instead of
        # rendering a form that could never succeed.
        return
    assert any("Sign in to continue" in str(item.value) for item in at.caption)
    assert [item.label for item in at.selectbox] == ["Project"]
    assert [item.label for item in at.text_input] == ["Username", "Password"]
    assert [item.label for item in at.button] == ["Sign in"]


def _delete(auth: dict) -> None:
    users = load_users(auth)
    users.pop("ra1", None)
    save_users(auth, users)


def _set_field(auth: dict, **fields) -> None:
    users = load_users(auth)
    for key, value in fields.items():
        if value is None:
            users["ra1"].pop(key, None)
        else:
            users["ra1"][key] = value
    save_users(auth, users)


def _set_record(auth: dict, record) -> None:
    users = load_users(auth)
    users["ra1"] = record
    save_users(auth, users)
