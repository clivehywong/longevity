"""Unit and real-Streamlit AppTest coverage for password and user management.

Uses strictly synthetic accounts, synthetic project labels, and isolated
``tmp_path`` users files. Verifies authorization guards, lockout handling,
self-protection, last-admin protection, audit records, and persistent-cookie
refresh/revocation without exposing passwords or password hashes.
"""

from __future__ import annotations

import json
import stat
import sys
import time
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

REPO_ROOT = Path(__file__).resolve().parents[1]
NEUCONN_APP = REPO_ROOT / "neuconn_app"
sys.path.insert(0, str(NEUCONN_APP))

from utils import session_cookie  # noqa: E402
from utils.auth import (  # noqa: E402
    admin_create_user,
    admin_reset_password,
    admin_update_user,
    authenticate,
    change_own_password,
    create_user,
    list_user_summaries,
    load_users,
    save_users,
    set_disabled,
)

ADMIN_PW = "admin-pass-1234"
RA_PW = "ra-password-1234"
NEW_PW = "new-password-5678"


def _auth(tmp_path: Path, **overrides) -> dict:
    cfg = {
        "users_file": str(tmp_path / "auth" / "users.yaml"),
        "session_hours": 8,
        "remember_days": 14,
        "remember_by_default": False,
        "max_failed_attempts": 3,
        "lockout_minutes": 15,
        "min_password_length": 10,
    }
    cfg.update(overrides)
    return cfg


def _audit_events(auth: dict) -> list[dict]:
    path = Path(auth["users_file"]).parents[1] / "audit" / "auth.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _run(script: Path) -> AppTest:
    at = AppTest.from_file(str(script), default_timeout=60)
    at.run()
    assert not at.exception, [str(exc.value) for exc in at.exception]
    return at


# ---------------------------------------------------------------------------
# Self-service change_own_password
# ---------------------------------------------------------------------------


def test_change_own_password_updates_hash_and_audits_without_secrets(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])

    change_own_password(auth, "ra1", RA_PW, NEW_PW)

    old_user, _ = authenticate(auth, "ra1", RA_PW)
    assert old_user is None
    new_user, err = authenticate(auth, "ra1", NEW_PW)
    assert new_user is not None and err == ""

    mode = stat.S_IMODE(Path(auth["users_file"]).stat().st_mode)
    assert mode == 0o600
    events = [row for row in _audit_events(auth) if row["event"] == "password_changed_self"]
    assert len(events) == 1
    assert events[0]["username"] == "ra1"
    raw_audit = (Path(auth["users_file"]).parents[1] / "audit" / "auth.jsonl").read_text(
        encoding="utf-8"
    )
    assert RA_PW not in raw_audit
    assert NEW_PW not in raw_audit


def test_change_own_password_lockout_and_validation(tmp_path):
    auth = _auth(tmp_path, max_failed_attempts=2)
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])

    with pytest.raises(ValueError, match="different"):
        change_own_password(auth, "ra1", RA_PW, RA_PW)

    with pytest.raises(ValueError, match="at least 10"):
        change_own_password(auth, "ra1", RA_PW, "short")

    with pytest.raises(ValueError, match="incorrect"):
        change_own_password(auth, "ra1", "wrong-pass-1", NEW_PW)

    with pytest.raises(ValueError, match="incorrect"):
        change_own_password(auth, "ra1", "wrong-pass-2", NEW_PW)

    # Account is now locked out even with the real current password.
    with pytest.raises(ValueError, match="Too many failed attempts"):
        change_own_password(auth, "ra1", RA_PW, NEW_PW)

    failed = [row for row in _audit_events(auth) if row["event"] == "password_change_failed"]
    assert len(failed) == 2


def test_change_own_password_rejects_disabled_deleted_and_invalid_role(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])
    create_user(auth, "badrole", RA_PW, role="ra", projects=["longevity"])
    set_disabled(auth, "ra1", True)
    users = load_users(auth)
    users["badrole"]["role"] = "viewer"
    save_users(auth, users)

    for uname in ("ra1", "missing", "badrole"):
        with pytest.raises(PermissionError):
            change_own_password(auth, uname, RA_PW, NEW_PW)


