"""Unit tests for path safety, ZIP extraction, and auth."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from utils.auth import (
    authenticate,
    create_user,
    load_users,
    reset_password,
    save_users,
    set_disabled,
)
from utils.dicom_ingest import IngestError, safe_extract_zip
from utils.paths import (
    PathSafetyError,
    atomic_write_text,
    normalize_session_id,
    normalize_subject_id,
)
from utils.projects import auth_settings

from tests.ingest.conftest import require_real_data_root


def test_normalize_subject_id(tmp_path):
    (tmp_path / "sub-933").mkdir()
    (tmp_path / "sub-905").mkdir()
    assert normalize_subject_id("933", tmp_path) == "sub-933"
    assert normalize_subject_id("sub-933", tmp_path) == "sub-933"
    # An unregistered numeric label is zero-padded to the project width.
    assert normalize_subject_id("961", tmp_path) == "sub-961"
    # A zero-padded numeric input must resolve to the existing directory by
    # numeric equivalence, not by string equality.
    assert normalize_subject_id("905", tmp_path) == "sub-905"
    assert normalize_subject_id("0905", tmp_path) == "sub-905"


def test_normalize_session_id(tmp_path):
    subject = tmp_path / "sub-933"
    (subject / "ses-01").mkdir(parents=True)
    (subject / "ses-02").mkdir()
    assert normalize_session_id("1", subject) == "ses-01"
    assert normalize_session_id("03", subject) == "ses-03"


def test_invalid_labels_rejected(tmp_path):
    with pytest.raises(PathSafetyError):
        normalize_subject_id("../etc", tmp_path)
    with pytest.raises(PathSafetyError):
        normalize_session_id("a/b", tmp_path)


def test_zip_slip_rejected(tmp_path):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../evil.dcm", b"not a dicom")
    with pytest.raises(IngestError):
        safe_extract_zip(archive, tmp_path / "out")
    assert not (tmp_path / "evil.dcm").exists()


def test_atomic_write(tmp_path):
    path = tmp_path / "x.json"
    atomic_write_text(path, "one")
    atomic_write_text(path, "two")
    assert path.read_text() == "two"


def test_auth_lifecycle(temp_project):
    auth = auth_settings()
    create_user(auth, "ra1", "correct-horse", role="ra", projects=["longevity"])
    user, error = authenticate(auth, "ra1", "correct-horse")
    assert user is not None and user["role"] == "ra" and not error
    bad, _ = authenticate(auth, "ra1", "wrong")
    assert bad is None
    reset_password(auth, "ra1", "new-password-123")
    good, _ = authenticate(auth, "ra1", "new-password-123")
    assert good is not None


def test_public_user_never_defaults_a_missing_role(temp_project):
    from utils.auth import public_user

    assert public_user("x", {"role": "analyst", "projects": []})["role"] == "analyst"
    assert public_user("x", {"projects": []})["role"] == ""
    assert public_user("x", {"role": "viewer", "projects": []})["role"] == "viewer"


def test_authenticate_denies_an_account_without_a_valid_role(temp_project):
    auth = auth_settings()
    create_user(auth, "ra1", "correct-horse", role="ra", projects=["longevity"])
    users = load_users(auth)
    users["ra1"]["role"] = "viewer"
    save_users(auth, users)

    user, error = authenticate(auth, "ra1", "correct-horse")
    assert user is None
    assert "role" in error
    # No successful-login metadata and no login_success audit record.
    assert load_users(auth)["ra1"].get("last_login_at") is None
    audit_path = Path(auth["users_file"]).parents[1] / "audit" / "auth.jsonl"
    events = [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [row["event"] for row in events] == ["user_created", "login_denied"]


def _audit_events(auth):
    audit_path = Path(auth["users_file"]).parents[1] / "audit" / "auth.jsonl"
    return [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


@pytest.mark.parametrize("projects", ["longevity", {"longevity": True}, 7])
def test_authenticate_denies_malformed_projects_before_login_metadata(
    temp_project, projects
):
    """A record current_account() would reject must never produce a session."""

    auth = auth_settings()
    create_user(auth, "ra1", "correct-horse", role="ra", projects=["longevity"])
    users = load_users(auth)
    users["ra1"]["projects"] = projects
    save_users(auth, users)

    user, error = authenticate(auth, "ra1", "correct-horse")
    assert user is None
    assert "project assignment" in error
    assert load_users(auth)["ra1"].get("last_login_at") is None
    events = _audit_events(auth)
    assert [row["event"] for row in events] == ["user_created", "login_denied"]
    assert events[-1]["reason"] == "malformed_projects"


def test_authenticate_treats_a_non_mapping_record_as_an_unknown_user(temp_project):
    auth = auth_settings()
    create_user(auth, "ra1", "correct-horse", role="ra", projects=["longevity"])
    users = load_users(auth)
    users["ra1"] = "not-a-mapping"
    save_users(auth, users)

    user, error = authenticate(auth, "ra1", "correct-horse")
    assert user is None
    assert error == "Invalid username or password."
    assert [row["event"] for row in _audit_events(auth)] == ["user_created"]


def test_authenticate_allows_an_absent_projects_key(temp_project):
    """An account with no ``projects`` key is an empty assignment, not malformed."""

    auth = auth_settings()
    create_user(auth, "ra1", "correct-horse", role="ra", projects=["longevity"])
    users = load_users(auth)
    users["ra1"].pop("projects", None)
    save_users(auth, users)

    user, error = authenticate(auth, "ra1", "correct-horse")
    assert error == ""
    assert user is not None and user["projects"] == []


def test_current_account_rejects_unusable_accounts(temp_project):
    from utils.auth import current_account

    auth = auth_settings()
    create_user(auth, "ra1", "correct-horse", role="ra", projects=["longevity"])

    account = current_account(auth, "ra1")
    assert account is not None
    assert account["role"] == "ra"
    assert account["projects"] == ["longevity"]

    # Missing / deleted / blank username.
    assert current_account(auth, "ghost") is None
    assert current_account(auth, "") is None

    # Unknown role and missing role.
    users = load_users(auth)
    users["ra1"]["role"] = "viewer"
    save_users(auth, users)
    assert current_account(auth, "ra1") is None
    users = load_users(auth)
    users["ra1"].pop("role", None)
    save_users(auth, users)
    assert current_account(auth, "ra1") is None

    # Malformed record and malformed project list.
    users = load_users(auth)
    users["ra1"] = "not-a-mapping"
    save_users(auth, users)
    assert current_account(auth, "ra1") is None
    users = load_users(auth)
    users["ra1"] = {"role": "ra", "projects": "longevity"}
    save_users(auth, users)
    assert current_account(auth, "ra1") is None

    # Disabled and deleted.
    create_user(auth, "ra2", "correct-horse", role="ra", projects=["longevity"])
    set_disabled(auth, "ra2", True)
    assert current_account(auth, "ra2") is None
    users = load_users(auth)
    users.pop("ra1", None)
    save_users(auth, users)
    assert current_account(auth, "ra1") is None


def test_project_access_rejects_disabled_and_invalid_roles(temp_project):
    from utils.auth import can_access_project
    from utils.projects import available_projects, load_projects

    projects = load_projects()
    admin = {"username": "a", "role": "admin", "projects": []}
    ra = {"username": "r", "role": "ra", "projects": ["longevity"]}

    assert can_access_project(admin, "longevity") is True
    assert can_access_project(ra, "longevity") is True
    assert can_access_project(ra, "loneliness") is False

    for bad in (
        None,
        {"username": "r", "role": "ra", "projects": ["longevity"], "disabled": True},
        {"username": "r", "role": "viewer", "projects": ["longevity"]},
        {"username": "r", "projects": ["longevity"]},
        {"username": "r", "role": "ra", "projects": "longevity"},
    ):
        assert can_access_project(bad, "longevity") is False
        assert available_projects(projects, bad) == []

    assert [p.id for p in available_projects(projects, admin)] == sorted(projects)
    assert [p.id for p in available_projects(projects, ra)] == ["longevity"]


def test_move_and_restore_dwi_sidecars(temp_project):
    from utils.bids import move_to_excluded, restore_from_excluded

    src = temp_project.bids_dir / "sub-902/ses-01/dwi/sub-902_ses-01_run-01_dwi.nii.gz"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"nii")
    for ext in (".json", ".bval", ".bvec"):
        (src.parent / f"sub-902_ses-01_run-01_dwi{ext}").write_text("x")
    excluded = temp_project.root / "bids_excluded"

    result = move_to_excluded(
        temp_project.bids_dir, excluded, "sub-902", "ses-01", src, "test"
    )
    assert result["status"] == "success"
    for ext in (".nii.gz", ".json", ".bval", ".bvec"):
        assert (excluded / f"sub-902/ses-01/dwi/sub-902_ses-01_run-01_dwi{ext}").exists()
        assert not (src.parent / f"sub-902_ses-01_run-01_dwi{ext}").exists()

    restored = restore_from_excluded(
        temp_project.bids_dir,
        excluded,
        excluded / "sub-902/ses-01/dwi/sub-902_ses-01_run-01_dwi.nii.gz",
    )
    assert restored["status"] == "success"
    for ext in (".nii.gz", ".json", ".bval", ".bvec"):
        assert (src.parent / f"sub-902_ses-01_run-01_dwi{ext}").exists()


def test_project_roots_do_not_collide(tmp_path, monkeypatch):
    """Project roots must be disjoint and never nest inside one another.

    Uses a deterministic synthetic registry so no test defaults to the real
    developer registry or to real study data directories.
    """

    from utils.projects import load_projects

    registry = tmp_path / "projects.yaml"
    registry.write_text(
        f"""projects:
  longevity:
    label: "Synthetic Longevity"
    root: "{tmp_path}/longevity"
    bids_dir: "${{root}}/bids"
    dicom_dir: "${{root}}/dicom"
    ingest_dir: "${{root}}/.neuconn/ingest"
    archive_dir: "${{root}}/.neuconn/dicom_archive"
    roles: ["admin"]
    expected_sessions: ["ses-01", "ses-02"]
  loneliness:
    label: "Synthetic Loneliness"
    root: "{tmp_path}/loneliness"
    bids_dir: "${{root}}/bids"
    dicom_dir: "${{root}}/dicom"
    ingest_dir: "${{root}}/.neuconn/ingest"
    archive_dir: "${{root}}/.neuconn/dicom_archive"
    roles: ["admin"]
    expected_sessions: ["ses-01", "ses-02"]
