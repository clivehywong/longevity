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


def test_duplicate_session_with_stored_key_mismatch_blocked_for_ra(
    temp_project, tmp_path
):
    import pytest

    from utils.bids_commit import CommitError, commit_job

    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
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
            "administrator review required."
        ),
        "pairs": [{"reference_t1": str(ref_path), "score": 2.0}],
    }
    job = _committable_key_mismatch_job(temp_project, identity, session="ses-02")
    registry = Path(temp_project.identity_dir) / f"{SUBJECT}.json"
    key = Path(job).name

    # Non-admin RA with identity_confirm sees warning and disabled button.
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
    assert any("duplicate another session" in str(item.value) for item in at_ra.warning)
    at_ra.text_area(key=f"identity_key_reason_{key}").set_value(REASON)
    at_ra.checkbox(key=f"identity_key_confirm_{key}").set_value(True).run()
    assert at_ra.button(key=f"identity_key_button_{key}").disabled is True
    assert load_identity_registry(registry) == {SUBJECT: OLD_HASH}
    assert not (Path(job) / "identity_key_update.json").exists()
    with pytest.raises(CommitError, match="T1 identity check failed"):
        commit_job(temp_project, job, SUBJECT, "ses-02", "ra1", is_admin=False)

    # Stale-session defense: rendered as admin, demoted to RA before click.
    at_demoted = AppTest.from_file(
        str(
            _render_identity_script(
                tmp_path, job, identity, _admin_session_user(), session="ses-02"
            )
        ),
        default_timeout=60,
    )
    at_demoted.run()
    assert not at_demoted.exception, [str(exc.value) for exc in at_demoted.exception]
    users = load_users(auth)
    users["admin1"]["role"] = "ra"
    users["admin1"]["permissions"] = ["identity_confirm"]
    save_users(auth, users)
    _click_update(at_demoted, job)
    assert any("duplicate session" in str(item.value) for item in at_demoted.error)
    assert load_identity_registry(registry) == {SUBJECT: OLD_HASH}
    assert not (Path(job) / "identity_key_update.json").exists()
    assert json.loads(job_paths(job)["identity_json"].read_text(encoding="utf-8")) == identity

    # Restore admin role: admin update records registry but keeps duplicate hard-fail.
    users = load_users(auth)
    users["admin1"]["role"] = "admin"
    users["admin1"]["permissions"] = []
    save_users(auth, users)
    at_admin = AppTest.from_file(
        str(
            _render_identity_script(
                tmp_path, job, identity, _admin_session_user(), session="ses-02"
            )
        ),
        default_timeout=60,
    )
    at_admin.run()
    assert not at_admin.exception, [str(exc.value) for exc in at_admin.exception]
    _click_update(at_admin, job)
    assert load_identity_registry(registry) == {SUBJECT: NEW_HASH}
    updated = json.loads(job_paths(job)["identity_json"].read_text(encoding="utf-8"))
    assert updated["status"] == "fail"
    assert updated["code"] == "identity_duplicate_session"
    with pytest.raises(CommitError, match="T1 identity check failed"):
        commit_job(temp_project, job, SUBJECT, "ses-02", "ra1", is_admin=False)