# ---------------------------------------------------------------------------
# Admin backend helpers
# ---------------------------------------------------------------------------


def test_admin_reset_password_clears_lockout_invalidates_fp_and_guards_actor(tmp_path):
    auth = _auth(tmp_path, max_failed_attempts=1)
    create_user(auth, "admin1", ADMIN_PW, role="admin", projects=["longevity"])
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])
    old_hash = load_users(auth)["ra1"]["password_hash"]
    secret = session_cookie.get_or_create_secret(auth)
    old_pf = session_cookie.password_fingerprint(secret, old_hash)

    # Lock ra1 out.
    authenticate(auth, "ra1", "wrong-password")
    assert list_user_summaries(auth)[1]["locked"] is True

    # Non-admin actor is denied and audited.
    with pytest.raises(PermissionError):
        admin_reset_password(
            auth,
            actor_username="ra1",
            target_username="admin1",
            new_password=NEW_PW,
        )
    assert any(row["event"] == "admin_action_denied" for row in _audit_events(auth))

    # Unknown target fails cleanly.
    with pytest.raises(KeyError):
        admin_reset_password(
            auth,
            actor_username="admin1",
            target_username="nope",
            new_password=NEW_PW,
        )

    # Short password fails cleanly.
    with pytest.raises(ValueError, match="at least 10"):
        admin_reset_password(
            auth,
            actor_username="admin1",
            target_username="ra1",
            new_password="short",
        )

    # Admin reset succeeds, lifts lockout, audits actor, changes password fingerprint.
    admin_reset_password(
        auth,
        actor_username="admin1",
        target_username="ra1",
        new_password=NEW_PW,
    )
    user, err = authenticate(auth, "ra1", NEW_PW)
    assert user is not None and err == ""
    new_hash = load_users(auth)["ra1"]["password_hash"]
    assert old_pf != session_cookie.password_fingerprint(secret, new_hash)
    resets = [row for row in _audit_events(auth) if row["event"] == "password_reset"]
    assert resets[-1]["actor"] == "admin1"
    assert resets[-1]["username"] == "ra1"


def test_admin_create_user_guards_and_audit(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "admin1", ADMIN_PW, role="admin", projects=["longevity"])
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])

    with pytest.raises(PermissionError):
        admin_create_user(
            auth,
            actor_username="ra1",
            username="newuser",
            password=NEW_PW,
            role="ra",
            projects=["longevity"],
        )
    with pytest.raises(ValueError, match="already exists"):
        admin_create_user(
            auth,
            actor_username="admin1",
            username="ra1",
            password=NEW_PW,
            role="ra",
            projects=["longevity"],
        )
    with pytest.raises(ValueError, match="Username"):
        admin_create_user(
            auth,
            actor_username="admin1",
            username="bad user!",
            password=NEW_PW,
            role="ra",
            projects=["longevity"],
        )
    with pytest.raises(ValueError, match="Role"):
        admin_create_user(
            auth,
            actor_username="admin1",
            username="analyst2",
            password=NEW_PW,
            role="viewer",
            projects=["longevity"],
        )
    with pytest.raises(ValueError, match="at least 10"):
        admin_create_user(
            auth,
            actor_username="admin1",
            username="analyst2",
            password="short",
            role="analyst",
            projects=["longevity"],
        )

    created = admin_create_user(
        auth,
        actor_username="admin1",
        username="analyst2",
        password=NEW_PW,
        role="analyst",
        projects=["longevity", "longevity", "loneliness"],
        display_name="Analyst Two",
    )
    assert created["username"] == "analyst2"
    assert created["role"] == "analyst"
    assert created["projects"] == ["longevity", "loneliness"]
    assert stat.S_IMODE(Path(auth["users_file"]).stat().st_mode) == 0o600
    created_events = [
        row for row in _audit_events(auth) if row["event"] == "user_created" and row["username"] == "analyst2"
    ]
    assert created_events[0]["actor"] == "admin1"


