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


def _load_review_commit_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("review_commit_unit", str(PAGE))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _render_identity_script(
    tmp_path: Path, job, identity, user, *, session: str = "ses-01"
) -> Path:
    config = tmp_path / "identity_panel_config.json"
    config.write_text(
        json.dumps(
            {
                "job": {
                    "job_id": Path(job).name,
                    "subject": SUBJECT,
                    "session": session,
                },
                "job_dir": str(job),
                "identity": identity,
                "user": user,
            }
        ),
        encoding="utf-8",
    )
    script = tmp_path / "render_identity_panel.py"
    script.write_text(
        "import importlib.util\n"
        "import json\n"
        "import sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "from utils.projects import get_project\n"
        f"spec = importlib.util.spec_from_file_location('review_commit_page', {str(PAGE)!r})\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "sys.modules['review_commit_page'] = mod\n"
        "spec.loader.exec_module(mod)\n"
        f"cfg = json.loads(Path({str(config)!r}).read_text(encoding='utf-8'))\n"
        "mod._render_identity(\n"
        "    cfg['identity'],\n"
        "    cfg['user'],\n"
        "    project=get_project('longevity'),\n"
        "    job=cfg['job'],\n"
        "    job_dir=Path(cfg['job_dir']),\n"
        ")\n",
        encoding="utf-8",
    )
    return script


def test_identity_key_mismatch_detector_covers_worker_and_legacy_reasons():
    mod = _load_review_commit_module()
    worker_reason = (
        "DICOM identity hash differs from the stored key "
        "(possible name spelling/ID change). T1 image check passed; "
        "verify the DICOM identifiers."
    )
    assert mod._identity_key_mismatch(
        {"code": "identity_stored_key_mismatch", "reason": worker_reason}
    )
    assert mod._identity_key_mismatch({"reason": worker_reason})
    assert mod._identity_key_mismatch(
        {
            "status": "fail",
            "reason": "DICOM patient identifier differs from the stored identity for this subject.",
        }
    )
    assert mod._identity_key_mismatch({"reason": "Verify the stored identity key."})

    assert not mod._identity_key_mismatch(
        {"status": "fail", "reason": "Best NMI 1.010 < fail threshold 1.080."}
    )
    assert not mod._identity_key_mismatch(
        {
            "status": "fail",
            "code": "identity_duplicate_session",
            "reason": "This T1w is identical to the ses-01 scan already in BIDS.",
        }
    )
    assert not mod._identity_key_mismatch(
        {
            "status": "fail",
            "code": "identity_duplicate_session",
            "reason": "Identity key updated by admin1: duplicate session remains blocked.",
        }
    )
    assert not mod._identity_key_mismatch(
        {
            "status": "warn",
            "code": "identity_t1_warn",
            "reason": "Identity key updated by ra1: spelling reviewed. Best NMI 1.100.",
        }
    )
    assert not mod._identity_key_mismatch(
        {
            "status": "fail",
            "code": "identity_t1_low",
            "reason": "Identity key updated by admin1: reviewed low score. Best NMI 1.010.",
        }
    )
    assert not mod._identity_key_mismatch(
        {
            "status": "unavailable",
            "code": "identity_t1_unavailable",
            "reason": "T1 identity registration could not be completed; admin review required.",
        }
    )


def _committable_key_mismatch_job(
    project,
    identity: dict,
    *,
    session: str = "ses-01",
    data_checks: dict | None = None,
):
    from tests.ingest.test_commit import _make_job

    job, _ = _make_job(project, subject=SUBJECT, session=session)
    payload_path = job_paths(job)["series_json"]
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    payload["series"][0]["identity_hash"] = NEW_HASH
    payload_path.write_text(json.dumps(payload), encoding="utf-8")
    (job / "data_checks.json").write_text(
        json.dumps(data_checks if data_checks is not None else {"status": "pass"}),
        encoding="utf-8",
    )
    job_paths(job)["identity_json"].write_text(
        json.dumps(identity), encoding="utf-8"
    )
    save_identity_registry(
        Path(project.identity_dir) / f"{SUBJECT}.json", SUBJECT, OLD_HASH
    )
    return job


