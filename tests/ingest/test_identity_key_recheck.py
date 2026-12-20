"""Fresh-account recheck before a stored identity key is rewritten.

The Review & Commit panel is rendered from session state, so rendering it is
not proof of authority. These tests drive the real panel through a real
Streamlit run (``AppTest``) and change the account **between** the render and
the click, which is exactly the window a stale session would exploit.

Covered: a valid identity reviewer succeeds; a revoked ``identity_confirm``
grant, a revoked project assignment, a disabled account and a deleted account
are all refused with no registry and no job mutation.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from streamlit.testing.v1 import AppTest

from utils.auth import create_user, load_users, save_users, set_disabled
from utils.auth import set_permissions, set_projects
from utils.ingest_jobs import create_job, job_paths, update_job
from utils.projects import auth_settings
from utils.t1_identity import load_identity_registry, save_identity_registry

REPO_ROOT = Path(__file__).resolve().parents[2]
NEUCONN_APP = REPO_ROOT / "neuconn_app"
PAGE = REPO_ROOT / "neuconn_app" / "pages_ingest" / "02_review_commit.py"

PASSWORD = "identity-password-1"
SUBJECT = "sub-902"
OLD_HASH = "old-identity"
NEW_HASH = "new-identity"
REASON = "Stored key rebuilt from the reviewed DICOM identifiers."


def _panel_script(tmp_path: Path, job, identity, user) -> Path:
    config = tmp_path / "panel_config.json"
    config.write_text(
        json.dumps(
            {
                "job": {"subject": SUBJECT, "session": "ses-01"},
                "job_dir": str(job),
                "identity": identity,
                "user": user,
            }
        ),
        encoding="utf-8",
    )
    script = tmp_path / "identity_key_panel.py"
    script.write_text(
        "import importlib.util\n"
        "import json\n"
        "import sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "from utils.projects import get_project\n"
        f"spec = importlib.util.spec_from_file_location('review_commit_page', {str(PAGE)!r})\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "sys.modules['review_commit_page'] = mod\n"
        "spec.loader.exec_module(mod)\n"
        f"cfg = json.loads(Path({str(config)!r}).read_text(encoding='utf-8'))\n"
        "mod._render_identity_key_update(\n"
        "    get_project('longevity'),\n"
        "    cfg['job'],\n"
        "    Path(cfg['job_dir']),\n"
        "    cfg['identity'],\n"
        "    cfg['user'],\n"
        ")\n",
        encoding="utf-8",
    )
    return script


def _job(project):
    job = create_job(project, SUBJECT, "ses-01", "tester", "inbox")
    update_job(job, status="review_ready")
    payload = {
        "series": [
            {
                "series_uid": "series-1",
                "identity_hash": NEW_HASH,
                "mapping": {"action": "include", "suffix": "T1w"},
            }
        ]
    }
    job_paths(job)["series_json"].write_text(
        json.dumps(payload), encoding="utf-8"
    )
    save_identity_registry(
        Path(project.identity_dir) / f"{SUBJECT}.json", SUBJECT, OLD_HASH
    )
    return job


def _identity() -> dict:
    return {
        "status": "warn",
        "code": "identity_stored_key_mismatch",
        "reason": "Verify the stored identity key.",
        "best_score": 1.2,
        "threshold_pass": 1.12,
        "threshold_warn": 1.08,
    }


def _session_user() -> dict:
    """The session view the page was rendered with."""

    return {
        "username": "ra1",
        "display_name": "ra1",
        "role": "ra",
        "projects": ["longevity"],
        "disabled": False,
        "permissions": ["identity_confirm"],
    }


def _click_update(at: AppTest, job) -> AppTest:
    key = Path(job).name
    at.text_area(key=f"identity_key_reason_{key}").set_value(REASON)
    at.checkbox(key=f"identity_key_confirm_{key}").set_value(True)
    at.button(key=f"identity_key_button_{key}").click().run()
    return at


def _assert_untouched(project, job) -> None:
    registry = Path(project.identity_dir) / f"{SUBJECT}.json"
    assert load_identity_registry(registry) == {SUBJECT: OLD_HASH}
    assert not (Path(job) / "identity_key_update.json").exists()
    assert not job_paths(Path(job))["identity_json"].exists()


def test_valid_identity_reviewer_may_rewrite_the_stored_key(temp_project, tmp_path):
    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    job = _job(temp_project)

    at = AppTest.from_file(
        str(_panel_script(tmp_path, job, _identity(), _session_user())),
        default_timeout=60,
    )
    at.run()
    assert not at.exception, [str(exc.value) for exc in at.exception]
    _click_update(at, job)

    registry = Path(temp_project.identity_dir) / f"{SUBJECT}.json"
    assert load_identity_registry(registry) == {SUBJECT: NEW_HASH}
    record = json.loads((Path(job) / "identity_key_update.json").read_text())
    assert record["actor"] == "ra1"
    assert record["role"] == "ra"
    assert record["old_hash"] == OLD_HASH
    assert record["new_hash"] == NEW_HASH


def test_capability_revoked_between_render_and_click_is_denied(temp_project, tmp_path):
    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    job = _job(temp_project)

    at = AppTest.from_file(
        str(_panel_script(tmp_path, job, _identity(), _session_user())),
        default_timeout=60,
    )
    at.run()
    assert not at.exception, [str(exc.value) for exc in at.exception]

    set_permissions(auth, "ra1", [])
    _click_update(at, job)

    assert any("no longer authorized" in str(item.value) for item in at.error)
    _assert_untouched(temp_project, job)


def test_project_revoked_between_render_and_click_is_denied(temp_project, tmp_path):
    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    job = _job(temp_project)

    at = AppTest.from_file(
        str(_panel_script(tmp_path, job, _identity(), _session_user())),
        default_timeout=60,
    )
    at.run()
    assert not at.exception, [str(exc.value) for exc in at.exception]

    set_projects(auth, "ra1", [])
    _click_update(at, job)

    assert any("no longer authorized" in str(item.value) for item in at.error)
    _assert_untouched(temp_project, job)


def test_disabled_account_between_render_and_click_is_denied(temp_project, tmp_path):
    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    job = _job(temp_project)

    at = AppTest.from_file(
        str(_panel_script(tmp_path, job, _identity(), _session_user())),
        default_timeout=60,
    )
    at.run()
    assert not at.exception, [str(exc.value) for exc in at.exception]

    set_disabled(auth, "ra1", True)
    _click_update(at, job)

    assert any("no longer authorized" in str(item.value) for item in at.error)
    _assert_untouched(temp_project, job)


def test_deleted_account_between_render_and_click_is_denied(temp_project, tmp_path):
    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    job = _job(temp_project)

    at = AppTest.from_file(
        str(_panel_script(tmp_path, job, _identity(), _session_user())),
        default_timeout=60,
    )
    at.run()
    assert not at.exception, [str(exc.value) for exc in at.exception]

    users = load_users(auth)
    users.pop("ra1", None)
    save_users(auth, users)
    _click_update(at, job)

    assert any("no longer authorized" in str(item.value) for item in at.error)
    _assert_untouched(temp_project, job)


def test_account_without_the_capability_is_denied_on_the_first_click(
    temp_project, tmp_path
):
    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    job = _job(temp_project)
    user = _session_user()
    user["permissions"] = []

    at = AppTest.from_file(
        str(_panel_script(tmp_path, job, _identity(), user)), default_timeout=60
    )
    at.run()
    assert not at.exception, [str(exc.value) for exc in at.exception]
    _click_update(at, job)

    assert any("no longer authorized" in str(item.value) for item in at.error)
    _assert_untouched(temp_project, job)