def test_identity_key_update_keeps_low_nmi_blocked_for_ra(temp_project, tmp_path):
    import pytest

    from utils.bids_commit import CommitError, commit_job

    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    create_user(auth, "admin1", PASSWORD, role="admin", projects=["longevity"])
    identity = {
        "status": "fail",
        "code": "identity_stored_key_mismatch",
        "best_score": 1.01,
        "threshold_pass": 1.12,
        "threshold_warn": 1.08,
        "reason": (
            "DICOM identity hash differs from the stored key "
            "(possible name spelling/ID change). T1 image check did not pass; "
            "administrator review required."
        ),
        "pairs": [],
    }
    job = _committable_key_mismatch_job(temp_project, identity)
    registry = Path(temp_project.identity_dir) / f"{SUBJECT}.json"
    key = Path(job).name

    at_ra = AppTest.from_file(
        str(_render_identity_script(tmp_path, job, identity, _session_user())),
        default_timeout=60,
    )
    at_ra.run()
    assert not at_ra.exception, [str(exc.value) for exc in at_ra.exception]
    assert any("did not pass" in str(item.value) for item in at_ra.warning)
    at_ra.text_area(key=f"identity_key_reason_{key}").set_value(REASON)
    at_ra.checkbox(key=f"identity_key_confirm_{key}").set_value(True).run()
    assert at_ra.button(key=f"identity_key_button_{key}").disabled is True
    assert load_identity_registry(registry) == {SUBJECT: OLD_HASH}
    assert not (Path(job) / "identity_key_update.json").exists()
    assert json.loads(job_paths(job)["identity_json"].read_text(encoding="utf-8")) == identity
    with pytest.raises(CommitError, match="T1 identity check failed"):
        commit_job(temp_project, job, SUBJECT, "ses-01", "ra1", is_admin=False)

    # Admin may update the stored key, but low NMI stays fail/identity_t1_low.
    at_admin = AppTest.from_file(
        str(_render_identity_script(tmp_path, job, identity, _admin_session_user())),
        default_timeout=60,
    )
    at_admin.run()
    assert not at_admin.exception, [str(exc.value) for exc in at_admin.exception]
    _click_update(at_admin, job)
    assert load_identity_registry(registry) == {SUBJECT: NEW_HASH}
    updated = json.loads(job_paths(job)["identity_json"].read_text(encoding="utf-8"))
    assert updated["status"] == "fail"
    assert updated["code"] == "identity_t1_low"
    with pytest.raises(CommitError, match="T1 identity check failed"):
        commit_job(temp_project, job, SUBJECT, "ses-01", "ra1", is_admin=False)


def test_data_checks_fail_blocks_ra_key_update_but_allows_admin(temp_project, tmp_path):
    auth = auth_settings()
    create_user(auth, "ra1", PASSWORD, role="ra", projects=["longevity"])
    set_permissions(auth, "ra1", ["identity_confirm"])
    create_user(auth, "admin1", PASSWORD, role="admin", projects=["longevity"])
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
        "failures": ["DICOM PatientID does not match the target subject ID."],
    }
    job = _committable_key_mismatch_job(
        temp_project, identity, data_checks=failing_checks
    )
    registry = Path(temp_project.identity_dir) / f"{SUBJECT}.json"
    key = Path(job).name

    # Rendered while data_checks failed: RA button is disabled.
    at_ra = AppTest.from_file(
        str(_render_identity_script(tmp_path, job, identity, _session_user())),
        default_timeout=60,
    )
    at_ra.run()
    assert not at_ra.exception, [str(exc.value) for exc in at_ra.exception]
    assert any("DICOM identity/data checks failed" in str(item.value) for item in at_ra.warning)
    at_ra.text_area(key=f"identity_key_reason_{key}").set_value(REASON)
    at_ra.checkbox(key=f"identity_key_confirm_{key}").set_value(True).run()
    assert at_ra.button(key=f"identity_key_button_{key}").disabled is True
    assert load_identity_registry(registry) == {SUBJECT: OLD_HASH}
    assert not (Path(job) / "identity_key_update.json").exists()

    # Stale-session defense: data_checks flips to fail between render and click.
    (job / "data_checks.json").write_text(json.dumps({"status": "pass"}), encoding="utf-8")
    at_stale = AppTest.from_file(
        str(_render_identity_script(tmp_path, job, identity, _session_user())),
        default_timeout=60,
    )
    at_stale.run()
    assert not at_stale.exception, [str(exc.value) for exc in at_stale.exception]
    (job / "data_checks.json").write_text(json.dumps(failing_checks), encoding="utf-8")
    _click_update(at_stale, job)
    assert any("DICOM identity/data checks failed" in str(item.value) for item in at_stale.error)
    assert load_identity_registry(registry) == {SUBJECT: OLD_HASH}
    assert not (Path(job) / "identity_key_update.json").exists()

    # Admin may still update the stored key.
    at_admin = AppTest.from_file(
        str(_render_identity_script(tmp_path, job, identity, _admin_session_user())),
        default_timeout=60,
    )
    at_admin.run()
    assert not at_admin.exception, [str(exc.value) for exc in at_admin.exception]
    _click_update(at_admin, job)
    assert load_identity_registry(registry) == {SUBJECT: NEW_HASH}