def _admin_session_user() -> dict:
    return {
        "username": "admin1",
        "display_name": "admin1",
        "role": "admin",
        "projects": ["longevity"],
        "disabled": False,
        "permissions": [],
    }


def test_identity_key_update_resolves_legacy_fail_and_allows_ra_commit(
    temp_project, tmp_path
):
    from utils.bids_commit import commit_job
    from utils.identity_cases import (
        build_identity_cases,
        record_case_decision,
        required_identity_cases,
    )

    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    identity = {
        "status": "fail",
        "best_score": 1.26,
        "threshold_pass": 1.12,
        "threshold_warn": 1.08,
        "reason": "DICOM patient identifier differs from the stored identity for this subject.",
        "pairs": [],
    }
    job = _committable_key_mismatch_job(temp_project, identity)
    prior_case = next(
        case
        for case in build_identity_cases(temp_project, job_id=job.name)
        if case["job_id"] == job.name
    )
    record_case_decision(
        temp_project,
        prior_case,
        "confirmed_same",
        "Prior review before updating stored identity key",
        {"username": "admin1", "role": "admin"},
    )

    at = AppTest.from_file(
        str(_render_identity_script(tmp_path, job, identity, _session_user())),
        default_timeout=60,
    )
    at.run()
    assert not at.exception, [str(exc.value) for exc in at.exception]
    _click_update(at, job)

    registry = Path(temp_project.identity_dir) / f"{SUBJECT}.json"
    assert load_identity_registry(registry) == {SUBJECT: NEW_HASH}
    updated = json.loads(job_paths(job)["identity_json"].read_text(encoding="utf-8"))
    assert updated["status"] == "pass"
    assert updated["code"] == ""
    assert required_identity_cases(temp_project, job.name) == []

    manifest = commit_job(
        temp_project, job, SUBJECT, "ses-01", "ra1", is_admin=False
    )
    assert manifest["targets"]