auth:
  session_hours: 8
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("NEUCONN_PROJECTS_CONFIG", str(registry))

    projects = load_projects()
    longevity = projects["longevity"]
    loneliness = projects["loneliness"]
    assert longevity.bids_dir != loneliness.bids_dir
    assert loneliness.bids_dir != longevity.bids_dir
    assert not str(loneliness.bids_dir).startswith(str(longevity.bids_dir) + "/")
    assert not str(longevity.bids_dir).startswith(str(loneliness.bids_dir) + "/")
    assert "loneliness" in str(loneliness.bids_dir)


def test_configured_project_roots_do_not_collide(monkeypatch):
    """Opt-in check of the deployed registry; skipped unless real data is enabled.

    The shipped registry points at real study roots, so it must never be read by
    default. Set NEUCONN_TEST_REAL_DATA_ROOT to run this against the real one.
    """

    from utils.projects import load_projects

    require_real_data_root()
    monkeypatch.delenv("NEUCONN_PROJECTS_CONFIG", raising=False)
    projects = load_projects()
    longevity = projects["longevity"]
    loneliness = projects["loneliness"]
    assert longevity.bids_dir != loneliness.bids_dir
    assert not str(loneliness.bids_dir).startswith(str(longevity.bids_dir) + "/")
    assert "loneliness" in str(loneliness.bids_dir)


class _FakeUpload:
    def __init__(self, name, data):
        self.name = name
        self._data = data
        self._pos = 0
        self.size = len(data)

    def read(self, n=-1):
        if n < 0:
            n = len(self._data) - self._pos
        chunk = self._data[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk


def test_individual_dicom_files_are_uploaded(temp_project):
    from utils.ingest_jobs import create_job, save_uploaded_files

    job = create_job(temp_project, "sub-902", "ses-01", "tester", "browser")
    files = [
        _FakeUpload("IM_0001.dcm", b"dicom-one"),
        _FakeUpload("IM_0002.dcm", b"dicom-two"),
    ]
    inbox = save_uploaded_files(files, job)
    assert inbox.is_dir()
    assert len(list(inbox.glob("*.dcm"))) == 2