def test_admin_update_user_guards_self_and_last_admin(tmp_path):
    auth = _auth(tmp_path, max_failed_attempts=1)
    create_user(auth, "admin1", ADMIN_PW, role="admin", projects=["longevity"])
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])

    # Non-admin denied.
    with pytest.raises(PermissionError):
        admin_update_user(
            auth,
            actor_username="ra1",
            target_username="ra1",
            display_name="RA",
            role="admin",
            projects=["longevity"],
            permissions=[],
            disabled=False,
        )

    # Self-disable and self-demotion refused.
    with pytest.raises(ValueError, match="disable your own"):
        admin_update_user(
            auth,
            actor_username="admin1",
            target_username="admin1",
            display_name="Admin",
            role="admin",
            projects=["longevity"],
            permissions=[],
            disabled=True,
        )
    with pytest.raises(ValueError, match="own administrator role"):
        admin_update_user(
            auth,
            actor_username="admin1",
            target_username="admin1",
            display_name="Admin",
            role="ra",
            projects=["longevity"],
            permissions=[],
            disabled=False,
        )

    # Invalid permission and role refused.
    with pytest.raises(ValueError, match="Unknown permission"):
        admin_update_user(
            auth,
            actor_username="admin1",
            target_username="ra1",
            display_name="RA One",
            role="ra",
            projects=["longevity"],
            permissions=["superuser"],
            disabled=False,
        )
    with pytest.raises(ValueError, match="Role"):
        admin_update_user(
            auth,
            actor_username="admin1",
            target_username="ra1",
            display_name="RA One",
            role="viewer",
            projects=["longevity"],
            permissions=[],
            disabled=False,
        )

    # Lock ra1 and verify update can promote, grant permission, and lift lockout.
    authenticate(auth, "ra1", "wrong-pass")
    updated = admin_update_user(
        auth,
        actor_username="admin1",
        target_username="ra1",
        display_name="Admin Two",
        role="admin",
        projects=["longevity", "loneliness"],
        permissions=["identity_confirm"],
        disabled=False,
        lift_lockout=True,
    )
    assert updated["display_name"] == "Admin Two"
    assert updated["role"] == "admin"
    assert updated["permissions"] == ["identity_confirm"]
    assert list_user_summaries(auth)[1]["locked"] is False

    # With a second enabled admin present, admin1 can disable/demote ra1.
    demoted = admin_update_user(
        auth,
        actor_username="admin1",
        target_username="ra1",
        display_name="RA Disabled",
        role="ra",
        projects=["longevity"],
        permissions=[],
        disabled=True,
    )
    assert demoted["role"] == "ra"
    assert demoted["disabled"] is True

    # With a single enabled admin, self-disable/self-demotion already guard the
    # last admin; the explicit other_admins == 0 check remains defense-in-depth
    # behind fresh enabled-admin verification. Verify zero password_hash leakage.
    summaries = list_user_summaries(auth)
    assert [row["username"] for row in summaries] == ["admin1", "ra1"]
    for row in summaries:
        assert "password_hash" not in row
        assert ADMIN_PW not in json.dumps(row)
        assert RA_PW not in json.dumps(row)


def test_list_user_summaries_handles_malformed_record(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "admin1", ADMIN_PW, role="admin", projects=["longevity"])
    users = load_users(auth)
    users["broken"] = "not-a-dict"
    save_users(auth, users)

    summaries = {row["username"]: row for row in list_user_summaries(auth)}
    assert summaries["broken"]["role_valid"] is False
    assert summaries["broken"]["disabled"] is True
    assert "password_hash" not in summaries["admin1"]


# ---------------------------------------------------------------------------
# Real-Streamlit AppTest coverage
# ---------------------------------------------------------------------------