def test_duplicate_session_with_stored_key_mismatch_keeps_fail_and_allows_identity_confirm_key_update(
    temp_project, tmp_path
):
    import pytest

    from utils.bids_commit import CommitError, commit_job

    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    create_user(auth, "ra_plain", PASSWORD, role="ra", projects=["longevity"])
    create_user(auth, "analyst_plain", PASSWORD, role="analyst", projects=["longevity"])
    create_user(auth, "admin1", PASSWORD, role="admin", projects=["longevity"])
    ref_path = (
        temp_project.bids_dir / SUBJECT / "ses-01" / "anat" / f"{SUBJECT}_ses-01_run-01_T1w.nii.gz"
    )
    identity = {
        "status": "fail",
        "code": "identity_stored_key_mismatch",
        "best_score": 2.0,
        "threshold_pass": 1.12,
        "threshold_warn": 1.08,
        "reason": (
            "DICOM identity hash differs from the stored key "
            "(possible name spelling/ID change). T1 image check did not pass; "
            "administrator or authorized identity reviewer review required."
        ),
        "pairs": [{"reference_t1": str(ref_path), "score": 2.0}],
    }
    job = _committable_key_mismatch_job(temp_project, identity, session="ses-02")
    registry = Path(temp_project.identity_dir) / f"{SUBJECT}.json"

    # Plain RA and plain analyst without identity_confirm stay strictly blocked.
    for plain_user in ("ra_plain", "analyst_plain"):
        with pytest.raises(PermissionError, match="identity reviewer"):
            save_identity_registry(
                registry,
                SUBJECT,
                NEW_HASH,
                actor=plain_user,
                project_id=temp_project.id,
                require_identity_confirm=True,
            )
    assert load_identity_registry(registry) == {SUBJECT: OLD_HASH}

    # Stale-session defense: rendered with identity_confirm, revoked before click.
    at_revoked = AppTest.from_file(
        str(
            _render_identity_script(
                tmp_path, job, identity, _session_user(), session="ses-02"
            )
        ),
        default_timeout=60,
    )
    at_revoked.run()
    assert not at_revoked.exception, [str(exc.value) for exc in at_revoked.exception]
    assert any("duplicate-session failure active" in str(item.value) for item in at_revoked.warning)
    set_permissions(auth, "ra1", [])
    _click_update(at_revoked, job)
    assert any("no longer authorized" in str(item.value) for item in at_revoked.error)
    assert load_identity_registry(registry) == {SUBJECT: OLD_HASH}
    assert not (Path(job) / "identity_key_update.json").exists()
    assert json.loads(job_paths(job)["identity_json"].read_text(encoding="utf-8")) == identity

    # Restore identity_confirm: RA may update stored key, but duplicate stays fail.
    set_permissions(auth, "ra1", ["identity_confirm"])
    at_ra = AppTest.from_file(
        str(
            _render_identity_script(
                tmp_path, job, identity, _session_user(), session="ses-02"
            )
        ),
        default_timeout=60,
    )
    at_ra.run()
    assert not at_ra.exception, [str(exc.value) for exc in at_ra.exception]
    assert any("duplicate-session failure active" in str(item.value) for item in at_ra.warning)
    _click_update(at_ra, job)
    assert load_identity_registry(registry) == {SUBJECT: NEW_HASH}
    record = json.loads((Path(job) / "identity_key_update.json").read_text(encoding="utf-8"))
    assert record["actor"] == "ra1"
    assert record["role"] == "ra"
    assert record["resolved_t1_status"] == "fail"
    assert record["resolved_t1_code"] == "identity_duplicate_session"
    updated = json.loads(job_paths(job)["identity_json"].read_text(encoding="utf-8"))
    assert updated["status"] == "fail"
    assert updated["code"] == "identity_duplicate_session"
    with pytest.raises(CommitError, match="T1 identity check failed"):
        commit_job(temp_project, job, SUBJECT, "ses-02", "ra1", is_admin=False)


def test_identity_key_update_keeps_low_nmi_fail_and_allows_identity_confirm(
    temp_project, tmp_path
):
    import pytest

    from utils.bids_commit import CommitError, commit_job

    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    create_user(auth, "ra_plain", PASSWORD, role="ra", projects=["longevity"])
    identity = {
        "status": "fail",
        "code": "identity_stored_key_mismatch",
        "best_score": 1.01,
        "threshold_pass": 1.12,
        "threshold_warn": 1.08,
        "reason": (
            "DICOM identity hash differs from the stored key "
            "(possible name spelling/ID change). T1 image check did not pass; "
            "administrator or authorized identity reviewer review required."
        ),
        "pairs": [],
    }
    job = _committable_key_mismatch_job(temp_project, identity)
    registry = Path(temp_project.identity_dir) / f"{SUBJECT}.json"

    with pytest.raises(PermissionError, match="identity reviewer"):
        save_identity_registry(
            registry,
            SUBJECT,
            NEW_HASH,
            actor="ra_plain",
            project_id=temp_project.id,
            require_identity_confirm=True,
        )

    at_ra = AppTest.from_file(
        str(_render_identity_script(tmp_path, job, identity, _session_user())),
        default_timeout=60,
    )
    at_ra.run()
    assert not at_ra.exception, [str(exc.value) for exc in at_ra.exception]
    assert any("keeps the T1 failure active" in str(item.value) for item in at_ra.warning)
    _click_update(at_ra, job)
    assert load_identity_registry(registry) == {SUBJECT: NEW_HASH}
    record = json.loads((Path(job) / "identity_key_update.json").read_text(encoding="utf-8"))
    assert record["actor"] == "ra1"
    assert record["role"] == "ra"
    assert record["resolved_t1_status"] == "fail"
    assert record["resolved_t1_code"] == "identity_t1_low"
    updated = json.loads(job_paths(job)["identity_json"].read_text(encoding="utf-8"))
    assert updated["status"] == "fail"
    assert updated["code"] == "identity_t1_low"
    with pytest.raises(CommitError, match="T1 identity check failed"):
        commit_job(temp_project, job, SUBJECT, "ses-01", "ra1", is_admin=False)


