"""Unit and real-Streamlit AppTest coverage for signed session cookies.

Only synthetic accounts, synthetic project labels, and isolated ``tmp_path``
users files are used. No passwords or raw password hashes are ever stored in
cookies.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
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
    create_user,
    load_users,
    reset_password,
    save_users,
    set_disabled,
)

PASSWORD = "synthetic-password-1"
PROJECT_LABELS = {
    "longevity": "Synthetic Longevity",
    "loneliness": "Synthetic Loneliness",
}


def _auth(tmp_path: Path, **overrides) -> dict:
    cfg = {
        "users_file": str(tmp_path / "auth" / "users.yaml"),
        "session_hours": 8,
        "remember_days": 14,
        "remember_by_default": False,
        "max_failed_attempts": 5,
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


def _session_key(at: AppTest, key: str):
    try:
        return at.session_state[key]
    except KeyError:
        return None


def _encode_token(secret: bytes, payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(secret, b"tok:" + encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{sig}"


def _probe_script(
    tmp_path: Path,
    auth: dict,
    *,
    cookie_token: str | None = None,
    session_user=None,
    expires_at=None,
    logged_out: bool = False,
    auth_remember: bool = False,
    auth_pw_fp: str | None = None,
    active_project: str | None = None,
    cookie_project: str | None = None,
    call_logout: bool = False,
    call_login_remember: bool | None = None,
    login_project: str | None = None,
    call_sync_project: bool = False,
) -> Path:
    script = tmp_path / "session_cookie_probe.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "from utils import auth as auth_mod\n"
        "from utils import session_cookie as sc_mod\n"
        f"AUTH = {auth!r}\n"
        f"PROJECT_LABELS = {PROJECT_LABELS!r}\n"
        f"_COOKIE_TOKEN = {cookie_token!r}\n"
        "_orig_read = sc_mod.read_browser_cookie\n"
        "_orig_render = sc_mod.render_cookie_sync\n"
        "rendered_sync = []\n"
        "try:\n"
        "    sc_mod.read_browser_cookie = lambda name: _COOKIE_TOKEN if name == sc_mod.cookie_name(AUTH) else None\n"
        "    sc_mod.render_cookie_sync = lambda pending: rendered_sync.append(dict(pending))\n"
        "    st.session_state['rendered_sync'] = rendered_sync\n"
        "    st.session_state['probe_returned'] = None\n"
        f"    _LOGGED_OUT = {logged_out!r}\n"
        "    if _LOGGED_OUT:\n"
        "        st.session_state['_session_logged_out'] = True\n"
        f"    _SESSION_USER = {session_user!r}\n"
        "    if _SESSION_USER is not None:\n"
        "        st.session_state['auth_user'] = _SESSION_USER\n"
        f"    _EXPIRES_AT = {expires_at!r}\n"
        "    if _EXPIRES_AT is not None:\n"
        "        st.session_state['auth_expires_at'] = _EXPIRES_AT\n"
        f"    _AUTH_REMEMBER = {auth_remember!r}\n"
        "    if _AUTH_REMEMBER:\n"
        "        st.session_state['auth_remember'] = True\n"
        f"    _AUTH_PW_FP = {auth_pw_fp!r}\n"
        "    if _AUTH_PW_FP is not None:\n"
        "        st.session_state['auth_pw_fp'] = _AUTH_PW_FP\n"
        f"    _ACTIVE_PROJECT = {active_project!r}\n"
        "    if _ACTIVE_PROJECT is not None:\n"
        "        st.session_state['active_project'] = _ACTIVE_PROJECT\n"
        f"    _COOKIE_PROJECT = {cookie_project!r}\n"
        "    if _COOKIE_PROJECT is not None:\n"
        "        st.session_state['_cookie_project'] = _COOKIE_PROJECT\n"
        "    st.session_state['auth_settings'] = AUTH\n"
        f"    _CALL_LOGIN_REMEMBER = {call_login_remember!r}\n"
        f"    _LOGIN_PROJECT = {login_project!r}\n"
        "    if _CALL_LOGIN_REMEMBER is not None:\n"
        "        acct = auth_mod.current_account(AUTH, 'ra1')\n"
        "        auth_mod.login_session(acct, AUTH, project_id=_LOGIN_PROJECT, remember=_CALL_LOGIN_REMEMBER)\n"
        f"    _CALL_LOGOUT = {call_logout!r}\n"
        "    if _CALL_LOGOUT:\n"
        "        auth_mod.logout()\n"
        f"    _CALL_SYNC_PROJECT = {call_sync_project!r}\n"
        "    if _CALL_SYNC_PROJECT:\n"
        "        auth_mod._sync_remembered_project_cookie(AUTH)\n"
        "    else:\n"
        "        user = auth_mod.require_login(AUTH, PROJECT_LABELS)\n"
        "        st.session_state['probe_returned'] = user\n"
        "finally:\n"
        "    sc_mod.read_browser_cookie = _orig_read\n"
        "    sc_mod.render_cookie_sync = _orig_render\n",
        encoding="utf-8",
    )
    return script


def _run(script: Path) -> AppTest:
    at = AppTest.from_file(str(script), default_timeout=60)
    at.run()
    assert not at.exception, [str(exc.value) for exc in at.exception]
    return at


# ---------------------------------------------------------------------------
# Crypto and token contract tests
# ---------------------------------------------------------------------------


def test_token_round_trip_excludes_password_and_creates_0600_secret(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    pw_hash = load_users(auth)["ra1"]["password_hash"]
    now = 1_800_000_000.0
    exp = now + 7 * 86400

    token = session_cookie.create_session_token(
        auth,
        username="ra1",
        project_id="longevity",
        expires_at=exp,
        password_hash=pw_hash,
        now=now,
    )

    assert PASSWORD not in token
    assert pw_hash not in token
    decoded_raw = base64.urlsafe_b64decode(
        token.split(".", 1)[0] + "=" * (-len(token.split(".", 1)[0]) % 4)
    ).decode("utf-8")
    assert PASSWORD not in decoded_raw
    assert pw_hash not in decoded_raw

    secret_file = session_cookie.secret_path(auth)
    assert secret_file.exists()
    mode = stat.S_IMODE(secret_file.stat().st_mode)
    assert mode == 0o600

    payload = session_cookie.verify_session_token(auth, token, now=now + 10)
    assert payload is not None
    assert payload["u"] == "ra1"
    assert payload["p"] == "longevity"
    assert payload["exp"] == int(exp)
    assert payload["v"] == session_cookie.TOKEN_VERSION
    assert len(payload["pf"]) == 16


def test_verify_does_not_create_secret_when_missing(tmp_path):
    auth = _auth(tmp_path)
    fake_secret = b"0" * 64
    token = _encode_token(
        fake_secret,
        {
            "v": 1,
            "u": "ra1",
            "p": "longevity",
            "exp": int(time.time()) + 3600,
            "pf": "a" * 16,
            "n": "1" * 16,
        },
    )
    assert session_cookie.verify_session_token(auth, token) is None
    assert not session_cookie.secret_path(auth).exists()


def test_verify_rejects_tamper_wrong_secret_expiry_and_malformed_tokens(tmp_path):
    auth = _auth(tmp_path)
    now = 1_800_000_000.0
    secret = session_cookie.get_or_create_secret(auth)
    valid_pf = session_cookie.password_fingerprint(secret, "hash-a")
    good_exp = int(now + 3600)

    good = session_cookie.create_session_token(
        auth,
        username="ra1",
        project_id="longevity",
        expires_at=good_exp,
        password_hash="hash-a",
        now=now,
    )
    encoded, sig = good.rsplit(".", 1)
    bad_sig = encoded + "." + ("0" if sig[0] != "0" else "1") + sig[1:]
    tampered_payload = base64.urlsafe_b64encode(
        json.dumps(
            {
                "v": 1,
                "u": "admin1",
                "p": "longevity",
                "exp": good_exp,
                "pf": valid_pf,
                "n": "2" * 16,
            },
            separators=(",", ":"),
        ).encode("utf-8")
    ).decode("ascii").rstrip("=")

    bad_version = _encode_token(
        secret,
        {"v": 2, "u": "ra1", "p": "longevity", "exp": good_exp, "pf": valid_pf, "n": "1" * 16},
    )
    float_version = _encode_token(
        secret,
        {"v": 1.0, "u": "ra1", "p": "longevity", "exp": good_exp, "pf": valid_pf, "n": "1" * 16},
    )
    bool_version = _encode_token(
        secret,
        {"v": True, "u": "ra1", "p": "longevity", "exp": good_exp, "pf": valid_pf, "n": "1" * 16},
    )
    missing_nonce = _encode_token(
        secret,
        {"v": 1, "u": "ra1", "p": "longevity", "exp": good_exp, "pf": valid_pf},
    )
    extra_key = _encode_token(
        secret,
        {
            "v": 1,
            "u": "ra1",
            "p": "longevity",
            "exp": good_exp,
            "pf": valid_pf,
            "n": "1" * 16,
            "role": "admin",
        },
    )
    too_far_future = _encode_token(
        secret,
        {
            "v": 1,
            "u": "ra1",
            "p": "longevity",
            "exp": int(now + 15 * 86400),
            "pf": valid_pf,
            "n": "1" * 16,
        },
    )
    wrong_secret = _encode_token(
        b"wrong-secret-key",
        {"v": 1, "u": "ra1", "p": "longevity", "exp": good_exp, "pf": valid_pf, "n": "1" * 16},
    )
    oversized_token = ("A" * 4097) + "." + ("0" * 64)

    for candidate in (
        "",
        "not-a-token",
        bad_sig,
        f"{tampered_payload}.{sig}",
        bad_version,
        float_version,
        bool_version,
        missing_nonce,
        extra_key,
        too_far_future,
        wrong_secret,
        oversized_token,
    ):
        assert session_cookie.verify_session_token(auth, candidate, now=now) is None

    assert session_cookie.verify_session_token(auth, good, now=good_exp + 1) is None


def test_read_secret_rejects_whitespace_only_file(tmp_path):
    auth = _auth(tmp_path)
    spath = session_cookie.secret_path(auth)
    spath.parent.mkdir(parents=True, exist_ok=True)
    spath.write_bytes(b"   \n")
    assert session_cookie.read_secret(auth) is None


def test_remember_days_bounds_and_disable(tmp_path):
    assert session_cookie.remember_days(_auth(tmp_path, remember_days=0)) == 0
    assert session_cookie.remember_days(_auth(tmp_path, remember_days=-5)) == 0
    assert session_cookie.remember_days(_auth(tmp_path, remember_days=True)) == 0
    assert session_cookie.remember_days(_auth(tmp_path, remember_days="bad")) == 0
    assert session_cookie.remember_days(_auth(tmp_path, remember_days=365)) == 90

    disabled = _auth(tmp_path, remember_days=0)
    with pytest.raises(ValueError, match="disabled"):
        session_cookie.create_session_token(
            disabled,
            username="ra1",
            project_id="longevity",
            expires_at=time.time() + 3600,
            password_hash="hash-a",
        )
    enabled = _auth(tmp_path, remember_days=14)
    token = session_cookie.create_session_token(
        enabled,
        username="ra1",
        project_id="longevity",
        expires_at=time.time() + 3600,
        password_hash="hash-a",
    )
    assert session_cookie.verify_session_token(disabled, token) is None


def test_cookie_name_isolates_distinct_users_files(tmp_path):
    a = _auth(tmp_path / "one")
    b = _auth(tmp_path / "two")
    name_a = session_cookie.cookie_name(a)
    name_b = session_cookie.cookie_name(b)
    assert session_cookie.COOKIE_NAME_RE.fullmatch(name_a)
    assert session_cookie.COOKIE_NAME_RE.fullmatch(name_b)
    assert name_a != name_b


def test_password_reset_invalidates_fingerprint_check(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    old_hash = load_users(auth)["ra1"]["password_hash"]
    token = session_cookie.create_session_token(
        auth,
        username="ra1",
        project_id="longevity",
        expires_at=time.time() + 3600,
        password_hash=old_hash,
    )
    payload = session_cookie.verify_session_token(auth, token)
    assert payload is not None

    reset_password(auth, "ra1", "brand-new-password-2")
    new_hash = load_users(auth)["ra1"]["password_hash"]
    secret = session_cookie.get_or_create_secret(auth)
    assert payload["pf"] != session_cookie.password_fingerprint(secret, new_hash)


def test_html_builders_validate_inputs_and_set_security_attributes(tmp_path):
    auth = _auth(tmp_path)
    cname = session_cookie.cookie_name(auth)
    now = 1_800_000_000.0
    exp = now + 3600
    token = session_cookie.create_session_token(
        auth,
        username="ra1",
        project_id="longevity",
        expires_at=exp,
        password_hash="hash-a",
        now=now,
    )

    set_html = session_cookie.build_set_cookie_html(cname, token, exp, now=now)
    assert cname in set_html
    assert token in set_html
    assert "SameSite=Lax" in set_html
    assert "window.parent.location.protocol === 'https:' ? '; Secure' : ''" in set_html
    assert "Max-Age=" in set_html

    clear_html = session_cookie.build_clear_cookie_html(cname)
    assert cname in clear_html
    assert "Max-Age=0" in clear_html
    assert "SameSite=Lax" in clear_html
    assert "window.parent.location.protocol === 'https:' ? '; Secure' : ''" in clear_html

    with pytest.raises(ValueError, match="Invalid session cookie name"):
        session_cookie.build_clear_cookie_html("bad;name")
    with pytest.raises(ValueError, match="Invalid session cookie name"):
        session_cookie.build_set_cookie_html("bad;name", token, exp, now=now)
    with pytest.raises(ValueError, match="Invalid session cookie token"):
        session_cookie.build_set_cookie_html(cname, "bad';alert(1)//", exp, now=now)
    with pytest.raises(ValueError, match="future"):
        session_cookie.build_set_cookie_html(cname, token, now - 10, now=now)


def test_read_browser_cookie_handles_missing_and_present_values(monkeypatch):
    import streamlit as st

    class _FakeContext:
        def __init__(self, cookies):
            self.cookies = cookies

    monkeypatch.setattr(st, "context", _FakeContext({"neuconn_session_01234567": "tok"}))
    assert session_cookie.read_browser_cookie("neuconn_session_01234567") == "tok"
    assert session_cookie.read_browser_cookie("neuconn_session_89abcdef") is None

    monkeypatch.setattr(st, "context", _FakeContext({"neuconn_session_01234567": ""}))
    assert session_cookie.read_browser_cookie("neuconn_session_01234567") is None


# ---------------------------------------------------------------------------
# Real-Streamlit AppTest coverage
# ---------------------------------------------------------------------------


def _mint_for(auth: dict, username: str, project_id: str, expires_at: float) -> str:
    pw_hash = load_users(auth)[username]["password_hash"]
    return session_cookie.create_session_token(
        auth,
        username=username,
        project_id=project_id,
        expires_at=expires_at,
        password_hash=pw_hash,
    )


def test_apptest_restores_valid_cookie_without_extending_expiry(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    expires_at = float(int(time.time()) + 5 * 86400)
    token = _mint_for(auth, "ra1", "longevity", expires_at)

    at = _run(_probe_script(tmp_path, auth, cookie_token=token))

    returned = at.session_state["probe_returned"]
    assert returned["username"] == "ra1"
    assert at.session_state["auth_user"]["username"] == "ra1"
    assert at.session_state["active_project"] == "longevity"
    assert at.session_state["auth_expires_at"] == expires_at
    assert at.session_state["auth_remember"] is True
    assert at.session_state["rendered_sync"] == []
    events = [row["event"] for row in _audit_events(auth)]
    assert "session_restored" in events


@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda auth: set_disabled(auth, "ra1", True), "account_disabled"),
        (lambda auth: _delete(auth), "account_missing"),
        (lambda auth: _set_field(auth, role="viewer"), "invalid_role"),
        (lambda auth: _set_field(auth, projects="longevity"), "malformed_projects"),
        (lambda auth: reset_password(auth, "ra1", "new-synthetic-pass-2"), "password_changed"),
    ],
)
def test_apptest_invalid_cookie_account_drops_and_clears_cookie(tmp_path, mutate, reason):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    token = _mint_for(auth, "ra1", "longevity", time.time() + 3600)
    mutate(auth)

    at = _run(_probe_script(tmp_path, auth, cookie_token=token))

    assert at.session_state["probe_returned"] is None
    assert _session_key(at, "auth_user") is None
    assert _session_key(at, "_session_logged_out") is True
    assert at.session_state["rendered_sync"] == [
        {"action": "clear", "name": session_cookie.cookie_name(auth)}
    ]
    denied = [row for row in _audit_events(auth) if row["event"] == "session_denied"]
    assert len(denied) == 1
    assert denied[0]["reason"] == reason


def test_apptest_logout_prevents_immediate_cookie_restore_and_clears_cookie(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    token = _mint_for(auth, "ra1", "longevity", time.time() + 3600)
    stale_user = {
        "username": "ra1",
        "display_name": "ra1",
        "role": "ra",
        "projects": ["longevity"],
        "disabled": False,
        "permissions": [],
    }

    at = _run(
        _probe_script(
            tmp_path,
            auth,
            cookie_token=token,
            session_user=stale_user,
            expires_at=time.time() + 3600,
            auth_remember=True,
            call_logout=True,
        )
    )

    assert at.session_state["probe_returned"] is None
    assert _session_key(at, "auth_user") is None
    assert _session_key(at, "_session_logged_out") is True
    assert at.session_state["rendered_sync"] == [
        {"action": "clear", "name": session_cookie.cookie_name(auth)}
    ]


def test_apptest_unremembered_login_only_clears_when_stale_cookie_exists(tmp_path):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])

    clean = _run(
        _probe_script(
            tmp_path,
            auth,
            cookie_token=None,
            call_login_remember=False,
            login_project="longevity",
        )
    )
    assert clean.session_state["probe_returned"]["username"] == "ra1"
    assert clean.session_state["rendered_sync"] == []

    stale_token = _mint_for(auth, "ra1", "longevity", time.time() + 3600)
    with_stale = _run(
        _probe_script(
            tmp_path,
            auth,
            cookie_token=stale_token,
            call_login_remember=False,
            login_project="longevity",
        )
    )
    assert with_stale.session_state["probe_returned"]["username"] == "ra1"
    assert with_stale.session_state["rendered_sync"] == [
        {"action": "clear", "name": session_cookie.cookie_name(auth)}
    ]


def test_apptest_open_remembered_session_revoked_by_password_reset_and_secret_rotation(
    tmp_path,
):
    auth = _auth(tmp_path)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity", "loneliness"])
    pw_hash = load_users(auth)["ra1"]["password_hash"]
    secret = session_cookie.get_or_create_secret(auth)
    old_pf = session_cookie.password_fingerprint(secret, pw_hash)
    stale_user = {
        "username": "ra1",
        "display_name": "ra1",
        "role": "ra",
        "projects": ["longevity", "loneliness"],
        "disabled": False,
        "permissions": [],
    }
    expires_at = float(int(time.time()) + 5 * 86400)

    # 1. Password reset revokes an open remembered session on require_login().
    reset_password(auth, "ra1", "new-synthetic-pass-2")
    at_req = _run(
        _probe_script(
            tmp_path,
            auth,
            session_user=stale_user,
            expires_at=expires_at,
            auth_remember=True,
            auth_pw_fp=old_pf,
            active_project="longevity",
            cookie_project="longevity",
        )
    )
    assert at_req.session_state["probe_returned"] is None
    assert _session_key(at_req, "auth_user") is None
    assert at_req.session_state["rendered_sync"] == [
        {"action": "clear", "name": session_cookie.cookie_name(auth)}
    ]
    denied = [row for row in _audit_events(auth) if row["event"] == "session_denied"]
    assert denied[-1]["reason"] == "password_changed"

    # 2. Password reset blocks _sync_remembered_project_cookie() from re-minting.
    at_sync = _run(
        _probe_script(
            tmp_path,
            auth,
            session_user=stale_user,
            expires_at=expires_at,
            auth_remember=True,
            auth_pw_fp=old_pf,
            active_project="loneliness",
            cookie_project="longevity",
            call_sync_project=True,
        )
    )
    assert _session_key(at_sync, "auth_user") is None
    assert at_sync.session_state["rendered_sync"] == [
        {"action": "clear", "name": session_cookie.cookie_name(auth)}
    ]

    # 3. Missing/rotated secret revokes the open remembered session.
    session_cookie.secret_path(auth).unlink()
    at_secret = _run(
        _probe_script(
            tmp_path,
            auth,
            session_user=stale_user,
            expires_at=expires_at,
            auth_remember=True,
            auth_pw_fp=old_pf,
            active_project="longevity",
            cookie_project="longevity",
        )
    )
    assert at_secret.session_state["probe_returned"] is None
    assert _session_key(at_secret, "auth_user") is None
    denied_after_secret = [
        row for row in _audit_events(auth) if row["event"] == "session_denied"
    ]
    assert denied_after_secret[-1]["reason"] == "secret_unavailable"


def test_apptest_sync_project_handles_shortened_remember_days_and_subsecond_expiry(
    tmp_path,
):
    auth = _auth(tmp_path, remember_days=7)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity", "loneliness"])
    pw_hash = load_users(auth)["ra1"]["password_hash"]
    secret = session_cookie.get_or_create_secret(auth)
    pf = session_cookie.password_fingerprint(secret, pw_hash)
    user = {
        "username": "ra1",
        "display_name": "ra1",
        "role": "ra",
        "projects": ["longevity", "loneliness"],
        "disabled": False,
        "permissions": [],
    }

    # Lowered remember_days (session had 12d left while policy is now 7d): caps cleanly.
    at_capped = _run(
        _probe_script(
            tmp_path,
            auth,
            session_user=user,
            expires_at=time.time() + 12 * 86400,
            auth_remember=True,
            auth_pw_fp=pf,
            active_project="loneliness",
            cookie_project="longevity",
            call_sync_project=True,
        )
    )
    assert len(at_capped.session_state["rendered_sync"]) == 1
    assert at_capped.session_state["rendered_sync"][0]["action"] == "set"
    assert at_capped.session_state["auth_expires_at"] <= time.time() + 7 * 86400 + 5

    # Sub-second remaining TTL (now < expires_at < int(now) + 1): deterministic, no crash.
    sub_script = tmp_path / "subsecond_sync_probe.py"
    sub_script.write_text(
        "import sys, time\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "from utils import auth as auth_mod\n"
        "from utils import session_cookie as sc_mod\n"
        f"AUTH = {auth!r}\n"
        f"USER = {user!r}\n"
        f"PF = {pf!r}\n"
        "_orig_time = time.time\n"
        "_orig_render = sc_mod.render_cookie_sync\n"
        "rendered = []\n"
        "try:\n"
        "    time.time = lambda: 1_800_000_000.5\n"
        "    sc_mod.render_cookie_sync = lambda pending: rendered.append(dict(pending))\n"
        "    st.session_state['auth_user'] = USER\n"
        "    st.session_state['auth_settings'] = AUTH\n"
        "    st.session_state['auth_expires_at'] = 1_800_000_000.9\n"
        "    st.session_state['auth_remember'] = True\n"
        "    st.session_state['auth_pw_fp'] = PF\n"
        "    st.session_state['active_project'] = 'loneliness'\n"
        "    st.session_state['_cookie_project'] = 'longevity'\n"
        "    st.session_state['rendered_sync'] = rendered\n"
        "    auth_mod._sync_remembered_project_cookie(AUTH)\n"
        "finally:\n"
        "    time.time = _orig_time\n"
        "    sc_mod.render_cookie_sync = _orig_render\n",
        encoding="utf-8",
    )
    at_sub = _run(sub_script)
    assert at_sub.session_state["rendered_sync"] == []


def test_apptest_failed_remember_mint_falls_back_to_session_hours(tmp_path, monkeypatch):
    from utils import auth as auth_mod

    auth = _auth(tmp_path, session_hours=8, remember_days=14)
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])

    def _boom(*args, **kwargs):
        raise OSError("read-only auth directory")

    monkeypatch.setattr(session_cookie, "create_session_token", _boom)
    script = tmp_path / "failed_mint_probe.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "from utils import auth as auth_mod\n"
        f"AUTH = {auth!r}\n"
        "acct = auth_mod.current_account(AUTH, 'ra1')\n"
        "auth_mod.login_session(acct, AUTH, project_id='longevity', remember=True)\n",
        encoding="utf-8",
    )
    before = time.time()
    at = _run(script)
    assert _session_key(at, "auth_remember") is False
    assert _session_key(at, "auth_pw_fp") is None
    assert _session_key(at, "_pending_session_cookie") is None
    assert at.session_state["auth_expires_at"] < before + 9 * 3600
    assert auth_mod.user_role(at.session_state["auth_user"]) == "ra"


def test_apptest_remember_days_zero_clears_stale_cookie(tmp_path):
    enabled = _auth(tmp_path, remember_days=14)
    disabled = _auth(tmp_path, remember_days=0)
    create_user(enabled, "ra1", PASSWORD, role="ra", projects=["longevity"])
    stale_token = _mint_for(enabled, "ra1", "longevity", time.time() + 3600)

    at = _run(_probe_script(tmp_path, disabled, cookie_token=stale_token))

    assert at.session_state["probe_returned"] is None
    assert _session_key(at, "auth_user") is None
    assert at.session_state["rendered_sync"] == [
        {"action": "clear", "name": session_cookie.cookie_name(disabled)}
    ]


def _delete(auth: dict) -> None:
    users = load_users(auth)
    users.pop("ra1", None)
    save_users(auth, users)


def _set_field(auth: dict, **fields) -> None:
    users = load_users(auth)
    users["ra1"].update(fields)
    save_users(auth, users)