def test_apptest_sidebar_change_password_refreshes_current_remembered_cookie(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])
    pw_hash = load_users(auth)["ra1"]["password_hash"]
    secret = session_cookie.get_or_create_secret(auth)
    old_pf = session_cookie.password_fingerprint(secret, pw_hash)
    expires_at = float(int(time.time()) + 5 * 86400)
    old_token = session_cookie.create_session_token(
        auth,
        username="ra1",
        project_id="longevity",
        expires_at=expires_at,
        password_hash=pw_hash,
    )

    script = tmp_path / "self_pw_probe.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "from utils import auth as auth_mod\n"
        "from utils import session_cookie as sc_mod\n"
        f"AUTH = {auth!r}\n"
        "_orig_render = sc_mod.render_cookie_sync\n"
        "rendered = []\n"
        "try:\n"
        "    sc_mod.render_cookie_sync = lambda pending: rendered.append(dict(pending))\n"
        "    if 'auth_user' not in st.session_state:\n"
        "        st.session_state['auth_user'] = auth_mod.current_account(AUTH, 'ra1')\n"
        "        st.session_state['auth_settings'] = AUTH\n"
        f"        st.session_state['auth_expires_at'] = {expires_at!r}\n"
        "        st.session_state['auth_remember'] = True\n"
        f"        st.session_state['auth_pw_fp'] = {old_pf!r}\n"
        "        st.session_state['active_project'] = 'longevity'\n"
        "        st.session_state['_cookie_project'] = 'longevity'\n"
        "    st.session_state['rendered_sync'] = rendered\n"
        "    auth_mod.render_logout_button(AUTH)\n"
        "finally:\n"
        "    sc_mod.render_cookie_sync = _orig_render\n",
        encoding="utf-8",
    )

    at = _run(script)
    at.text_input(key="self_pw_cur").set_value(RA_PW)
    at.text_input(key="self_pw_new").set_value(NEW_PW)
    at.text_input(key="self_pw_rep").set_value(NEW_PW)
    next(b for b in at.button if b.label == "Change my password").click()
    at.run()
    assert not at.exception, [str(exc.value) for exc in at.exception]

    assert any("Password updated" in str(msg.value) for msg in at.success)
    assert at.session_state["auth_pw_fp"] != old_pf
    # Never extends the original expiry timestamp.
    assert at.session_state["auth_expires_at"] == expires_at
    synced = at.session_state["rendered_sync"]
    assert len(synced) == 1 and synced[0]["action"] == "set"
    assert synced[0]["token"] != old_token
    new_payload = session_cookie.verify_session_token(auth, synced[0]["token"])
    assert new_payload is not None
    assert new_payload["pf"] == at.session_state["auth_pw_fp"]
    assert new_payload["exp"] == int(expires_at)


def test_apptest_users_tab_fails_closed_for_non_admin_and_disabled_admin(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "admin1", ADMIN_PW, role="admin", projects=["longevity"])
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])
    set_disabled(auth, "admin1", True)

    for uname in ("ra1", "admin1"):
        script = tmp_path / f"users_guard_{uname}.py"
        script.write_text(
            "import sys\n"
            f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
            "import streamlit as st\n"
            "from pages_settings import settings_page\n"
            f"AUTH = {auth!r}\n"
            f"st.session_state['auth_user'] = {{'username': {uname!r}, 'display_name': {uname!r}, 'role': 'admin', 'projects': ['longevity'], 'disabled': False, 'permissions': []}}\n"
            "st.session_state['auth_settings'] = AUTH\n"
            f"st.session_state['auth_expires_at'] = {time.time() + 3600!r}\n"
            "settings_page.render_user_management()\n",
            encoding="utf-8",
        )
        at = _run(script)
        assert any("Administrator access required." in str(e.value) for e in at.error)
        assert not at.dataframe