def test_data_checks_fail_allows_identity_confirm_but_blocks_plain_or_disabled(
    temp_project, tmp_path
):
    import pytest

    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    create_user(auth, "ra_plain", PASSWORD, role="ra", projects=["longevity"])
    identity = {
        "status": "warn",
        "code": "identity_stored_key_mismatch",
        "best_score": 1.26,
        "threshold_pass": 1.12,
        "threshold_warn": 1.08,
        "reason": (
            "DICOM identity hash differs from the stored key "
            "(possible name spelling/ID change). T1 image check passed; "
            "verify the DICOM identifiers."
        ),
        "pairs": [],
    }
    failing_checks = {
        "status": "fail",
        "subject_id_match": False,
        "failures": ["DICOM PatientID does not match the target subject ID."],
    }
    job = _committable_key_mismatch_job(
        temp_project, identity, data_checks=failing_checks
    )
    registry = Path(temp_project.identity_dir) / f"{SUBJECT}.json"

    with pytest.raises(PermissionError, match="identity reviewer"):
        save_identity_registry(
            registry,
            SUBJECT,
            NEW_HASH,
            actor="ra_plain",
            project_id=temp_project.id,
            require_identity_confirm=True,
        )

    # Disabled account between render and click is denied.
    at_disabled = AppTest.from_file(
        str(_render_identity_script(tmp_path, job, identity, _session_user())),
        default_timeout=60,
    )
    at_disabled.run()
    assert not at_disabled.exception, [str(exc.value) for exc in at_disabled.exception]
    assert any("does not clear the DICOM check failure" in str(item.value) for item in at_disabled.warning)
    set_disabled(auth, "ra1", True)
    _click_update(at_disabled, job)
    assert any("no longer authorized" in str(item.value) for item in at_disabled.error)
    assert load_identity_registry(registry) == {SUBJECT: OLD_HASH}

    # Re-enable: authorized identity reviewer may update stored key; data_checks stay fail.
    set_disabled(auth, "ra1", False)
    at_ra = AppTest.from_file(
        str(_render_identity_script(tmp_path, job, identity, _session_user())),
        default_timeout=60,
    )
    at_ra.run()
    assert not at_ra.exception, [str(exc.value) for exc in at_ra.exception]
    _click_update(at_ra, job)
    assert load_identity_registry(registry) == {SUBJECT: NEW_HASH}
    record = json.loads((Path(job) / "identity_key_update.json").read_text(encoding="utf-8"))
    assert record["actor"] == "ra1"
    assert record["role"] == "ra"
    assert record["data_check_fail"] is True
    assert json.loads((job / "data_checks.json").read_text(encoding="utf-8"))["status"] == "fail"


def _review_commit_render_script(tmp_path: Path, job, user: dict, session: str = "ses-01") -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    config = tmp_path / "review_render_config.json"
    config.write_text(
        json.dumps(
            {
                "job_id": Path(job).name,
                "subject": SUBJECT,
                "session": session,
                "user": user,
            }
        ),
        encoding="utf-8",
    )
    script = tmp_path / "render_review_commit.py"
    script.write_text(
        "import importlib.util\n"
        "import json\n"
        "import sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(NEUCONN_APP)!r})\n"
        "import streamlit as st\n"
        "from utils.projects import auth_settings, get_project\n"
        "from utils.session_keys import SessionKey\n"
        f"cfg = json.loads(Path({str(config)!r}).read_text(encoding='utf-8'))\n"
        "project = get_project('longevity')\n"
        "st.session_state['active_project_obj'] = project\n"
        "st.session_state['current_user'] = cfg['user']\n"
        "st.session_state['auth_settings'] = auth_settings()\n"
        "st.session_state['config'] = {}\n"
        "key = SessionKey(project.id, cfg['subject'], cfg['session'])\n"
        "st.session_state['ingest_review_key'] = key\n"
        "st.session_state['ingest_review_pair'] = key.pair\n"
        "st.session_state['ingest_review_job'] = cfg['job_id']\n"
        "st.session_state['review_queue_filter'] = 'Needs review'\n"
        f"spec = importlib.util.spec_from_file_location('review_commit_full', {str(PAGE)!r})\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "sys.modules['review_commit_full'] = mod\n"
        "spec.loader.exec_module(mod)\n"
        "mod.render()\n",
        encoding="utf-8",
    )
    return script


