"""Crash-injection driver for the TXN-CORE fault matrix.

This file is deliberately **not** collected by pytest (its name does not match
``test_*.py``). It is executed as a subprocess by
``tests/test_txn_core_fault_injection.py`` so that a fault at one boundary is a
real process death — ``os._exit`` — and therefore no in-process rollback can
run. That is what a crash actually looks like to the write-ahead journal.

Usage::

    python tests/txn_crash_driver.py <spec.json>

The spec is JSON::

    {"mode": "approval" | "uncommit",
     "root": "/abs/tmp/dir",
     "point": "<crash point name>",
     "when": "before" | "after",
     "nth": 1}

Exit codes: ``0`` the transaction completed, ``70`` the injected crash fired,
``1`` the driver itself failed. One JSON line describing the outcome is printed
on stdout.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "neuconn_app") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

CRASH_EXIT = 70

#: The synthetic FD gate values the approval driver writes.
APPROVAL_VALUES: Dict[str, Any] = {
    "xcpd.fc.fd_thresh": 0.25,
    "xcpd.fc.min_time": 200,
    "xcpd.fc_gsr.fd_thresh": 0.35,
    "xcpd.fc_gsr.min_time": 250,
    "xcpd.ec.fd_thresh": 0.5,
    "xcpd.ec.min_time": 300,
    "subject_exclusion.mean_fd_threshold": 0.45,
    "subject_exclusion.min_scan_time": 200,
}

APPROVAL_CONFIG_TEMPLATE = """\
project_root: "{root}"
project:
  name: "Synthetic"
paths:
  bids_dir: "{root}/bids"
xcpd:
  fc:
    fd_thresh: 0.3
    min_time: 240
  fc_gsr:
    fd_thresh: 0.35
    min_time: 250
  ec:
    fd_thresh: 0.5
    min_time: 300
subject_exclusion:
  mean_fd_threshold: 0.4
  min_scan_time: 100
unrelated:
  keep: true
"""

UNCOMMIT_REGISTRY_TEMPLATE = """\
projects:
  longevity:
    label: "Ingest Test"
    root: "{root}"
    config: "{config}"
    bids_dir: "{root}/bids"
    dicom_dir: "{root}/dicom"
    ingest_dir: "{root}/.neuconn/ingest"
    archive_dir: "{root}/.neuconn/dicom_archive"
    rules: "{rules}"
    roles: ["admin", "ra_longevity"]
    expected_sessions: ["ses-01", "ses-02"]
auth:
  users_file: "{root}/.neuconn/auth/users.yaml"
  session_hours: 8
  max_failed_attempts: 5
  lockout_minutes: 15
  min_password_length: 10
"""

UNCOMMIT_CONFIG_TEMPLATE = """\
project_root: "{root}"
project:
  name: "Ingest Test"
paths:
  bids_dir: "{root}/bids"
  derivatives_dir: "{root}/derivatives"
  qc_dir: "{root}/derivatives/qc"
  excluded_dir: "{root}/bids_excluded"
  atlases_dir: "{repo}/atlases"
  atlas_resources_dir: "{repo}/neuconn_app/resources"
  roi_config_path: "{repo}/neuconn_app/roi_config.json"
external_tools:
  dcm2niix: "{root}/tools/fsl/bin/dcm2niix"
  fsl_dir: "{root}/tools/fsl"
"""

PASSWORD = "uncommit-password-1"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


APP_AUTH_REGISTRY_TEMPLATE = """\
projects:
  longevity:
    label: "Synthetic"
    root: "{root}"
    config: "{config}"
    bids_dir: "{root}/bids"
    dicom_dir: "{root}/dicom"
    ingest_dir: "{root}/.neuconn/ingest"
    archive_dir: "{root}/.neuconn/dicom_archive"
    rules: "{rules}"
    roles: ["admin", "analyst"]
    expected_sessions: ["ses-01"]