def test_admin_auth_checked_before_validation_and_mkdir(tmp_path):
    # Missing users_file: unauthorized create must not create parent dir or lock file.
    missing_auth = _auth(tmp_path / "missing_root")
    with pytest.raises(PermissionError):
        admin_create_user(
            missing_auth,
            actor_username="ra1",
            username="bad user!",
            password="short",
            role="viewer",
            projects="longevity",
        )
    assert not Path(missing_auth["users_file"]).parent.exists()

    auth = _auth(tmp_path)
    create_user(auth, "admin1", ADMIN_PW, role="admin", projects=["longevity"])
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])

    # Non-admin with invalid inputs gets PermissionError (not ValueError) and is audited.
    with pytest.raises(PermissionError):
        admin_reset_password(
            auth, actor_username="ra1", target_username="admin1", new_password="x"
        )
    with pytest.raises(PermissionError):
        admin_create_user(
            auth,
            actor_username="ra1",
            username="bad user!",
            password="x",
            role="viewer",
            projects="longevity",
        )
    with pytest.raises(PermissionError):
        admin_update_user(
            auth,
            actor_username="ra1",
            target_username="admin1",
            display_name="X",
            role="viewer",
            projects="longevity",
            permissions="superuser",
            disabled=True,
        )
    denied = [row for row in _audit_events(auth) if row["event"] == "admin_action_denied"]
    assert len(denied) == 3
    assert {row["action"] for row in denied} == {
        "password_reset",
        "user_created",
        "user_updated",
    }
    assert all("target_username" in row for row in denied)

    # Admin passing wrong container types gets ValueError instead of iterating str.
    with pytest.raises(ValueError, match="Projects must be a list"):
        admin_create_user(
            auth,
            actor_username="admin1",
            username="u2",
            password=NEW_PW,
            role="ra",
            projects="longevity",
        )
    with pytest.raises(ValueError, match="Password must be text"):
        admin_reset_password(
            auth, actor_username="admin1", target_username="ra1", new_password=None
        )
    with pytest.raises(ValueError, match="Projects must be a list"):
        admin_update_user(
            auth,
            actor_username="admin1",
            target_username="ra1",
            display_name="RA",
            role="ra",
            projects="longevity",
            permissions=[],
            disabled=False,
        )
    with pytest.raises(ValueError, match="Permissions must be a list"):
        admin_update_user(
            auth,
            actor_username="admin1",
            target_username="ra1",
            display_name="RA",
            role="ra",
            projects=["longevity"],
            permissions="identity_confirm",
            disabled=False,
        )


def test_malformed_projects_and_timestamps_handled_safely(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])
    users = load_users(auth)
    users["ra1"]["projects"] = "longevity"
    users["ra1"]["locked_until"] = "2099-01-01T00:00:00"  # timezone-naive
    users["ra1"]["failed_attempts"] = None
    save_users(auth, users)

    summary = list_user_summaries(auth)[0]
    assert summary["projects_valid"] is False
    assert summary["locked"] is True

    with pytest.raises(PermissionError):
        change_own_password(auth, "ra1", RA_PW, NEW_PW)

    # Fix projects so naive locked_until and failed_attempts=None are exercised cleanly.
    users["ra1"]["projects"] = ["longevity"]
    users["ra1"]["locked_until"] = "2020-01-01T00:00:00"  # expired naive
    save_users(auth, users)
    with pytest.raises(ValueError, match="incorrect"):
        change_own_password(auth, "ra1", "wrong-pass-1", NEW_PW)


def test_refresh_cookie_is_toctou_safe_and_handles_missing_secret(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])
    written_hash = change_own_password(auth, "ra1", RA_PW, NEW_PW)
    # Concurrent admin password reset happens before refresh executes.
    admin_hash = hash_pw = load_users(auth)["ra1"]["password_hash"]
    create_user(auth, "admin1", ADMIN_PW, role="admin", projects=["longevity"])
    admin_reset_password(
        auth, actor_username="admin1", target_username="ra1", new_password="admin-reset-pw-99"
    )
    assert load_users(auth)["ra1"]["password_hash"] != admin_hash

    # Missing secret returns False and never creates session_secret.
    missing_script = tmp_path / "missing_secret_refresh.py"
    missing_script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "from utils import auth as auth_mod\n"
        f"AUTH = {auth!r}\n"
        "st.session_state['auth_remember'] = True\n"
        f"st.session_state['auth_expires_at'] = {time.time() + 3600!r}\n"
        f"st.session_state['ok'] = auth_mod._refresh_current_session_password_cookie(AUTH, 'ra1', expected_password_hash={written_hash!r})\n",
        encoding="utf-8",
    )
    at_missing = _run(missing_script)
    assert at_missing.session_state["ok"] is False
    assert not session_cookie.secret_path(auth).exists()

    # With a secret present, refresh binds strictly to written_hash (NOT the concurrent admin reset hash).
    secret = session_cookie.get_or_create_secret(auth)
    toctou_script = tmp_path / "toctou_refresh.py"
    toctou_script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "from utils import auth as auth_mod\n"
        "from utils import session_cookie as sc_mod\n"
        f"AUTH = {auth!r}\n"
        "_orig = sc_mod.render_cookie_sync\n"
        "rendered = []\n"
        "try:\n"
        "    sc_mod.render_cookie_sync = lambda p: rendered.append(dict(p))\n"
        "    st.session_state['auth_remember'] = True\n"
        f"    st.session_state['auth_expires_at'] = {time.time() + 3600!r}\n"
        f"    st.session_state['ok'] = auth_mod._refresh_current_session_password_cookie(AUTH, 'ra1', expected_password_hash={written_hash!r})\n"
        "    st.session_state['rendered'] = rendered\n"
        "finally:\n"
        "    sc_mod.render_cookie_sync = _orig\n",
        encoding="utf-8",
    )
    at_toctou = _run(toctou_script)
    assert at_toctou.session_state["ok"] is True
    assert at_toctou.session_state["auth_pw_fp"] == session_cookie.password_fingerprint(
        secret, written_hash
    )
    latest_hash = load_users(auth)["ra1"]["password_hash"]
    assert at_toctou.session_state["auth_pw_fp"] != session_cookie.password_fingerprint(
        secret, latest_hash
    )