def _resolve_all_open_cases(project, job, user):
    from utils.identity_cases import build_identity_cases, record_case_decision

    for case in build_identity_cases(project, job_id=job.name):
        if case.get("job_id") == job.name and case.get("status") in ("open", "escalated"):
            record_case_decision(
                project,
                case,
                "confirmed_same",
                "Verified image anatomy and acquisition metadata are consistent.",
                user,
            )


def _override_audit_rows(project) -> list[dict]:
    path = Path(project.audit_dir) / "commit_overrides.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_identity_confirm_ra_can_commit_with_audited_override_for_all_three_cases(
    temp_project, tmp_path
):
    import pytest

    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    user = _session_user()

    cases = [
        (
            "duplicate",
            "ses-02",
            {
                "status": "fail",
                "code": "identity_duplicate_session",
                "best_score": 2.0,
                "threshold_pass": 1.12,
                "threshold_warn": 1.08,
                "reason": "This T1w is identical to the ses-01 scan already in BIDS.",
                "pairs": [],
            },
            {"status": "pass"},
            "t1_fail_override",
            "t1_fail_reason",
            "Verified scan acquisition and metadata; intentional re-upload override.",
        ),
        (
            "low_nmi",
            "ses-01",
            {
                "status": "fail",
                "code": "identity_t1_low",
                "best_score": 1.01,
                "threshold_pass": 1.12,
                "threshold_warn": 1.08,
                "reason": "Best NMI 1.010 < fail threshold 1.080.",
                "pairs": [],
            },
            {"status": "pass"},
            "t1_fail_override",
            "t1_fail_reason",
            "Inspected anatomy overlay manually; override approved for import.",
        ),
        (
            "unavailable",
            "ses-01",
            {
                "status": "unavailable",
                "code": "identity_t1_unavailable",
                "best_score": None,
                "threshold_pass": 1.12,
                "threshold_warn": 1.08,
                "reason": "T1 identity registration could not be completed.",
                "pairs": [],
            },
            {"status": "pass"},
            "t1_unavail_override",
            "t1_unavail_reason",
            "Registration engine offline; verified session metadata manually.",
        ),
        (
            "data_fail",
            "ses-01",
            {
                "status": "pass",
                "code": "",
                "best_score": 1.25,
                "threshold_pass": 1.12,
                "threshold_warn": 1.08,
                "reason": "Best NMI 1.250 >= pass threshold 1.120.",
                "pairs": [],
            },
            {
                "status": "fail",
                "subject_id_match": False,
                "failures": ["DICOM PatientID does not match the target subject ID."],
            },
            "data_check_override",
            "data_override",
            "Verified scanner entry typo against study records; no identifiers recorded.",
        ),
    ]

    for idx, (label, session, identity, checks, cb_prefix, reason_prefix, note) in enumerate(cases):
        job = _committable_key_mismatch_job(
            temp_project, identity, session=session, data_checks=checks
        )
        _resolve_all_open_cases(temp_project, job, user)
        at = AppTest.from_file(
            str(_review_commit_render_script(tmp_path / label, job, user, session=session)),
            default_timeout=60,
        )
        at.run()
        assert not at.exception, (label, [str(exc.value) for exc in at.exception])
        at.checkbox(key=f"{cb_prefix}_{job.name}").set_value(True).run()
        at.text_area(key=f"{reason_prefix}_{job.name}").set_value(note).run()
        commit_btn = next(b for b in at.button if b.label == "Commit to BIDS")
        assert commit_btn.disabled is False, label
        commit_btn.click().run()
        assert not at.exception, (label, [str(exc.value) for exc in at.exception])
        assert any("Committed" in str(item.value) for item in at.success), (
            label, [str(item.value) for item in at.error]
        )
        manifest = json.loads((job / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["reviewer"] == "ra1"
        assert manifest["reviewer_role"] == "ra"
        assert note in manifest["override_reason"]
        # Mark prior committed job out of the way so next case targets cleanly.
        audit_rows = _override_audit_rows(temp_project)
        assert len(audit_rows) == idx + 1
        assert audit_rows[-1]["actor"] == "ra1"
        assert audit_rows[-1]["role"] == "ra"
        assert audit_rows[-1]["job_id"] == job.name
        assert note in audit_rows[-1]["override_reason"]


def test_review_commit_rejects_phi_and_stale_demotion_and_blocks_unresolved_override(
    temp_project, tmp_path
):
    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    user = _session_user()
    failing_checks = {
        "status": "fail",
        "subject_id_match": False,
        "failures": ["DICOM PatientID does not match the target subject ID."],
    }
    identity = {
        "status": "pass",
        "code": "",
        "best_score": 1.25,
        "threshold_pass": 1.12,
        "threshold_warn": 1.08,
        "reason": "Best NMI 1.250 >= pass threshold 1.120.",
        "pairs": [],
    }
    job = _committable_key_mismatch_job(
        temp_project, identity, session="ses-01", data_checks=failing_checks
    )

    # Unresolved identity case: identity_confirm RA must NOT see Administrator override.
    at_open = AppTest.from_file(
        str(_review_commit_render_script(tmp_path / "open_case", job, user)),
        default_timeout=60,
    )
    at_open.run()
    assert not at_open.exception, [str(exc.value) for exc in at_open.exception]
    assert any(
        "identity case(s) still require a decision" in str(item.value)
        for item in at_open.error
    )
    assert not any(
        cb.label == "Administrator override: commit despite unresolved identity cases"
        for cb in at_open.checkbox
    )
    commit_btn = next(b for b in at_open.button if b.label == "Commit to BIDS")
    assert commit_btn.disabled is True

    # Resolve open case, then test PHI rejection in override reason.
    _resolve_all_open_cases(temp_project, job, user)
    at_phi = AppTest.from_file(
        str(_review_commit_render_script(tmp_path / "phi", job, user)),
        default_timeout=60,
    )
    at_phi.run()
    assert not at_phi.exception, [str(exc.value) for exc in at_phi.exception]
    at_phi.checkbox(key=f"data_check_override_{job.name}").set_value(True).run()
    at_phi.text_area(key=f"data_override_{job.name}").set_value(
        "Birth date 1950-01-01 checked manually"
    ).run()
    next(b for b in at_phi.button if b.label == "Commit to BIDS").click().run()
    assert not at_phi.exception
    assert any("numeric identifiers" in str(item.value) or "birth dates" in str(item.value) for item in at_phi.error)
    assert not (temp_project.bids_dir / SUBJECT / "ses-01").exists()

    # Stale-session demotion between render and Commit to BIDS click.
    at_demoted = AppTest.from_file(
        str(_review_commit_render_script(tmp_path / "demoted", job, user)),
        default_timeout=60,
    )
    at_demoted.run()
    assert not at_demoted.exception
    at_demoted.checkbox(key=f"data_check_override_{job.name}").set_value(True).run()
    at_demoted.text_area(key=f"data_override_{job.name}").set_value(
        "Verified scanner entry typo against study records."
    ).run()
    set_permissions(auth, "ra1", [])
    next(b for b in at_demoted.button if b.label == "Commit to BIDS").click().run()
    assert any("no longer authorized" in str(item.value) for item in at_demoted.error)
    assert not (temp_project.bids_dir / SUBJECT / "ses-01").exists()
    assert _override_audit_rows(temp_project) == []
