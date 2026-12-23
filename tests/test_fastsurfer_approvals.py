"""Stage-2b-i tests for the FastSurfer approval ledger service.

Everything is synthetic and lives in ``tmp_path``: no real project, no real
users file, no real subject and no cluster.  Subject labels are outside the
audited real study ranges.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
for _extra in (REPO_ROOT, REPO_ROOT / "neuconn_app"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from neuconn_app.utils import fastsurfer_approvals as ap  # noqa: E402
from neuconn_app.utils.fastsurfer_approvals import ServiceRefusal  # noqa: E402
from neuconn_app.utils.fastsurfer_t1 import (  # noqa: E402
    T1RunFile,
    enumerate_t1_runs,
    sha256_path,
)
from tests.fastsurfer_service_fixtures import (  # noqa: E402
    SYNTH_PROJECT_ID,
    auth_settings,
    make_bids_tree,
    make_project,
)

SUBJECT = "sub-901"
SESSION = "ses-01"
OTHER_SUBJECT = "sub-902"
EVIDENCE = "a" * 64
OTHER_EVIDENCE = "b" * 64
REASON = "synthetic approval reason for the service test"


@pytest.fixture()
def project(tmp_path):
    return make_project(tmp_path)


@pytest.fixture()
def auth(project):
    return auth_settings(project)


def _runs(project, subject=SUBJECT, session=SESSION):
    return enumerate_t1_runs(
        bids_root=project.bids_dir,
        subject=subject,
        session=session,
        hash_file=sha256_path,
    )


@pytest.fixture()
def bids(project):
    make_bids_tree(project.bids_dir, {SUBJECT: [SESSION], OTHER_SUBJECT: [SESSION]})


def _geometry(project, auth, **kwargs):
    payload = {
        "subject": SUBJECT,
        "session": SESSION,
        "runs": _runs(project),
        "method": ap.GEOMETRY_APPROVAL_METHOD,
        "reason": REASON,
        "auth": auth,
        "username": "synth_analyst",
        "project_id": SYNTH_PROJECT_ID,
    }
    payload.update(kwargs)
    return ap.approve_geometry_input(project, **payload)


def _identity(project, auth, **kwargs):
    payload = {
        "subject": SUBJECT,
        "session": SESSION,
        "identity_status": "approved",
        "identity_evidence_sha256": EVIDENCE,
        "reason": REASON,
        "auth": auth,
        "username": "synth_analyst",
        "project_id": SYNTH_PROJECT_ID,
    }
    payload.update(kwargs)
    return ap.approve_identity_input(project, **payload)


def _lines(project):
    path = ap.ledger_path(project)
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def _rewrite(project, lines):
    ap.ledger_path(project).write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


# ---------------------------------------------------------------------------
# Constants and path
# ---------------------------------------------------------------------------


def test_constants_are_stable():
    assert ap.APPROVAL_LEDGER_NAME == "fastsurfer_approvals.jsonl"
    assert ap.APPROVAL_SCHEMA_VERSION == 1
    assert ap.APPROVAL_KINDS == (
        "geometry_input",
        "identity_input",
        "single_run_exception",
        "pilot_include",
    )
    assert ap.REVOCATION_KIND == "revocation"
    assert ap.MIN_REASON_LENGTH == 10
    assert ap.APPROVER_ROLES == ("admin", "analyst")
    assert ap.GEOMETRY_APPROVAL_METHOD == "fsl_flirt_fslmerge_mean"
    assert ap.PILOT_OVERRIDE_REASON_CODES == (
        "review_required",
        "single_session",
        "excluded",
    )


def test_ledger_path_is_under_the_audit_dir(project):
    assert ap.ledger_path(project) == Path(project.audit_dir) / ap.APPROVAL_LEDGER_NAME


def test_ledger_path_refuses_a_project_without_audit_dir():
    class Bare:
        audit_dir = ""

    with pytest.raises(ServiceRefusal) as excinfo:
        ap.ledger_path(Bare())
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Reading and verification
# ---------------------------------------------------------------------------


def test_read_events_missing_file_is_empty(project):
    assert ap.read_events(project) == ()
    assert ap.verify_ledger(project) is True


def test_recorded_events_chain_and_verify(project, auth, bids):
    first = _geometry(project, auth)
    second = _identity(project, auth)
    events = ap.read_events(project)
    assert len(events) == 2
    assert events[0]["prev_hash"] == ""
    assert events[1]["prev_hash"] == events[0]["event_hash"]
    assert events[0]["approval_id"] == first["approval_id"]
    assert events[1]["approval_id"] == second["approval_id"]
    assert ap.verify_ledger(project) is True


def test_read_events_refuses_a_blank_line(project, auth, bids):
    _geometry(project, auth)
    lines = _lines(project)
    _rewrite(project, [lines[0], "", lines[0]])
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.read_events(project)
    assert excinfo.value.code == "approval_ledger_corrupt"
    assert ap.verify_ledger(project) is False


def test_read_events_refuses_a_torn_final_line(project, auth, bids):
    _geometry(project, auth)
    path = ap.ledger_path(project)
    raw = path.read_text(encoding="utf-8")
    path.write_text(raw + '{"schema_version": 1, "event_id"', encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.read_events(project)
    assert excinfo.value.code == "approval_ledger_corrupt"


def test_read_events_refuses_a_non_object_line(project, auth, bids):
    _geometry(project, auth)
    lines = _lines(project)
    _rewrite(project, [lines[0], "[1, 2, 3]"])
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.read_events(project)
    assert excinfo.value.code == "approval_ledger_corrupt"


def test_read_events_refuses_a_broken_prev_hash(project, auth, bids):
    _geometry(project, auth)
    _identity(project, auth)
    lines = _lines(project)
    second = json.loads(lines[1])
    second["prev_hash"] = "0" * 64
    second["event_hash"] = ap.hash_payload(
        {key: value for key, value in second.items() if key != "event_hash"}
    )
    _rewrite(project, [lines[0], json.dumps(second, sort_keys=True, separators=(",", ":"))])
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.read_events(project)
    assert excinfo.value.code == "approval_ledger_corrupt"


@pytest.mark.parametrize(
    "field,value",
    [
        ("reason", "tampered reason text"),
        ("actor", "synth_admin"),
        ("payload", {"runs": []}),
        ("kind", "identity_input"),
        ("subject", "sub-999"),
    ],
)
def test_read_events_refuses_every_tampered_field(project, auth, bids, field, value):
    _geometry(project, auth)
    lines = _lines(project)
    event = json.loads(lines[0])
    event[field] = value
    _rewrite(project, [json.dumps(event, sort_keys=True, separators=(",", ":"))])
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.read_events(project)
    assert excinfo.value.code == "approval_ledger_corrupt"


def test_read_events_refuses_a_missing_field(project, auth, bids):
    _geometry(project, auth)
    lines = _lines(project)
    event = json.loads(lines[0])
    del event["payload"]
    _rewrite(project, [json.dumps(event, sort_keys=True, separators=(",", ":"))])
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.read_events(project)
    assert excinfo.value.code == "approval_ledger_corrupt"


def test_read_events_refuses_an_unknown_kind(project, auth, bids):
    _geometry(project, auth)
    lines = _lines(project)
    event = json.loads(lines[0])
    event["kind"] = "not_a_kind"
    _rewrite(project, [json.dumps(event, sort_keys=True, separators=(",", ":"))])
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.read_events(project)
    assert excinfo.value.code == "approval_ledger_corrupt"


def test_read_events_refuses_a_wrong_schema_version(project, auth, bids):
    _geometry(project, auth)
    lines = _lines(project)
    event = json.loads(lines[0])
    event["schema_version"] = 99
    _rewrite(project, [json.dumps(event, sort_keys=True, separators=(",", ":"))])
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.read_events(project)
    assert excinfo.value.code == "approval_ledger_corrupt"


def test_append_refuses_when_the_ledger_is_corrupt(project, auth, bids):
    _geometry(project, auth)
    lines = _lines(project)
    event = json.loads(lines[0])
    event["reason"] = "tampered"
    _rewrite(project, [json.dumps(event, sort_keys=True, separators=(",", ":"))])
    with pytest.raises(ServiceRefusal) as excinfo:
        _identity(project, auth)
    assert excinfo.value.code == "approval_ledger_corrupt"
    assert len(_lines(project)) == 1


def test_ledger_file_mode_is_private(project, auth, bids):
    _geometry(project, auth)
    mode = ap.ledger_path(project).stat().st_mode & 0o777
    assert mode == 0o600


# ---------------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------------


def test_concurrent_thread_appends_lose_no_event(project, auth, bids):
    errors = []

    def worker(index):
        try:
            # Distinct payloads, so every call must append its own event.
            ap.record_approval(
                project,
                kind="geometry_input",
                subject=SUBJECT,
                session=SESSION,
                payload={"marker": index},
                reason=f"{REASON} {index}",
                auth=auth,
                username="synth_analyst",
                config_project_id=SYNTH_PROJECT_ID,
            )
        except Exception as exc:  # noqa: BLE001 - collected for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    events = ap.read_events(project)
    assert len(events) == 12
    assert len({event["approval_id"] for event in events}) == 12
    assert ap.verify_ledger(project) is True


def test_concurrent_identical_approvals_append_exactly_one_event(project, auth, bids):
    runs = _runs(project)
    errors = []
    results = []

    def worker():
        try:
            results.append(
                ap.approve_geometry_input(
                    project,
                    subject=SUBJECT,
                    session=SESSION,
                    runs=runs,
                    method=ap.GEOMETRY_APPROVAL_METHOD,
                    reason=REASON,
                    auth=auth,
                    username="synth_analyst",
                    project_id=SYNTH_PROJECT_ID,
                )
            )
        except Exception as exc:  # noqa: BLE001 - collected for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    events = ap.read_events(project)
    assert len(events) == 1
    assert len({event["approval_id"] for event in results}) == 1
    assert ap.verify_ledger(project) is True


def test_concurrent_process_appends_lose_no_event(project, auth, bids):
    script = (
        "import sys; sys.path[:0] = [%(repo)r, %(app)r]\n"
        "from neuconn_app.utils import fastsurfer_approvals as ap\n"
        "import json\n"
        "from pathlib import Path\n"
        "auth = json.loads(%(auth)r)\n"
        "from neuconn_app.utils.projects import Project\n"
        "fields = json.loads(%(project)r)\n"
        "project = Project(**{key: Path(value) if key not in ('id', 'label') else value"
        " for key, value in fields.items()})\n"
        "ap.record_approval(project=project, kind='geometry_input',"
        " subject=%(subject)r, session=%(session)r,"
        " payload={'marker': %(marker)r}, reason=%(reason)r,"
        " auth=auth, username='synth_analyst', config_project_id=%(pid)r)\n"
    ) % {
        "repo": str(REPO_ROOT),
        "app": str(REPO_ROOT / "neuconn_app"),
        "marker": 1,
        "auth": json.dumps(auth),
        "project": json.dumps(
            {
                "id": project.id,
                "label": project.label,
                "root": str(project.root),
                "config_path": str(project.config_path),
                "bids_dir": str(project.bids_dir),
                "dicom_dir": str(project.dicom_dir),
                "ingest_dir": str(project.ingest_dir),
                "archive_dir": str(project.archive_dir),
                "rules_path": str(project.rules_path),
            }
        ),
        "subject": SUBJECT,
        "session": SESSION,
        "reason": REASON,
        "pid": SYNTH_PROJECT_ID,
    }
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script.replace("'marker': 1", f"'marker': {index}")],
            cwd=str(REPO_ROOT),
        )
        for index in range(3)
    ]
    for process in processes:
        assert process.wait(timeout=180) == 0
    _geometry(project, auth)
    events = ap.read_events(project)
    assert len(events) == 4
    assert ap.verify_ledger(project) is True


# ---------------------------------------------------------------------------
# Actor resolution
# ---------------------------------------------------------------------------


def test_resolve_approval_actor_accepts_analyst_and_admin(auth):
    analyst = ap.resolve_approval_actor(auth, "synth_analyst", SYNTH_PROJECT_ID)
    assert analyst["role"] == "analyst"
    admin = ap.resolve_approval_actor(auth, "synth_admin", SYNTH_PROJECT_ID)
    assert admin["role"] == "admin"
    assert admin["display_name"] == "Synthetic Admin"


def test_resolve_approval_actor_refuses_ra(auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.resolve_approval_actor(auth, "synth_ra", SYNTH_PROJECT_ID)
    assert excinfo.value.code == "approval_actor_forbidden"


def test_resolve_approval_actor_refuses_a_disabled_account(auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.resolve_approval_actor(auth, "synth_disabled", SYNTH_PROJECT_ID)
    assert excinfo.value.code == "approval_actor_forbidden"


def test_resolve_approval_actor_refuses_an_unknown_account(auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.resolve_approval_actor(auth, "nobody", SYNTH_PROJECT_ID)
    assert excinfo.value.code == "approval_actor_forbidden"


def test_resolve_approval_actor_refuses_a_foreign_project(auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.resolve_approval_actor(auth, "synth_other", SYNTH_PROJECT_ID)
    assert excinfo.value.code == "approval_actor_forbidden"


def test_resolve_approval_actor_refuses_an_empty_username(auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.resolve_approval_actor(auth, "   ", SYNTH_PROJECT_ID)
    assert excinfo.value.code == "approval_actor_forbidden"


def test_resolve_approval_actor_refuses_malformed_auth():
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.resolve_approval_actor(None, "synth_admin", SYNTH_PROJECT_ID)
    assert excinfo.value.code == "service_input_invalid"


def test_resolve_approval_actor_refuses_an_empty_project_id(auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.resolve_approval_actor(auth, "synth_admin", "")
    assert excinfo.value.code == "service_input_invalid"


def test_resolve_admin_actor_accepts_only_admin(auth):
    assert ap.resolve_admin_actor(auth, "synth_admin", SYNTH_PROJECT_ID)["role"] == "admin"
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.resolve_admin_actor(auth, "synth_analyst", SYNTH_PROJECT_ID)
    assert excinfo.value.code == "approval_actor_forbidden"


# ---------------------------------------------------------------------------
# State and current lookup
# ---------------------------------------------------------------------------


def test_current_state_head_hash_is_never_empty(project, auth, bids):
    empty = ap.current_state(project)
    assert empty.head_hash == "0" * 64
    _geometry(project, auth)
    populated = ap.current_state(project)
    assert populated.head_hash == populated.events[-1]["event_hash"]
    assert len(populated.head_hash) == 64


def test_current_approval_returns_the_latest_active_event(project, auth, bids):
    first = _geometry(project, auth)
    second = ap.record_approval(
        project,
        kind="geometry_input",
        subject=SUBJECT,
        session=SESSION,
        payload={"marker": "superseding"},
        reason=REASON,
        auth=auth,
        username="synth_analyst",
        config_project_id=SYNTH_PROJECT_ID,
    )
    current = ap.current_approval(
        project, kind="geometry_input", subject=SUBJECT, session=SESSION
    )
    assert current["approval_id"] == second["approval_id"]
    assert current["approval_id"] != first["approval_id"]


def test_current_approval_by_id_requires_matching_scope(project, auth, bids):
    event = _geometry(project, auth)
    assert (
        ap.current_approval(
            project,
            kind="geometry_input",
            subject=SUBJECT,
            session=SESSION,
            approval_id=event["approval_id"],
        )["approval_id"]
        == event["approval_id"]
    )
    assert (
        ap.current_approval(
            project,
            kind="identity_input",
            subject=SUBJECT,
            session=SESSION,
            approval_id=event["approval_id"],
        )
        is None
    )
    assert (
        ap.current_approval(
            project,
            kind="geometry_input",
            subject=OTHER_SUBJECT,
            session=SESSION,
            approval_id=event["approval_id"],
        )
        is None
    )


def test_current_approval_never_matches_pilot_implicitly(project, auth):
    ap.approve_pilot_include(
        project,
        subject=SUBJECT,
        session=SESSION,
        identity_status="review_required",
        override_reason_code="review_required",
        identity_evidence_sha256=EVIDENCE,
        reason=REASON,
        auth=auth,
        username="synth_analyst",
        project_id=SYNTH_PROJECT_ID,
    )
    assert (
        ap.current_approval(
            project, kind="identity_input", subject=SUBJECT, session=SESSION
        )
        is None
    )
    explicit = ap.current_approval(
        project,
        kind="identity_input",
        subject=SUBJECT,
        session=SESSION,
        include_pilot=True,
    )
    assert explicit["kind"] == "pilot_include"


def test_current_approval_refuses_an_unknown_kind(project):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.current_approval(
            project, kind="nope", subject=SUBJECT, session=SESSION
        )
    assert excinfo.value.code == "service_input_invalid"


def test_current_approval_refuses_a_path_like_subject(project):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.current_approval(
            project, kind="geometry_input", subject="../etc", session=SESSION
        )
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------


def test_record_approval_refuses_a_short_reason(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.record_approval(
            project,
            kind="geometry_input",
            subject=SUBJECT,
            session=SESSION,
            payload={"a": 1},
            reason="   short  ",
            auth=auth,
            username="synth_analyst",
            config_project_id=SYNTH_PROJECT_ID,
        )
    assert excinfo.value.code == "approval_reason_too_short"


def test_record_approval_refuses_a_project_mismatch(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.record_approval(
            project,
            kind="geometry_input",
            subject=SUBJECT,
            session=SESSION,
            payload={"a": 1},
            reason=REASON,
            auth=auth,
            username="synth_analyst",
            config_project_id="otherproj",
        )
    assert excinfo.value.code == "approval_project_mismatch"


def test_record_approval_refuses_a_control_character_in_the_payload(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.record_approval(
            project,
            kind="geometry_input",
            subject=SUBJECT,
            session=SESSION,
            payload={"note": "line\nbreak"},
            reason=REASON,
            auth=auth,
            username="synth_analyst",
            config_project_id=SYNTH_PROJECT_ID,
        )
    assert excinfo.value.code == "service_payload_not_json_safe"


def test_record_approval_refuses_a_non_mapping_payload(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.record_approval(
            project,
            kind="geometry_input",
            subject=SUBJECT,
            session=SESSION,
            payload=["not", "a", "mapping"],
            reason=REASON,
            auth=auth,
            username="synth_analyst",
            config_project_id=SYNTH_PROJECT_ID,
        )
    assert excinfo.value.code == "service_input_invalid"


def test_record_approval_refuses_a_revocation_kind(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.record_approval(
            project,
            kind=ap.REVOCATION_KIND,
            payload={"target_approval_id": "x"},
            reason=REASON,
            auth=auth,
            username="synth_analyst",
            config_project_id=SYNTH_PROJECT_ID,
        )
    assert excinfo.value.code == "service_input_invalid"


def test_record_approval_event_shape(project, auth, bids):
    event = _geometry(project, auth)
    assert set(event) == {
        "schema_version",
        "event_id",
        "approval_id",
        "kind",
        "timestamp",
        "actor",
        "role",
        "project_id",
        "subject",
        "session",
        "reason",
        "payload",
        "prev_hash",
        "event_hash",
    }
    assert event["actor"] == "synth_analyst"
    assert event["role"] == "analyst"
    assert event["subject"] == SUBJECT
    assert event["session"] == SESSION
    assert event["reason"] == REASON


def test_revoke_approval_marks_the_target_revoked(project, auth, bids):
    event = _geometry(project, auth)
    revocation = ap.revoke_approval(
        project,
        target_approval_id=event["approval_id"],
        reason=REASON,
        auth=auth,
        username="synth_admin",
        project_id=SYNTH_PROJECT_ID,
    )
    assert revocation["kind"] == ap.REVOCATION_KIND
    assert revocation["approval_id"] == ""
    assert revocation["payload"]["target_approval_id"] == event["approval_id"]
    state = ap.current_state(project)
    assert event["approval_id"] in state.revoked_approval_ids
    assert (
        ap.current_approval(
            project, kind="geometry_input", subject=SUBJECT, session=SESSION
        )
        is None
    )


def test_revoke_approval_refuses_an_unknown_target(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.revoke_approval(
            project,
            target_approval_id="missing",
            reason=REASON,
            auth=auth,
            username="synth_admin",
            project_id=SYNTH_PROJECT_ID,
        )
    assert excinfo.value.code == "approval_not_active"


def test_revoke_approval_refuses_a_second_revocation(project, auth, bids):
    event = _geometry(project, auth)
    for _ in range(1):
        ap.revoke_approval(
            project,
            target_approval_id=event["approval_id"],
            reason=REASON,
            auth=auth,
            username="synth_admin",
            project_id=SYNTH_PROJECT_ID,
        )
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.revoke_approval(
            project,
            target_approval_id=event["approval_id"],
            reason=REASON,
            auth=auth,
            username="synth_admin",
            project_id=SYNTH_PROJECT_ID,
        )
    assert excinfo.value.code == "approval_not_active"


def test_revoke_approval_requires_a_fresh_actor(project, auth, bids):
    event = _geometry(project, auth)
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.revoke_approval(
            project,
            target_approval_id=event["approval_id"],
            reason=REASON,
            auth=auth,
            username="synth_ra",
            project_id=SYNTH_PROJECT_ID,
        )
    assert excinfo.value.code == "approval_actor_forbidden"


# ---------------------------------------------------------------------------
# Geometry approvals
# ---------------------------------------------------------------------------


def test_approve_geometry_input_payload(project, auth, bids):
    event = _geometry(project, auth)
    payload = event["payload"]
    assert payload["method"] == ap.GEOMETRY_APPROVAL_METHOD
    assert payload["run_count"] == len(payload["runs"])
    assert [item["relative_path"] for item in payload["runs"]] == sorted(
        item["relative_path"] for item in payload["runs"]
    )
    assert "identity_evidence_sha256" not in payload


def test_approve_geometry_input_refuses_another_method(project, auth, bids):
    with pytest.raises(ServiceRefusal) as excinfo:
        _geometry(project, auth, method="unbiased_within_session_average")
    assert excinfo.value.code == "geometry_method_not_approved"


def test_approve_geometry_input_refuses_a_bad_hash(project, auth, bids):
    runs = list(_runs(project))
    runs[0] = T1RunFile(
        run_id=runs[0].run_id,
        relative_path=runs[0].relative_path,
        name=runs[0].name,
        sha256="not-a-hash",
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        _geometry(project, auth, runs=tuple(runs))
    assert excinfo.value.code == "t1_hash_invalid"


def test_approve_geometry_input_refuses_a_foreign_path(project, auth, bids):
    runs = list(_runs(project))
    runs[0] = T1RunFile(
        run_id=runs[0].run_id,
        relative_path=f"{OTHER_SUBJECT}/{SESSION}/anat/{runs[0].name}",
        name=runs[0].name,
        sha256=runs[0].sha256,
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        _geometry(project, auth, runs=tuple(runs))
    assert excinfo.value.code == "service_input_invalid"


def test_approve_geometry_input_refuses_a_traversal_path(project, auth, bids):
    runs = list(_runs(project))
    runs[0] = T1RunFile(
        run_id=runs[0].run_id,
        relative_path=f"{SUBJECT}/{SESSION}/anat/../../escape_T1w.nii.gz",
        name=runs[0].name,
        sha256=runs[0].sha256,
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        _geometry(project, auth, runs=tuple(runs))
    assert excinfo.value.code == "service_input_invalid"


def test_approve_geometry_input_refuses_no_runs(project, auth, bids):
    with pytest.raises(ServiceRefusal) as excinfo:
        _geometry(project, auth, runs=())
    assert excinfo.value.code == "service_input_invalid"


def test_approve_geometry_input_refuses_a_non_sequence(project, auth, bids):
    with pytest.raises(ServiceRefusal) as excinfo:
        _geometry(project, auth, runs="not-a-sequence")
    assert excinfo.value.code == "service_input_invalid"


def test_approve_geometry_input_accepts_mappings(project, auth, bids):
    runs = [
        {"run_id": run.run_id, "relative_path": run.relative_path, "sha256": run.sha256}
        for run in _runs(project)
    ]
    event = _geometry(project, auth, runs=runs)
    assert event["payload"]["run_count"] == len(runs)


# ---------------------------------------------------------------------------
# Identity approvals
# ---------------------------------------------------------------------------


def test_approve_identity_input_payload(project, auth):
    event = _identity(project, auth)
    assert event["payload"] == {
        "identity_status": "approved",
        "identity_evidence_sha256": EVIDENCE,
        "strong_conflict": False,
    }


@pytest.mark.parametrize("spelling", ["rejected", "Rejected", "REJECTED", "reject"])
def test_approve_identity_input_never_approves_a_rejection(project, auth, spelling):
    with pytest.raises(ServiceRefusal) as excinfo:
        _identity(project, auth, identity_status=spelling)
    assert excinfo.value.code == "identity_not_approvable"


@pytest.mark.parametrize("spelling", ["unknown", "pending", "", "approve?"])
def test_approve_identity_input_refuses_unknown_spellings(project, auth, spelling):
    with pytest.raises(ServiceRefusal) as excinfo:
        _identity(project, auth, identity_status=spelling)
    assert excinfo.value.code == "identity_not_approvable"


@pytest.mark.parametrize("spelling", ["review_required", "review", "needs_review"])
def test_approve_identity_input_directs_review_to_the_pilot_flow(project, auth, spelling):
    with pytest.raises(ServiceRefusal) as excinfo:
        _identity(project, auth, identity_status=spelling)
    assert excinfo.value.code == "identity_pilot_required"


def test_approve_identity_input_requires_a_64_hex_evidence(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        _identity(project, auth, identity_evidence_sha256="abc")
    assert excinfo.value.code == "service_input_invalid"


def test_approve_identity_input_strong_conflict_needs_the_capability(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        _identity(project, auth, strong_conflict=True, username="synth_analyst")
    assert excinfo.value.code == "identity_strong_conflict_forbidden"


def test_approve_identity_input_strong_conflict_allows_the_capability(project, auth):
    event = _identity(project, auth, strong_conflict=True, username="synth_confirm")
    assert event["payload"]["strong_conflict"] is True


def test_approve_identity_input_strong_conflict_allows_an_admin(project, auth):
    event = _identity(project, auth, strong_conflict=True, username="synth_admin")
    assert event["payload"]["strong_conflict"] is True


# ---------------------------------------------------------------------------
# Pilot includes
# ---------------------------------------------------------------------------


def _pilot(project, auth, **kwargs):
    payload = {
        "subject": SUBJECT,
        "session": SESSION,
        "identity_status": "review_required",
        "override_reason_code": "review_required",
        "identity_evidence_sha256": EVIDENCE,
        "reason": REASON,
        "auth": auth,
        "username": "synth_analyst",
        "project_id": SYNTH_PROJECT_ID,
    }
    payload.update(kwargs)
    return ap.approve_pilot_include(project, **payload)


def test_approve_pilot_include_payload(project, auth):
    event = _pilot(project, auth)
    assert event["payload"] == {
        "identity_status": "review_required",
        "override_reason_code": "review_required",
        "identity_evidence_sha256": EVIDENCE,
    }


@pytest.mark.parametrize("spelling", ["rejected", "Rejected", "unknown", "conflict"])
def test_approve_pilot_include_never_overrides_a_rejection(project, auth, spelling):
    with pytest.raises(ServiceRefusal) as excinfo:
        _pilot(project, auth, identity_status=spelling)
    assert excinfo.value.code == "identity_not_approvable"


def test_approve_pilot_include_review_override_needs_a_review_status(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        _pilot(project, auth, identity_status="approved")
    assert excinfo.value.code == "pilot_reason_code_mismatch"


@pytest.mark.parametrize("code", ["single_session", "excluded"])
@pytest.mark.parametrize("status", ["approved", "review_required"])
def test_approve_pilot_include_allows_the_other_codes(project, auth, code, status):
    event = _pilot(project, auth, override_reason_code=code, identity_status=status)
    assert event["payload"]["override_reason_code"] == code


def test_approve_pilot_include_refuses_an_unknown_code(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        _pilot(project, auth, override_reason_code="whatever")
    assert excinfo.value.code == "pilot_reason_code_invalid"


def test_approve_pilot_include_requires_a_reason(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        _pilot(project, auth, reason="short")
    assert excinfo.value.code == "approval_reason_too_short"


def test_pilot_includes_for_inventory_returns_current_events(project, auth):
    event = _pilot(project, auth)
    includes = ap.pilot_includes_for_inventory(project)
    assert includes == [
        {
            "subject": SUBJECT,
            "session": SESSION,
            "approval_id": event["approval_id"],
            "reason": REASON,
        }
    ]


def test_pilot_includes_for_inventory_drops_a_stale_evidence(project, auth):
    _pilot(project, auth)
    assert (
        ap.pilot_includes_for_inventory(
            project, identity_evidence_lookup=lambda subject, session: OTHER_EVIDENCE
        )
        == []
    )
    assert (
        len(
            ap.pilot_includes_for_inventory(
                project, identity_evidence_lookup=lambda subject, session: EVIDENCE
            )
        )
        == 1
    )


def test_pilot_includes_for_inventory_drops_a_revoked_event(project, auth):
    event = _pilot(project, auth)
    ap.revoke_approval(
        project,
        target_approval_id=event["approval_id"],
        reason=REASON,
        auth=auth,
        username="synth_admin",
        project_id=SYNTH_PROJECT_ID,
    )
    assert ap.pilot_includes_for_inventory(project) == []


def test_pilot_includes_for_inventory_keeps_the_latest_per_session(project, auth):
    first = _pilot(project, auth)
    second = _pilot(project, auth, identity_evidence_sha256=OTHER_EVIDENCE)
    includes = ap.pilot_includes_for_inventory(project)
    assert len(includes) == 1
    assert includes[0]["approval_id"] == second["approval_id"] != first["approval_id"]


def test_pilot_includes_for_inventory_honours_active_only_for(project, auth):
    _pilot(project, auth)
    assert ap.pilot_includes_for_inventory(project, active_only_for=set()) == []
    assert (
        len(
            ap.pilot_includes_for_inventory(
                project, active_only_for={(SUBJECT, SESSION)}
            )
        )
        == 1
    )


def test_pilot_includes_for_inventory_refuses_a_malformed_filter(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.pilot_includes_for_inventory(project, active_only_for=["not-a-pair"])
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Single-run exceptions
# ---------------------------------------------------------------------------


def _single(project, auth, **kwargs):
    payload = {
        "subject": SUBJECT,
        "session": SESSION,
        "run": _runs(project)[0],
        "reason": REASON,
        "auth": auth,
        "username": "synth_analyst",
        "project_id": SYNTH_PROJECT_ID,
    }
    payload.update(kwargs)
    return ap.approve_single_run_exception(project, **payload)


def test_approve_single_run_exception_payload(project, auth, bids):
    event = _single(project, auth)
    assert event["payload"]["mode"] == "single_run_copy"
    assert set(event["payload"]["run"]) == {"run_id", "relative_path", "sha256"}


def test_single_run_exception_from_event(project, auth, bids):
    event = _single(project, auth)
    exception = ap.single_run_exception_from_event(event)
    assert exception.approval_id == event["approval_id"]
    assert exception.reason == REASON


def test_single_run_exception_from_event_refuses_another_kind(project, auth, bids):
    event = _geometry(project, auth)
    with pytest.raises(ServiceRefusal) as excinfo:
        ap.single_run_exception_from_event(event)
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Currency
# ---------------------------------------------------------------------------


def _currency(project, **kwargs):
    payload = {
        "subject": SUBJECT,
        "session": SESSION,
        "current_runs": _runs(project),
        "identity_evidence_sha256": EVIDENCE,
    }
    payload.update(kwargs)
    return ap.require_current_input_approvals(project, **payload)


def test_require_current_input_approvals_happy(project, auth, bids):
    geometry = _geometry(project, auth)
    identity = _identity(project, auth)
    current = _currency(project)
    assert current.geometry_approval_id == geometry["approval_id"]
    assert current.identity_approval_id == identity["approval_id"]
    assert current.single_run_exception is None
    assert current.to_dict()["has_pilot_include"] is False


def test_require_current_input_approvals_refuses_a_corrupt_ledger(project, auth, bids):
    _geometry(project, auth)
    _identity(project, auth)
    lines = _lines(project)
    event = json.loads(lines[0])
    event["reason"] = "tampered"
    _rewrite(project, [json.dumps(event, sort_keys=True, separators=(",", ":"))])
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project)
    assert excinfo.value.code == "approval_ledger_corrupt"


def test_require_current_input_approvals_refuses_a_missing_geometry(project, auth, bids):
    _identity(project, auth)
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project)
    assert excinfo.value.code == "approval_stale_or_missing"
    assert excinfo.value.details["kind"] == "geometry_input"


def test_require_current_input_approvals_refuses_a_changed_run_hash(project, auth, bids):
    _geometry(project, auth)
    _identity(project, auth)
    runs = list(_runs(project))
    runs[0] = T1RunFile(
        run_id=runs[0].run_id,
        relative_path=runs[0].relative_path,
        name=runs[0].name,
        sha256="c" * 64,
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project, current_runs=tuple(runs))
    assert excinfo.value.details["kind"] == "geometry_input"


def test_require_current_input_approvals_refuses_reordered_runs(project, auth, bids):
    _geometry(project, auth)
    _identity(project, auth)
    runs = tuple(reversed(_runs(project)))
    # A reordered but identical run set is still current: the canonical sort
    # means order can neither cause a false mismatch nor hide a change.
    assert _currency(project, current_runs=runs).geometry_approval_id


def test_require_current_input_approvals_refuses_a_stale_identity(project, auth, bids):
    _geometry(project, auth)
    _identity(project, auth)
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project, identity_evidence_sha256=OTHER_EVIDENCE)
    assert excinfo.value.details["kind"] == "identity_input"


def test_require_current_input_approvals_refuses_a_revoked_identity(project, auth, bids):
    _geometry(project, auth)
    identity = _identity(project, auth)
    ap.revoke_approval(
        project,
        target_approval_id=identity["approval_id"],
        reason=REASON,
        auth=auth,
        username="synth_admin",
        project_id=SYNTH_PROJECT_ID,
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project)
    assert excinfo.value.details["kind"] == "identity_input"


def test_require_current_input_approvals_accepts_a_current_pilot(project, auth, bids):
    _geometry(project, auth)
    pilot = _pilot(project, auth)
    current = _currency(project, allow_pilot_identity=True)
    assert current.identity_approval_id == pilot["approval_id"]
    assert current.pilot_event is not None
    assert current.pilot_include["approval_id"] == pilot["approval_id"]
    assert current.to_dict()["has_pilot_include"] is True


def test_require_current_input_approvals_refuses_a_pilot_without_the_flag(project, auth, bids):
    _geometry(project, auth)
    _pilot(project, auth)
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project)
    assert excinfo.value.details["kind"] == "identity_input"


def test_require_current_input_approvals_refuses_a_stale_pilot(project, auth, bids):
    _geometry(project, auth)
    _pilot(project, auth)
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project, allow_pilot_identity=True, identity_evidence_sha256=OTHER_EVIDENCE)
    assert excinfo.value.details["kind"] == "identity_input"


def test_require_current_input_approvals_can_skip_identity(project, auth, bids):
    _geometry(project, auth)
    current = _currency(project, require_identity=False)
    assert current.identity_approval_id == ""
    assert current.identity_event is None


def test_require_current_input_approvals_requires_a_single_run_exception(project, auth, tmp_path):
    make_bids_tree(project.bids_dir, {SUBJECT: [SESSION]}, runs=1)
    _geometry(project, auth)
    _identity(project, auth)
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project)
    assert excinfo.value.details["kind"] == "single_run_exception"


def test_require_current_input_approvals_returns_the_single_run_exception(project, auth):
    make_bids_tree(project.bids_dir, {SUBJECT: [SESSION]}, runs=1)
    _geometry(project, auth)
    _identity(project, auth)
    event = _single(project, auth)
    current = _currency(project)
    assert current.single_run_exception is not None
    assert current.single_run_exception.approval_id == event["approval_id"]


def test_require_current_input_approvals_ignores_an_exception_for_multi_run(project, auth, bids):
    _geometry(project, auth)
    _identity(project, auth)
    _single(project, auth)
    current = _currency(project)
    assert current.single_run_exception is None


def test_require_current_input_approvals_refuses_a_required_exception_for_multi_run(
    project, auth, bids
):
    _geometry(project, auth)
    _identity(project, auth)
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project, single_run_required=True)
    assert excinfo.value.code == "single_run_exception_invalid"


def test_require_current_input_approvals_refuses_a_bad_evidence_hash(project, auth, bids):
    _geometry(project, auth)
    _identity(project, auth)
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project, identity_evidence_sha256="nope")
    assert excinfo.value.code == "service_input_invalid"


def test_require_current_input_approvals_refuses_no_runs(project, auth, bids):
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project, current_runs=())
    assert excinfo.value.code == "service_input_invalid"


def test_disabled_approver_invalidates_the_approval(project, auth, bids):
    _geometry(project, auth, username="synth_analyst")
    _identity(project, auth, username="synth_analyst")
    assert _currency(project, auth=auth)
    # Demote the analyst to a non-approver role.
    users = yaml.safe_load(Path(auth["users_file"]).read_text(encoding="utf-8"))
    users["users"]["synth_analyst"]["role"] = "ra"
    Path(auth["users_file"]).write_text(
        yaml.safe_dump(users, sort_keys=True), encoding="utf-8"
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project, auth=auth)
    assert excinfo.value.code == "approval_actor_invalidated"


def test_approver_who_lost_project_access_invalidates_the_approval(project, auth, bids):
    _geometry(project, auth, username="synth_analyst")
    _identity(project, auth, username="synth_analyst")
    users = yaml.safe_load(Path(auth["users_file"]).read_text(encoding="utf-8"))
    users["users"]["synth_analyst"]["projects"] = ["otherproj"]
    Path(auth["users_file"]).write_text(yaml.safe_dump(users, sort_keys=True), encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project, auth=auth)
    assert excinfo.value.code == "approval_actor_invalidated"


def test_strong_conflict_approver_must_still_confirm_identity(project, auth, bids):
    _geometry(project, auth)
    _identity(project, auth, strong_conflict=True, username="synth_confirm")
    assert _currency(project, auth=auth)
    users = yaml.safe_load(Path(auth["users_file"]).read_text(encoding="utf-8"))
    users["users"]["synth_confirm"]["permissions"] = []
    Path(auth["users_file"]).write_text(yaml.safe_dump(users, sort_keys=True), encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        _currency(project, auth=auth)
    assert excinfo.value.code == "approval_actor_invalidated"


def test_currency_without_auth_skips_the_actor_recheck(project, auth, bids):
    _geometry(project, auth)
    _identity(project, auth)
    assert _currency(project).geometry_approval_id


# ---------------------------------------------------------------------------
# Import isolation
# ---------------------------------------------------------------------------


def test_module_import_loads_no_ui_or_transport():
    script = (
        "import sys; sys.path[:0] = [%r, %r]\n"
        "import neuconn_app.utils.fastsurfer_approvals\n"
        "bad = [name for name in ('streamlit', 'paramiko', 'subprocess')"
        " if name in sys.modules]\n"
        "assert not bad, bad\n"
        "print('clean')\n"
    ) % (str(REPO_ROOT), str(REPO_ROOT / "neuconn_app"))
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, cwd=str(REPO_ROOT)
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout


def test_service_refusal_shape():
    refusal = ap.refuse("some_code", "a message", key="value")
    assert isinstance(refusal, RuntimeError)
    assert refusal.code == "some_code"
    assert refusal.details == {"key": "value"}
    assert refusal.refusals == ()
    assert refusal.to_dict()["code"] == "some_code"
    assert "[some_code]" in str(refusal)


def test_canonical_json_and_hash_are_deterministic():
    payload = {"b": 1, "a": [2, {"c": "x"}]}
    assert ap.canonical_json(payload) == ap.canonical_json(dict(reversed(list(payload.items()))))
    assert len(ap.hash_payload(payload)) == 64
    with pytest.raises(ServiceRefusal):
        ap.canonical_json({"bad": object()})


def test_utc_now_iso_has_an_offset():
    stamp = ap.utc_now_iso()
    assert stamp.endswith("+00:00")
    assert "T" in stamp


# ---------------------------------------------------------------------------
# Idempotent identical approvals (stage 2b-i review fix)
# ---------------------------------------------------------------------------


def test_duplicate_geometry_approval_returns_the_existing_event(project, auth, bids):
    first = _geometry(project, auth)
    before = len(ap.read_events(project))
    second = _geometry(project, auth)
    assert second["approval_id"] == first["approval_id"]
    assert second["event_id"] == first["event_id"]
    assert len(ap.read_events(project)) == before


def test_duplicate_identity_approval_returns_the_existing_event(project, auth):
    first = _identity(project, auth)
    second = _identity(project, auth)
    assert second["approval_id"] == first["approval_id"]
    assert len(ap.read_events(project)) == 1


def test_duplicate_pilot_approval_returns_the_existing_event(project, auth):
    first = _pilot(project, auth)
    second = _pilot(project, auth)
    assert second["approval_id"] == first["approval_id"]
    assert len(ap.read_events(project)) == 1


def test_duplicate_single_run_approval_returns_the_existing_event(project, auth, bids):
    first = _single(project, auth)
    second = _single(project, auth)
    assert second["approval_id"] == first["approval_id"]
    assert len(ap.read_events(project)) == 1


def test_duplicate_approval_keeps_the_original_currency(project, auth, bids):
    first = _geometry(project, auth)
    _identity(project, auth)
    _geometry(project, auth)
    current = _currency(project)
    assert current.geometry_approval_id == first["approval_id"]


def test_changed_payload_appends_and_supersedes(project, auth, bids):
    first = _geometry(project, auth)
    runs = list(_runs(project))
    runs[0] = T1RunFile(
        run_id=runs[0].run_id,
        relative_path=runs[0].relative_path,
        name=runs[0].name,
        sha256="d" * 64,
    )
    second = _geometry(project, auth, runs=tuple(runs))
    assert second["approval_id"] != first["approval_id"]
    assert len(ap.read_events(project)) == 2
    current = ap.current_approval(
        project, kind="geometry_input", subject=SUBJECT, session=SESSION
    )
    assert current["approval_id"] == second["approval_id"]


def test_revoked_identical_approval_does_not_count_as_active(project, auth, bids):
    first = _geometry(project, auth)
    ap.revoke_approval(
        project,
        target_approval_id=first["approval_id"],
        reason=REASON,
        auth=auth,
        username="synth_admin",
        project_id=SYNTH_PROJECT_ID,
    )
    second = _geometry(project, auth)
    assert second["approval_id"] != first["approval_id"]
    assert len(ap.read_events(project)) == 3  # approval + revocation + re-approval
    current = ap.current_approval(
        project, kind="geometry_input", subject=SUBJECT, session=SESSION
    )
    assert current["approval_id"] == second["approval_id"]


def test_duplicate_approval_still_refuses_a_short_reason(project, auth, bids):
    _geometry(project, auth)
    with pytest.raises(ServiceRefusal) as excinfo:
        _geometry(project, auth, reason="short")
    assert excinfo.value.code == "approval_reason_too_short"
    assert len(ap.read_events(project)) == 1


def test_duplicate_approval_still_refuses_an_unauthorised_actor(project, auth, bids):
    _geometry(project, auth)
    with pytest.raises(ServiceRefusal) as excinfo:
        _geometry(project, auth, username="synth_ra")
    assert excinfo.value.code == "approval_actor_forbidden"
    assert len(ap.read_events(project)) == 1


def test_duplicate_approval_still_refuses_a_disabled_actor(project, auth, bids):
    _geometry(project, auth)
    with pytest.raises(ServiceRefusal) as excinfo:
        _geometry(project, auth, username="synth_disabled")
    assert excinfo.value.code == "approval_actor_forbidden"
    assert len(ap.read_events(project)) == 1


def test_revoking_a_superseding_approval_restores_the_earlier_one(project, auth, bids):
    original = _geometry(project, auth)
    runs = list(_runs(project))
    runs[0] = T1RunFile(
        run_id=runs[0].run_id,
        relative_path=runs[0].relative_path,
        name=runs[0].name,
        sha256="d" * 64,
    )
    superseding = _geometry(project, auth, runs=tuple(runs))
    assert (
        ap.current_approval(
            project, kind="geometry_input", subject=SUBJECT, session=SESSION
        )["approval_id"]
        == superseding["approval_id"]
    )
    ap.revoke_approval(
        project,
        target_approval_id=superseding["approval_id"],
        reason=REASON,
        auth=auth,
        username="synth_admin",
        project_id=SYNTH_PROJECT_ID,
    )
    restored = ap.current_approval(
        project, kind="geometry_input", subject=SUBJECT, session=SESSION
    )
    assert restored["approval_id"] == original["approval_id"]
    _identity(project, auth)
    current = _currency(project)
    assert current.geometry_approval_id == original["approval_id"]