def test_audit_error_capture_allows_cookie_refresh(tmp_path, monkeypatch):
    from utils import auth as auth_mod

    auth = _auth(tmp_path)
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])

    def _timeout(*args, **kwargs):
        raise TimeoutError("audit lock busy")

    monkeypatch.setattr(auth_mod, "audit_event", _timeout)
    errors: list[str] = []
    new_hash = change_own_password(auth, "ra1", RA_PW, NEW_PW, audit_errors=errors)
    assert new_hash
    assert errors == ["audit lock busy"]


def test_apptest_users_tab_double_save_and_self_reset_queue_cookie(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "admin1", ADMIN_PW, role="admin", projects=["longevity"])
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"], display_name="RA One")
    admin_hash = load_users(auth)["admin1"]["password_hash"]
    secret = session_cookie.get_or_create_secret(auth)
    old_pf = session_cookie.password_fingerprint(secret, admin_hash)
    expires_at = float(int(time.time()) + 5 * 86400)

    script = tmp_path / "users_tab_probe.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "from pages_settings import settings_page\n"
        f"AUTH = {auth!r}\n"
        "if 'auth_user' not in st.session_state:\n"
        "    st.session_state['auth_user'] = {'username': 'admin1', 'display_name': 'admin1', 'role': 'admin', 'projects': ['longevity'], 'disabled': False, 'permissions': []}\n"
        f"    st.session_state['auth_expires_at'] = {expires_at!r}\n"
        "    st.session_state['auth_remember'] = True\n"
        f"    st.session_state['auth_pw_fp'] = {old_pf!r}\n"
        "    st.session_state['active_project'] = 'longevity'\n"
        "settings_page.render_user_management(AUTH)\n",
        encoding="utf-8",
    )

    at = _run(script)
    at.selectbox(key="settings_users_edit_target").set_value("ra1")
    at.run()
    assert not at.exception

    # Save #1: RA One -> RA Two
    at.text_input(key="settings_users_edit_display").set_value("RA Two")
    next(b for b in at.button if b.label == "Save user account").click()
    at.run()
    assert not at.exception
    assert load_users(auth)["ra1"]["display_name"] == "RA Two"

    # Save #2 immediately after Save #1: RA Two -> RA Three (must NOT silently discard!)
    at.text_input(key="settings_users_edit_display").set_value("RA Three")
    at.selectbox(key="settings_users_edit_role").set_value("analyst")
    next(b for b in at.button if b.label == "Save user account").click()
    at.run()
    assert not at.exception
    assert load_users(auth)["ra1"]["display_name"] == "RA Three"
    assert load_users(auth)["ra1"]["role"] == "analyst"

    # Self-reset on admin1 queues _pending_session_cookie without extending expiry.
    at.selectbox(key="settings_users_reset_target").set_value("admin1")
    at.text_input(key="settings_users_reset_pw").set_value(NEW_PW)
    at.text_input(key="settings_users_reset_pw_rep").set_value(NEW_PW)
    next(b for b in at.button if b.label == "Reset user password").click()
    at.run()
    assert not at.exception
    pending = at.session_state["_pending_session_cookie"]
    assert pending["action"] == "set"
    assert at.session_state["auth_pw_fp"] != old_pf
    assert at.session_state["auth_expires_at"] == expires_at