auth:
  users_file: "{auth_root}/users.yaml"
  session_hours: 8
  max_failed_attempts: 5
  lockout_minutes: 15
  min_password_length: 10
"""


def build_approval_app_auth_fixture(root: Path) -> Dict[str, Any]:
    """Build an approval fixture whose audit log lives outside the project.

    The users file sits in ``<root>/auth`` and the audit log in
    ``<root>/audit``, both **outside** ``<root>/project`` and therefore outside
    the BIDS parent. A registry points the application's own
    ``auth_settings()`` at that users file, so the approval and any later
    execution-gate recovery resolve the same anchors.
    """

    from utils import auth as auth_module
    from utils.projects import auth_settings

    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config_path = project / "project.yaml"
    config_path.write_text(
        APPROVAL_CONFIG_TEMPLATE.format(root=project), encoding="utf-8"
    )

    registry_path = root / "projects.yaml"
    registry_path.write_text(
        APP_AUTH_REGISTRY_TEMPLATE.format(
            root=project,
            config=config_path,
            auth_root=root / "auth",
            rules=REPO_ROOT / "neuconn_app" / "config" / "ingest_rules_longevity.yaml",
        ),
        encoding="utf-8",
    )
    os.environ["NEUCONN_PROJECTS_CONFIG"] = str(registry_path)

    auth = auth_settings()
    auth_module.create_user(
        auth,
        username="ann",
        password="correct-horse-battery",
        role="analyst",
        projects=["longevity"],
    )
    return {
        "config_path": config_path,
        "project": project,
        "registry_path": registry_path,
        "auth_root": root / "auth",
        "audit_path": root / "audit" / "auth.jsonl",
    }


def build_approval_fixture(root: Path) -> Dict[str, Any]:
    """Create a synthetic project, configuration and approver account."""

    from utils import auth as auth_module

    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config_path = project / "project.yaml"
    config_path.write_text(APPROVAL_CONFIG_TEMPLATE.format(root=project), encoding="utf-8")
    auth = {
        "users_file": str(root / "auth" / "users.yaml"),
        "session_hours": 8,
        "max_failed_attempts": 5,
        "lockout_minutes": 15,
        "min_password_length": 10,
    }
    auth_module.create_user(
        auth,
        username="ann",
        password="correct-horse-battery",
        role="analyst",
        projects=["longevity"],
    )
    return {"config_path": config_path, "auth": auth, "project": project}


def build_uncommit_fixture(root: Path) -> Dict[str, Any]:
    """Create a synthetic project with one committed ingest job."""

    import nibabel as nib
    import numpy as np

    from utils.auth import create_user
    from utils.bids_commit import commit_job
    from utils.ingest_jobs import create_job, update_job
    from utils.projects import auth_settings, get_project
    from utils.t1_identity import save_identity_registry

    project_root = root / "project"
    (project_root / "bids").mkdir(parents=True, exist_ok=True)
    (project_root / "dicom").mkdir(parents=True, exist_ok=True)
    (project_root / "bids" / "participants.tsv").write_text(
        "participant_id\nsub-902\n", encoding="utf-8"
    )
    config_path = root / "test_config.yaml"
    config_path.write_text(
        UNCOMMIT_CONFIG_TEMPLATE.format(root=project_root, repo=REPO_ROOT),
        encoding="utf-8",
    )
    registry_path = root / "projects.yaml"
    registry_path.write_text(
        UNCOMMIT_REGISTRY_TEMPLATE.format(
            root=project_root,
            config=config_path,
            rules=REPO_ROOT / "neuconn_app" / "config" / "ingest_rules_longevity.yaml",
        ),
        encoding="utf-8",
    )
    os.environ["NEUCONN_PROJECTS_CONFIG"] = str(registry_path)

    project = get_project("longevity")
    project.ensure_layout()

    auth = auth_settings()
    create_user(auth, "admin1", PASSWORD, role="admin", projects=["longevity"])

    job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(job, status="review_ready")
    nifti = job / "nifti" / "series.nii.gz"
    nifti.parent.mkdir(parents=True, exist_ok=True)
    nib.save(nib.Nifti1Image(np.zeros((2, 2, 2)), np.eye(4)), str(nifti))
    sidecar = job / "nifti" / "series.json"
    sidecar.write_text("{}", encoding="utf-8")
    payload = {
        "series": [
            {
                "series_uid": "series-1",
                "identity_hash": "main-identity",
                "patient_name": "TEST PERSON",
                "primary_output": {"nifti": str(nifti), "json": str(sidecar)},
                "mapping": {
                    "action": "include",
                    "suffix": "T1w",
                    "target_path": "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w",
                },
            }
        ]
    }
    (job / "series.json").write_text(json.dumps(payload), encoding="utf-8")
    commit_job(project, job, "sub-902", "ses-01", "admin1", is_admin=True)
    update_job(job, status="committed")

    # Make every journalled boundary reachable. The archive directory this
    # module restores from is named after the job id, so the committed job's
    # DICOM directory is relocated there to exercise that branch.
    archive_dicoms = (
        Path(project.archive_dir) / "sub-902" / "ses-01" / job.name / "dicoms"
    )
    archive_dicoms.parent.mkdir(parents=True, exist_ok=True)
    job_dicoms = job / "dicoms"
    if job_dicoms.exists():
        job_dicoms.rename(archive_dicoms)
    else:
        archive_dicoms.mkdir(parents=True, exist_ok=True)
        (archive_dicoms / "0001.dcm").write_bytes(b"synthetic-dicom")

    save_identity_registry(
        Path(project.identity_dir) / "sub-902.json", "sub-902", "stored-identity"
    )

    qc_path = Path(project.root) / "derivatives" / "qc" / "qc_status.json"
    qc_path.parent.mkdir(parents=True, exist_ok=True)
    qc_path.write_text(
        json.dumps({"sub-902_ses-01": {"status": "pass"}, "sub-903_ses-01": {"status": "pass"}}),
        encoding="utf-8",
    )

    return {
        "project": project,
        "job_dir": job,
        "config_path": config_path,
        "registry_path": registry_path,
    }


# ---------------------------------------------------------------------------
# Crash points
# ---------------------------------------------------------------------------


def _first_arg(args: Tuple[Any, ...], kwargs: Dict[str, Any], index: int = 0) -> Any:
    if len(args) > index:
        return args[index]
    for key in ("path", "src", "job_dir"):
        if key in kwargs:
            return kwargs[key]
    return None


def _event_of(args: Tuple[Any, ...], kwargs: Dict[str, Any]) -> Optional[str]:
    if "event" in kwargs:
        return kwargs["event"]
    if len(args) > 1 and isinstance(args[1], str):
        return args[1]
    return None


def _action_of(args: Tuple[Any, ...], kwargs: Dict[str, Any]) -> Optional[str]:
    record = kwargs.get("record")
    if record is None and len(args) > 1:
        record = args[1]
    if isinstance(record, dict):
        return record.get("action")
    return None


def _in_txn_dir(value: Any) -> bool:
    """Whether *value* is a journal record or lock inside ``<anchor>/txn[/kind]``."""

    if value is None:
        return False
    path = Path(str(value))
    return path.parent.name == "txn" or path.parent.parent.name == "txn"


def _is_txn_record(value: Any) -> bool:
    return _in_txn_dir(value) and str(value).endswith(".json")


def _step_name_of(args: Tuple[Any, ...]) -> Optional[str]:
    if len(args) > 1 and hasattr(args[1], "name"):
        return getattr(args[1], "name", None)
    return None


def _endswith(suffix: str) -> Callable[..., bool]:
    return lambda *args, **kwargs: str(_first_arg(args, kwargs)).endswith(suffix)


#: ``name -> (target, predicate)``. The target is a dotted path whose longest
#: importable prefix is the module; the rest is an attribute chain, so a bound
#: method on a class can be wrapped too.
CRASH_POINTS: Dict[str, Tuple[str, Callable[..., bool]]] = {
    # --- FD gate approval -------------------------------------------------
    "approval.audit_intent": (
        "utils.auth.audit_event",
        lambda *a, **k: _event_of(a, k) == "xcpd_fd_gate_approval_intent",
    ),
    "approval.journal_begin": (
        "utils.txn_journal.atomic_write_json",
        lambda *a, **k: _in_txn_dir(_first_arg(a, k)),
    ),
    # Crash after the record for a step has been persisted but before the
    # guarded mutation runs.
    "approval.record_before_config": (
        "utils.txn_journal.TransactionJournal._append",
        lambda *a, **k: _step_name_of(a) == "config",
    ),
    "approval.config_write": (
        "utils.paths.atomic_write_text",
        _endswith("project.yaml"),
    ),
    "approval.state_write": (
        "utils.pipeline_state.atomic_write_json",
        _endswith("xcpd_pipeline_state.json"),
    ),
    "approval.audit_success": (
        "utils.auth.audit_event",
        lambda *a, **k: _event_of(a, k) == "xcpd_fd_gate_approval_succeeded",
    ),
    "approval.journal_finish": (
        "os.unlink",
        lambda *a, **k: _is_txn_record(_first_arg(a, k)),
    ),
    # --- uncommit ---------------------------------------------------------
    "uncommit.audit_intent": (
        "utils.uncommit._audit",
        lambda *a, **k: _action_of(a, k) == "uncommit_intent",
    ),
    "uncommit.journal_begin": (
        "utils.txn_journal.atomic_write_json",
        lambda *a, **k: _in_txn_dir(_first_arg(a, k)),
    ),
    "uncommit.record_before_bids": (
        "utils.txn_journal.TransactionJournal._append",
        lambda *a, **k: _step_name_of(a) == "bids_session",
    ),
    "uncommit.rename_bids": (
        "os.rename",
        lambda *a, **k: str(_first_arg(a, k)).endswith("ses-01"),
    ),
    "uncommit.rename_manifest": (
        "os.rename",
        lambda *a, **k: str(_first_arg(a, k)).endswith("manifest.json"),
    ),
    "uncommit.rename_dicoms": (
        "os.rename",
        lambda *a, **k: str(_first_arg(a, k)).endswith("dicoms"),
    ),
    "uncommit.write_job": ("utils.uncommit.save_job", lambda *a, **k: True),
    "uncommit.write_job_status": ("utils.uncommit.update_job", lambda *a, **k: True),
    "uncommit.write_identity_history": (
        "utils.uncommit.atomic_write_json",
        _endswith("_sessions.json"),
    ),
    "uncommit.unlink_registry": (
        "os.unlink",
        lambda *a, **k: str(_first_arg(a, k)).endswith("sub-902.json")
        and Path(str(_first_arg(a, k))).parent.name == "identity",
    ),
    "uncommit.write_qc_status": (
        "utils.uncommit.atomic_write_json",
        _endswith("qc_status.json"),
    ),
    "uncommit.audit_success": (
        "utils.uncommit._audit",
        lambda *a, **k: _action_of(a, k) == "uncommit",
    ),
    "uncommit.journal_finish": (
        "os.unlink",
        lambda *a, **k: _is_txn_record(_first_arg(a, k)),
    ),
}


def _resolve_target(target: str) -> Tuple[Any, str]:
    """Return ``(parent, attribute_name)`` for a dotted target path."""

    parts = target.split(".")
    for index in range(len(parts) - 1, 0, -1):
        module_name = ".".join(parts[:index])
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        parent: Any = module
        for attribute in parts[index:-1]:
            parent = getattr(parent, attribute)
        return parent, parts[-1]
    raise SystemExit(f"cannot resolve crash target: {target}")


def install_crash(point: str, when: str, nth: int) -> None:
    """Wrap one boundary so the process dies *before* or *after* it runs."""

    if point not in CRASH_POINTS:
        raise SystemExit(f"unknown crash point: {point}")
    if when not in ("before", "after"):
        raise SystemExit(f"unknown fault timing: {when}")
    target, predicate = CRASH_POINTS[point]
    parent, attribute = _resolve_target(target)
    real = getattr(parent, attribute)
    seen = {"n": 0}

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if not predicate(*args, **kwargs):
            return real(*args, **kwargs)
        seen["n"] += 1
        if seen["n"] != nth:
            return real(*args, **kwargs)
        if when == "before":
            os._exit(CRASH_EXIT)
        result = real(*args, **kwargs)
        os._exit(CRASH_EXIT)
        return result  # pragma: no cover - unreachable

    setattr(parent, attribute, wrapper)


# ---------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------


def execute_approval(fixture: Dict[str, Any]) -> Dict[str, Any]:
    from utils.config import load_config_document
    from utils.xcpd_approval import approve_fd_gate

    document = load_config_document(fixture["config_path"])
    record = approve_fd_gate(
        config_path=fixture["config_path"],
        project_id="longevity",
        username="ann",
        values=APPROVAL_VALUES,
        expected_sha256=document.sha256,
        auth=fixture.get("auth"),
    )
    return {"approval_id": record["approval_id"]}


def execute_approval_app_auth(fixture: Dict[str, Any]) -> Dict[str, Any]:
    """Approve through the application's own ``auth_settings()``.

    Passing ``auth=None`` makes :func:`approve_fd_gate` resolve the same account
    and the same audit directory the execution gate will later use.
    """

    from utils.config import load_config_document
    from utils.xcpd_approval import approve_fd_gate

    document = load_config_document(fixture["config_path"])
    record = approve_fd_gate(
        config_path=fixture["config_path"],
        project_id="longevity",
        username="ann",
        values=APPROVAL_VALUES,
        expected_sha256=document.sha256,
    )
    return {"approval_id": record["approval_id"]}


def execute_uncommit(fixture: Dict[str, Any]) -> Dict[str, Any]:
    from utils.uncommit import apply_uncommit, plan_uncommit

    plan = plan_uncommit(fixture["project"], fixture["job_dir"].name)
    record = apply_uncommit(fixture["project"], plan, "admin1")
    return {"backup": record["backup"]}


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(json.dumps({"outcome": "driver_error", "error": "usage"}))
        return 1
    spec = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    root = Path(spec["root"])
    root.mkdir(parents=True, exist_ok=True)

    # The fixture is built first so a fault can only fire inside the transaction
    # itself, never while the synthetic project is being created.
    if spec["mode"] == "approval":
        fixture = build_approval_fixture(root)
        execute = execute_approval
    elif spec["mode"] == "approval_app_auth":
        fixture = build_approval_app_auth_fixture(root)
        execute = execute_approval_app_auth
    elif spec["mode"] == "uncommit":
        fixture = build_uncommit_fixture(root)
        execute = execute_uncommit
    elif spec["mode"] == "approval_build":
        build_approval_fixture(root)
        print(json.dumps({"outcome": "built"}))
        return 0
    elif spec["mode"] == "approval_app_auth_build":
        build_approval_app_auth_fixture(root)
        print(json.dumps({"outcome": "built"}))
        return 0
    elif spec["mode"] == "uncommit_build":
        build_uncommit_fixture(root)
        print(json.dumps({"outcome": "built"}))
        return 0
    else:
        raise SystemExit(f"unknown mode: {spec['mode']}")

    if spec.get("point"):
        install_crash(spec["point"], spec.get("when", "after"), int(spec.get("nth", 1)))

    try:
        result = execute(fixture)
    except BaseException as exc:  # noqa: BLE001 - reported to the parent
        print(json.dumps({"outcome": "raised", "error": repr(exc)}))
        return 0
    print(json.dumps({"outcome": "completed", "result": result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