def test_apptest_render_logout_button_orders_sign_out_above_change_password(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])

    script = tmp_path / "logout_order_probe.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "from utils import auth as auth_mod\n"
        f"AUTH = {auth!r}\n"
        "st.session_state['auth_user'] = auth_mod.current_account(AUTH, 'ra1')\n"
        "st.session_state['auth_settings'] = AUTH\n"
        "st.session_state['auth_expires_at'] = 9999999999.0\n"
        "st.session_state['auth_remember'] = False\n"
        "st.session_state['active_project'] = 'longevity'\n"
        "auth_mod.render_logout_button(AUTH)\n",
        encoding="utf-8",
    )

    at = _run(script)
    assert not at.exception, [str(exc.value) for exc in at.exception]
    sign_out_idx = next(
        idx
        for idx, child in at.sidebar.children.items()
        if type(child).__name__ == "Button" and child.label == "Sign out"
    )
    change_pw_idx = next(
        idx
        for idx, child in at.sidebar.children.items()
        if type(child).__name__ == "Expander" and child.label == "Change password"
    )
    assert sign_out_idx < change_pw_idx


def _load_app_for_footer_tests(monkeypatch):
    import importlib.util

    import streamlit as st

    monkeypatch.setattr(st, "set_page_config", lambda *args, **kwargs: None)
    spec = importlib.util.spec_from_file_location(
        "test_app_sidebar_footer", NEUCONN_APP / "app.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_apptest_sidebar_footer_wrapper_normal_early_rerun_and_unauth_stop(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", RA_PW, role="ra", projects=["longevity"])

    # 1. Normal return and early return both call fresh auth_settings() and render
    #    Sign out above Change password exactly once.
    for mode in ("normal", "early_return"):
        script = tmp_path / f"footer_{mode}.py"
        script.write_text(
            "import importlib.util, sys\n"
            f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
            "import streamlit as st\n"
            "from utils import auth as auth_mod\n"
            f"AUTH = {auth!r}\n"
            "st.set_page_config = lambda *a, **k: None\n"
            f"spec = importlib.util.spec_from_file_location('probe_app_{mode}', {str(NEUCONN_APP / 'app.py')!r})\n"
            "app_mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(app_mod)\n"
            "calls = []\n"
            "app_mod.auth_settings = lambda: (calls.append('fresh_auth'), AUTH)[1]\n"
            "st.session_state['auth_user'] = auth_mod.current_account(AUTH, 'ra1')\n"
            "st.session_state['auth_settings'] = {'stale': True}\n"
            "st.session_state['auth_expires_at'] = 9999999999.0\n"
            "st.session_state['auth_remember'] = False\n"
            "st.session_state['active_project'] = 'longevity'\n"
            "@app_mod._with_sidebar_account_footer\n"
            "def _entry():\n"
            "    st.sidebar.radio('Nav:', ['A', 'B'])\n"
            f"    if {mode!r} == 'early_return':\n"
            "        return\n"
            "    st.write('body')\n"
            "_entry()\n"
            "st.session_state['fresh_auth_calls'] = calls\n",
            encoding="utf-8",
        )
        at = _run(script)
        assert not at.exception, [str(exc.value) for exc in at.exception]
        assert at.session_state["fresh_auth_calls"] == ["fresh_auth"]
        sign_outs = [
            idx
            for idx, child in at.sidebar.children.items()
            if type(child).__name__ == "Button" and child.label == "Sign out"
        ]
        expanders = [
            idx
            for idx, child in at.sidebar.children.items()
            if type(child).__name__ == "Expander" and child.label == "Change password"
        ]
        assert len(sign_outs) == 1
        assert len(expanders) == 1
        assert sign_outs[0] < expanders[0]

    # 2. st.rerun() skips footer during the rerun pass and renders once on final pass.
    rerun_script = tmp_path / "footer_rerun.py"
    rerun_script.write_text(
        "import importlib.util, sys\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "from utils import auth as auth_mod\n"
        f"AUTH = {auth!r}\n"
        "st.set_page_config = lambda *a, **k: None\n"
        f"spec = importlib.util.spec_from_file_location('probe_app_rerun', {str(NEUCONN_APP / 'app.py')!r})\n"
        "app_mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(app_mod)\n"
        "app_mod.auth_settings = lambda: AUTH\n"
        "st.session_state['auth_user'] = auth_mod.current_account(AUTH, 'ra1')\n"
        "st.session_state['auth_expires_at'] = 9999999999.0\n"
        "st.session_state['auth_remember'] = False\n"
        "st.session_state['active_project'] = 'longevity'\n"
        "trace = st.session_state.setdefault('trace', [])\n"
        "orig_render = app_mod.render_logout_button\n"
        "app_mod.render_logout_button = lambda a: (trace.append('footer'), orig_render(a))\n"
        "@app_mod._with_sidebar_account_footer\n"
        "def _entry():\n"
        "    trace.append('inner')\n"
        "    if not st.session_state.get('did_rerun'):\n"
        "        st.session_state['did_rerun'] = True\n"
        "        st.rerun()\n"
        "_entry()\n",
        encoding="utf-8",
    )
    at_rerun = _run(rerun_script)
    assert not at_rerun.exception, [str(exc.value) for exc in at_rerun.exception]
    assert at_rerun.session_state["trace"] == ["inner", "inner", "footer"]
    assert sum(1 for b in at_rerun.sidebar.button if b.label == "Sign out") == 1

    # 3. Unauthenticated st.stop() never calls auth_settings() and renders 0 footer widgets.
    unauth_script = tmp_path / "footer_unauth_stop.py"
    unauth_script.write_text(
        "import importlib.util, sys\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "st.set_page_config = lambda *a, **k: None\n"
        f"spec = importlib.util.spec_from_file_location('probe_app_unauth', {str(NEUCONN_APP / 'app.py')!r})\n"
        "app_mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(app_mod)\n"
        "st.session_state['auth_calls'] = 0\n"
        "def _fail_auth():\n"
        "    st.session_state['auth_calls'] += 1\n"
        "    raise AssertionError('auth_settings must not be called when signed out')\n"
        "app_mod.auth_settings = _fail_auth\n"
        "@app_mod._with_sidebar_account_footer\n"
        "def _entry():\n"
        "    st.stop()\n"
        "_entry()\n",
        encoding="utf-8",
    )
    at_unauth = _run(unauth_script)
    assert not at_unauth.exception, [str(exc.value) for exc in at_unauth.exception]
    assert at_unauth.session_state["auth_calls"] == 0
    assert len(at_unauth.sidebar.children) == 0


def test_sidebar_footer_wrapper_does_not_mask_inner_exception(monkeypatch):
    app_mod = _load_app_for_footer_tests(monkeypatch)

    def _boom_footer() -> None:
        raise RuntimeError("footer boom")

    monkeypatch.setattr(app_mod, "_sidebar_account_footer", _boom_footer)

    @app_mod._with_sidebar_account_footer
    def _entry() -> None:
        raise ValueError("inner boom")

    with pytest.raises(ValueError, match="inner boom"):
        _entry()


def test_settings_validate_auto_or_int_returns_none_without_stop(monkeypatch):
    import importlib.util

    import streamlit as st

    errors: list[str] = []
    monkeypatch.setattr(st, "error", lambda msg: errors.append(str(msg)))
    spec = importlib.util.spec_from_file_location(
        "probe_settings_validate", NEUCONN_APP / "pages_settings" / "settings_page.py"
    )
    assert spec is not None and spec.loader is not None
    settings_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(settings_mod)

    assert settings_mod._validate_auto_or_int("auto", "Dummy scans") == "auto"
    assert settings_mod._validate_auto_or_int("4", "Dummy scans") == "4"
    assert settings_mod._validate_auto_or_int("not-a-num", "Dummy scans") is None
    assert errors and "Dummy scans" in errors[0]
