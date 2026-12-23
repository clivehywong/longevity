"""Stage-2b-i tests for the read-only FastSurfer cohort view.

Everything is synthetic and lives in ``tmp_path``.  The central property under
test is that **nothing** in this module creates a directory or writes a file.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _extra in (REPO_ROOT, REPO_ROOT / "neuconn_app"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from neuconn_app.utils import fastsurfer_cohort_view as cv  # noqa: E402
from neuconn_app.utils import identity_ledger  # noqa: E402
from neuconn_app.utils.fastsurfer_approvals import ServiceRefusal  # noqa: E402
from neuconn_app.utils.fastsurfer_t1 import sha256_path  # noqa: E402
from tests.fastsurfer_service_fixtures import (  # noqa: E402
    make_bids_tree,
    make_project,
    record_identity_decision,
    service_config,
    snapshot_tree,
    write_json,
)

SUBJECT = "sub-901"
OTHER_SUBJECT = "sub-902"
SESSIONS = ("ses-01", "ses-02")


@pytest.fixture()
def project(tmp_path):
    return make_project(tmp_path)


@pytest.fixture()
def config(project):
    return service_config(project_root=project.root)


@pytest.fixture()
def bids(project):
    make_bids_tree(
        project.bids_dir, {SUBJECT: list(SESSIONS), OTHER_SUBJECT: list(SESSIONS)}
    )


def _write_job(
    project,
    job_id,
    *,
    subject,
    session,
    status="committed",
    t1_identity=None,
    data_checks=None,
    series=None,
):
    job_dir = Path(project.ingest_dir) / "jobs" / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    write_json(
        job_dir / "job.json",
        {
            "job_id": job_id,
            "project_id": project.id,
            "subject": subject,
            "session": session,
            "status": status,
            "created_at": "2026-01-01T00:00:00+00:00",
            "committed_at": "2026-01-01T00:00:00+00:00",
            "series_count": len(series or ()),
        },
    )
    if t1_identity is not None:
        write_json(job_dir / "t1_identity.json", t1_identity)
    if data_checks is not None:
        write_json(job_dir / "data_checks.json", data_checks)
    if series is not None:
        write_json(job_dir / "series.json", {"series": list(series)})
    return job_dir


# ---------------------------------------------------------------------------
# Zero-write property
# ---------------------------------------------------------------------------


def test_read_helpers_write_nothing(project, config, bids):
    _write_job(
        project,
        "job-synth-1",
        subject=SUBJECT,
        session="ses-01",
        t1_identity={"status": "warn", "code": "identity_t1_low", "reason": "synthetic"},
    )
    before = snapshot_tree(project.root)
    cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    cv.build_identity_records(project, [(SUBJECT, "ses-01"), (SUBJECT, "ses-02")])
    cv.read_local_exclusions(project, config)
    cv.load_participant_rows(project.bids_dir)
    cv.build_local_inventory(project, config)
    cv.enumerate_session_t1(project, SUBJECT, "ses-01")
    assert snapshot_tree(project.root) == before


def test_read_helpers_never_create_the_excluded_directory(project, config, bids):
    excluded = Path(project.root) / "bids_excluded"
    assert not excluded.exists()
    assert cv.read_local_exclusions(project, config) == ()
    assert not excluded.exists()


def test_read_helpers_never_create_a_participants_file(project, config, bids):
    assert not (Path(project.bids_dir) / "participants.tsv").exists()
    rows = cv.load_participant_rows(project.bids_dir)
    assert rows
    assert not (Path(project.bids_dir) / "participants.tsv").exists()


# ---------------------------------------------------------------------------
# Identity evidence
# ---------------------------------------------------------------------------


def test_clean_session_is_approved_with_empty_flags(project, bids):
    evidence = cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    assert evidence["status"] == "approved"
    assert evidence["flags"] == ()
    assert evidence["strong_conflict"] is False
    assert evidence["identity_ledger_ok"] is True
    assert len(evidence["identity_evidence_sha256"]) == 64


def test_open_case_makes_the_session_review_required(project, bids):
    _write_job(
        project,
        "job-synth-1",
        subject=SUBJECT,
        session="ses-01",
        t1_identity={"status": "warn", "code": "identity_t1_low", "reason": "synthetic"},
    )
    evidence = cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    assert evidence["status"] == "review_required"
    assert "identity_review_open" in evidence["flags"]
    assert evidence["reasons"]


def test_open_case_does_not_touch_another_session(project, bids):
    _write_job(
        project,
        "job-synth-1",
        subject=SUBJECT,
        session="ses-01",
        t1_identity={"status": "warn", "code": "identity_t1_low", "reason": "synthetic"},
    )
    other = cv.identity_evidence_for_session(project, SUBJECT, "ses-02")
    assert other["status"] == "approved"
    assert other["flags"] == ()


def test_subject_wide_case_blocks_every_session(project, bids):
    # ``build_identity_cases`` refuses an empty session (SessionKey), so a
    # subject-wide case is exercised directly against the matcher: a case with no
    # session must attach to every session of its subject.
    cases = (
        {
            "case_id": "case-wide",
            "subject": SUBJECT,
            "session": "",
            "status": "open",
            "historical": False,
            "strong_conflict": False,
            "evidence_sha": "a" * 64,
        },
    )
    for session in SESSIONS:
        evidence = cv._evidence_for(
            project, cases, (), subject=SUBJECT, session=session
        )
        assert evidence["status"] == "review_required", session
        assert "identity_review_open" in evidence["flags"]


def test_subject_wide_ledger_event_reaches_every_session(project, bids):
    event = record_identity_decision(
        project,
        case_id="case-wide-event",
        subject=SUBJECT,
        session="",
        decision="escalate",
        evidence_sha="a" * 64,
    )
    events = (event,)
    for session in SESSIONS:
        evidence = cv._evidence_for(
            project, (), events, subject=SUBJECT, session=session
        )
        assert evidence["identity_evidence_sha256"]


def test_strong_conflict_is_reported(project, bids):
    _write_job(
        project,
        "job-synth-1",
        subject=SUBJECT,
        session="ses-01",
        data_checks={"patient_identity_count": 2},
    )
    evidence = cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    assert evidence["status"] == "review_required"
    assert evidence["strong_conflict"] is True


def test_case_of_another_subject_is_ignored(project, bids):
    _write_job(
        project,
        "job-synth-other",
        subject=OTHER_SUBJECT,
        session="ses-01",
        t1_identity={"status": "warn", "code": "identity_t1_low", "reason": "synthetic"},
    )
    evidence = cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    assert evidence["status"] == "approved"


def test_evidence_hash_changes_when_the_relevant_case_changes(project, bids):
    before = cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    _write_job(
        project,
        "job-synth-1",
        subject=SUBJECT,
        session="ses-01",
        t1_identity={"status": "warn", "code": "identity_t1_low", "reason": "synthetic"},
    )
    after = cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    assert before["identity_evidence_sha256"] != after["identity_evidence_sha256"]


def test_evidence_hash_is_unaffected_by_another_subjects_ledger_append(project, bids):
    _write_job(
        project,
        "job-synth-1",
        subject=SUBJECT,
        session="ses-01",
        t1_identity={"status": "warn", "code": "identity_t1_low", "reason": "synthetic"},
    )
    before = cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    record_identity_decision(
        project,
        case_id="case-other-subject",
        subject=OTHER_SUBJECT,
        session="ses-01",
        decision="confirmed_same",
        evidence_sha="a" * 64,
    )
    after = cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    assert before["identity_evidence_sha256"] == after["identity_evidence_sha256"]


def test_evidence_hash_changes_when_this_subjects_decision_changes(project, bids):
    _write_job(
        project,
        "job-synth-1",
        subject=SUBJECT,
        session="ses-01",
        t1_identity={"status": "warn", "code": "identity_t1_low", "reason": "synthetic"},
    )
    cases = cv._load_identity_cases(project)
    case_id = next(
        case["case_id"]
        for case in cases
        if case.get("subject") == SUBJECT and case.get("session") == "ses-01"
    )
    before = cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    record_identity_decision(
        project,
        case_id=case_id,
        subject=SUBJECT,
        session="ses-01",
        decision="escalate",
        evidence_sha=str(cases[0]["evidence_sha"]),
    )
    after = cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    assert before["identity_evidence_sha256"] != after["identity_evidence_sha256"]
    assert after["status"] == "review_required"


def test_broken_identity_ledger_refuses_everything(project, bids):
    record_identity_decision(project, case_id="case-a")
    path = identity_ledger.ledger_path(project)
    lines = path.read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[0])
    event["note"] = "tampered note"
    path.write_text(
        json.dumps(event, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    assert excinfo.value.code == "identity_ledger_unverified"
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.build_identity_records(project, [(SUBJECT, "ses-01")])
    assert excinfo.value.code == "identity_ledger_unverified"


def test_identity_evidence_refuses_an_unsafe_label(project, bids):
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.identity_evidence_for_session(project, "../etc", "ses-01")
    assert excinfo.value.code == "cohort_view_label_invalid"


def test_identity_evidence_refuses_a_dotted_label(project, bids):
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.identity_evidence_for_session(project, "sub-991.1", "ses-01")
    assert excinfo.value.code == "cohort_view_label_invalid"


def test_identity_evidence_fails_closed_without_rules(project, bids):
    Path(project.rules_path).unlink()
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.identity_evidence_for_session(project, SUBJECT, "ses-01")
    assert excinfo.value.code == "identity_evidence_unavailable"


# ---------------------------------------------------------------------------
# Identity records
# ---------------------------------------------------------------------------


def test_build_identity_records_shape(project, bids):
    records = cv.build_identity_records(project, [(SUBJECT, "ses-01"), (SUBJECT, "ses-02")])
    assert len(records) == 2
    for record in records:
        assert set(record) == {"subject", "session", "status", "flags", "approval_id", "note"}
        assert record["flags"] == ()
        assert record["approval_id"] == ""


def test_build_identity_records_uses_the_approval_lookup(project, bids):
    records = cv.build_identity_records(
        project,
        [(SUBJECT, "ses-01")],
        approval_lookup=lambda subject, session: f"appr-{subject}-{session}",
    )
    assert records[0]["approval_id"] == f"appr-{SUBJECT}-ses-01"


def test_build_identity_records_deduplicates(project, bids):
    records = cv.build_identity_records(
        project, [(SUBJECT, "ses-01"), (SUBJECT, "ses-01")]
    )
    assert len(records) == 1


def test_build_identity_records_flags_only_on_review(project, bids):
    _write_job(
        project,
        "job-synth-1",
        subject=SUBJECT,
        session="ses-01",
        t1_identity={"status": "warn", "code": "identity_t1_low", "reason": "synthetic"},
    )
    records = cv.build_identity_records(project, [(SUBJECT, "ses-01"), (SUBJECT, "ses-02")])
    by_session = {record["session"]: record for record in records}
    assert by_session["ses-01"]["status"] == "review_required"
    assert by_session["ses-01"]["flags"]
    assert by_session["ses-02"]["status"] == "approved"
    assert by_session["ses-02"]["flags"] == ()


def test_build_identity_records_refuses_a_malformed_pair(project, bids):
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.build_identity_records(project, [("sub-901",)])
    assert excinfo.value.code == "cohort_view_input_invalid"


def test_build_identity_records_refuses_a_string(project, bids):
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.build_identity_records(project, "sub-901")
    assert excinfo.value.code == "cohort_view_input_invalid"


def test_build_identity_records_of_no_pairs_is_empty(project, bids):
    assert cv.build_identity_records(project, []) == []


def test_approved_records_are_not_downgraded_by_the_inventory(project, config, bids):
    inventory = cv.build_local_inventory(project, config)
    assert inventory.entries
    for entry in inventory.entries:
        assert entry.identity_status == "approved"
        assert entry.identity_flags == ()
        assert entry.included is True


# ---------------------------------------------------------------------------
# Exclusions
# ---------------------------------------------------------------------------


def test_read_local_exclusions_emits_subject_and_session(project, config, bids):
    excluded = Path(project.root) / "bids_excluded"
    (excluded / "sub-903" / "ses-01").mkdir(parents=True)
    (excluded / "sub-904").mkdir(parents=True)
    values = cv.read_local_exclusions(project, config)
    assert "sub-903/ses-01" in values
    assert "sub-904" in values
    assert SUBJECT not in values


def test_read_local_exclusions_ignores_a_directory_present_in_bids(project, config, bids):
    excluded = Path(project.root) / "bids_excluded"
    (excluded / SUBJECT).mkdir(parents=True)
    assert cv.read_local_exclusions(project, config) == ()


def test_read_local_exclusions_falls_back_to_the_sibling_directory(project, config, bids):
    sibling = Path(project.bids_dir).parent / "bids_excluded"
    (sibling / "sub-905").mkdir(parents=True)
    values = cv.read_local_exclusions(project, config)
    assert "sub-905" in values


def test_read_local_exclusions_skips_unsafe_labels(project, config, bids):
    excluded = Path(project.root) / "bids_excluded"
    (excluded / "sub-991.1").mkdir(parents=True)
    (excluded / "sub-906" / "ses-0.1").mkdir(parents=True)
    values = cv.read_local_exclusions(project, config)
    assert values == ("sub-906",)
    assert all("." not in item for item in values)


def test_excluded_session_is_refused_by_the_inventory(project, config):
    make_bids_tree(project.bids_dir, {SUBJECT: ["ses-01"]})
    excluded = Path(project.root) / "bids_excluded"
    (excluded / SUBJECT / "ses-02").mkdir(parents=True)
    (Path(project.bids_dir) / "participants.tsv").write_text(
        f"participant_id\tsession\n{SUBJECT}\tses-01\n{SUBJECT}\tses-02\n",
        encoding="utf-8",
    )
    assert cv.read_local_exclusions(project, config) == (f"{SUBJECT}/ses-02",)
    inventory = cv.build_local_inventory(project, config)
    refused = {entry.session_id for entry in inventory.entries if not entry.included}
    assert f"{SUBJECT}/ses-02" in refused
    codes = {refusal.code for refusal in inventory.refusals}
    assert "cohort_session_absent" in codes


def test_excluded_subject_absent_from_bids_is_not_requested(project, config, bids):
    excluded = Path(project.root) / "bids_excluded"
    (excluded / "sub-907").mkdir(parents=True)
    inventory = cv.build_local_inventory(project, config)
    assert all(entry.subject != "sub-907" for entry in inventory.entries)
    assert all(entry.included for entry in inventory.entries)


# ---------------------------------------------------------------------------
# Participants
# ---------------------------------------------------------------------------


def test_load_participant_rows_reads_a_tsv(project, bids):
    path = Path(project.bids_dir) / "participants.tsv"
    path.write_text(
        "participant_id\tsession\tgroup\tage\n"
        f"{SUBJECT}\tses-01\tactive\t40\n"
        f"{OTHER_SUBJECT}\tses-02\tcontrol\t41\n",
        encoding="utf-8",
    )
    rows = cv.load_participant_rows(project.bids_dir)
    assert rows == [
        {"participant_id": SUBJECT, "session": "ses-01", "group": "active"},
        {"participant_id": OTHER_SUBJECT, "session": "ses-02", "group": "control"},
    ]
    assert all(set(row) == {"participant_id", "session", "group"} for row in rows)


def test_load_participant_rows_reads_a_csv(project, bids):
    path = Path(project.bids_dir) / "participants.csv"
    path.write_text(
        f"participant_id,session,Group\n{SUBJECT},ses-01,active\n", encoding="utf-8"
    )
    rows = cv.load_participant_rows(project.bids_dir)
    assert rows == [
        {"participant_id": SUBJECT, "session": "ses-01", "group": "active"}
    ]


def test_load_participant_rows_defaults_the_group(project, bids):
    path = Path(project.bids_dir) / "participants.tsv"
    path.write_text(f"participant_id\n{SUBJECT}\n", encoding="utf-8")
    rows = cv.load_participant_rows(project.bids_dir)
    assert rows == [
        {"participant_id": SUBJECT, "session": "", "group": "unspecified"}
    ]


def test_load_participant_rows_skips_rows_without_a_subject(project, bids):
    path = Path(project.bids_dir) / "participants.tsv"
    path.write_text(
        f"participant_id\tsession\n{SUBJECT}\tses-01\n\tses-02\n", encoding="utf-8"
    )
    rows = cv.load_participant_rows(project.bids_dir)
    assert len(rows) == 1


def test_load_participant_rows_normalises_the_prefix(project, bids):
    path = Path(project.bids_dir) / "participants.tsv"
    path.write_text("participant_id\tsession\n901\tses-01\n", encoding="utf-8")
    rows = cv.load_participant_rows(project.bids_dir)
    assert rows[0]["participant_id"] == SUBJECT
    assert rows[0]["session"] == "ses-01"


@pytest.mark.parametrize("value", ["../etc", "sub-991/1", "sub-991.1", "sub-991 1"])
def test_load_participant_rows_refuses_unsafe_ids(project, bids, value):
    path = Path(project.bids_dir) / "participants.tsv"
    path.write_text(f"participant_id\n{value}\n", encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.load_participant_rows(project.bids_dir)
    assert excinfo.value.code == "cohort_row_invalid"


def test_load_participant_rows_refuses_an_unsafe_session(project, bids):
    path = Path(project.bids_dir) / "participants.tsv"
    path.write_text(f"participant_id\tsession\n{SUBJECT}\t../x\n", encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.load_participant_rows(project.bids_dir)
    assert excinfo.value.code == "cohort_row_invalid"


def test_load_participant_rows_falls_back_to_the_directory_listing(project, bids):
    rows = cv.load_participant_rows(project.bids_dir)
    assert [row["participant_id"] for row in rows] == sorted([SUBJECT, OTHER_SUBJECT])
    assert all(row["session"] == "" for row in rows)


def test_load_participant_rows_honours_an_explicit_path(project, bids, tmp_path):
    path = tmp_path / "elsewhere.tsv"
    path.write_text(f"participant_id\tsession\n{SUBJECT}\tses-01\n", encoding="utf-8")
    rows = cv.load_participant_rows(project.bids_dir, participants_path=path)
    assert rows[0]["participant_id"] == SUBJECT


def test_load_participant_rows_refuses_a_missing_explicit_path(project, bids, tmp_path):
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.load_participant_rows(
            project.bids_dir, participants_path=tmp_path / "nope.tsv"
        )
    assert excinfo.value.code == "cohort_participants_unreadable"


def test_load_participant_rows_refuses_a_missing_bids_root(project, tmp_path):
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.load_participant_rows(tmp_path / "absent")
    assert excinfo.value.code == "cohort_participants_unreadable"


# ---------------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------------


def test_build_local_inventory_includes_two_session_subjects(project, config, bids):
    inventory = cv.build_local_inventory(project, config)
    assert len(inventory.entries) == 4
    assert all(entry.included for entry in inventory.entries)
    assert len(inventory.inventory_hash) == 64


def test_build_local_inventory_excludes_a_single_session_subject(project, config):
    make_bids_tree(project.bids_dir, {SUBJECT: ["ses-01"], OTHER_SUBJECT: list(SESSIONS)})
    inventory = cv.build_local_inventory(project, config)
    single = [
        entry for entry in inventory.entries if entry.subject == SUBJECT
    ]
    assert single and not single[0].included
    codes = {refusal.code for refusal in inventory.refusals}
    assert "cohort_single_session_unapproved" in codes


def test_build_local_inventory_can_allow_single_sessions(project, config):
    make_bids_tree(project.bids_dir, {SUBJECT: ["ses-01"]})
    inventory = cv.build_local_inventory(project, config, require_two_sessions=False)
    assert all(entry.included for entry in inventory.entries)


def test_build_local_inventory_applies_a_pilot_include(project, config):
    make_bids_tree(project.bids_dir, {SUBJECT: ["ses-01"]})
    inventory = cv.build_local_inventory(
        project,
        config,
        pilot_includes=(
            {
                "subject": SUBJECT,
                "session": "ses-01",
                "approval_id": "pilot-1",
                "reason": "synthetic pilot approval",
            },
        ),
    )
    entry = inventory.entries[0]
    assert entry.included is True
    assert entry.pilot_approval_id == "pilot-1"


def test_build_local_inventory_refuses_a_non_mapping_config(project, bids):
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.build_local_inventory(project, None)
    assert excinfo.value.code == "cohort_view_input_invalid"


def test_build_local_inventory_refuses_a_project_without_bids(project, config):
    class Bare:
        bids_dir = ""
        root = ""

    with pytest.raises(ServiceRefusal) as excinfo:
        cv.build_local_inventory(Bare(), config)
    assert excinfo.value.code == "cohort_view_project_invalid"


# ---------------------------------------------------------------------------
# T1 enumeration
# ---------------------------------------------------------------------------


def test_enumerate_session_t1_hashes_the_runs(project, bids):
    runs = cv.enumerate_session_t1(project, SUBJECT, "ses-01")
    assert len(runs) == 2
    for run in runs:
        assert len(run.sha256) == 64
        assert run.relative_path.startswith(f"{SUBJECT}/ses-01/anat/")
        expected = sha256_path(Path(project.bids_dir) / run.relative_path)
        assert run.sha256 == expected


def test_enumerate_session_t1_refuses_an_absent_session(project, bids):
    from neuconn_app.utils.fastsurfer_refusals import WorkflowRefused

    with pytest.raises(WorkflowRefused):
        cv.enumerate_session_t1(project, SUBJECT, "ses-99")


def test_enumerate_session_t1_refuses_an_unsafe_label(project, bids):
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.enumerate_session_t1(project, "sub-991.1", "ses-01")
    assert excinfo.value.code == "cohort_view_label_invalid"


# ---------------------------------------------------------------------------
# Import isolation
# ---------------------------------------------------------------------------


def test_module_import_loads_no_ui_or_transport():
    script = (
        "import sys; sys.path[:0] = [%r, %r]\n"
        "import neuconn_app.utils.fastsurfer_cohort_view\n"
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


# ---------------------------------------------------------------------------
# bids_excluded manifest T1 rules (stage 2b-i review fix)
# ---------------------------------------------------------------------------


def _write_manifest(project, entries):
    excluded = Path(project.root) / "bids_excluded"
    excluded.mkdir(parents=True, exist_ok=True)
    write_json(excluded / "exclusion_manifest.json", entries)
    return excluded


def test_manifest_t1_exclusion_excludes_a_present_session(project, config):
    make_bids_tree(project.bids_dir, {SUBJECT: ["ses-01"]})
    run = next(
        iter((Path(project.bids_dir) / SUBJECT / "ses-01" / "anat").glob("*_T1w.nii.gz"))
    )
    run.unlink()
    _write_manifest(
        project,
        [
            {
                "file": f"{SUBJECT}/ses-01/anat/{run.name}",
                "subject": SUBJECT,
                "session": "ses-01",
                "reason": "synthetic exclusion",
            }
        ],
    )
    assert cv.read_local_exclusions(project, config) == (f"{SUBJECT}/ses-01",)
    inventory = cv.build_local_inventory(project, config)
    entry = inventory.entries[0]
    assert entry.included is False
    codes = {refusal.code for refusal in inventory.refusals}
    assert "cohort_subject_excluded" in codes


def test_manifest_fieldmap_exclusion_does_not_exclude_a_t1_session(project, config, bids):
    _write_manifest(
        project,
        [
            {
                "file": f"{SUBJECT}/ses-01/fmap/{SUBJECT}_ses-01_dir-AP_epi.nii.gz",
                "subject": SUBJECT,
                "session": "ses-01",
                "reason": "synthetic fieldmap exclusion",
            }
        ],
    )
    assert cv.read_local_exclusions(project, config) == ()
    inventory = cv.build_local_inventory(project, config)
    assert all(entry.included for entry in inventory.entries)


def test_manifest_functional_exclusion_does_not_exclude_a_t1_session(project, config, bids):
    _write_manifest(
        project,
        [
            {
                "file": f"{SUBJECT}/ses-01/func/{SUBJECT}_ses-01_task-rest_bold.nii.gz",
                "subject": SUBJECT,
                "session": "ses-01",
                "reason": "synthetic functional exclusion",
            }
        ],
    )
    assert cv.read_local_exclusions(project, config) == ()


def test_manifest_entry_for_a_file_still_in_bids_is_ignored(project, config, bids):
    name = next(
        iter((Path(project.bids_dir) / SUBJECT / "ses-01" / "anat").glob("*_T1w.nii.gz"))
    ).name
    _write_manifest(
        project,
        [{"file": f"{SUBJECT}/ses-01/anat/{name}", "subject": SUBJECT, "session": "ses-01"}],
    )
    assert cv.read_local_exclusions(project, config) == ()


def test_manifest_entry_never_emits_a_whole_subject_exclusion(project, config, bids):
    name = next(
        iter((Path(project.bids_dir) / SUBJECT / "ses-01" / "anat").glob("*_T1w.nii.gz"))
    ).name
    (Path(project.bids_dir) / SUBJECT / "ses-01" / "anat" / name).unlink()
    _write_manifest(
        project,
        [{"file": f"{SUBJECT}/ses-01/anat/{name}", "subject": SUBJECT, "session": "ses-01"}],
    )
    values = cv.read_local_exclusions(project, config)
    assert SUBJECT not in values
    assert f"{SUBJECT}/ses-01" in values


def test_manifest_entry_for_an_absent_session_is_ignored(project, config, bids):
    _write_manifest(
        project,
        [
            {
                "file": f"{SUBJECT}/ses-99/anat/{SUBJECT}_ses-99_run-01_T1w.nii.gz",
                "subject": SUBJECT,
                "session": "ses-99",
            }
        ],
    )
    assert cv.read_local_exclusions(project, config) == ()


def test_manifest_entry_with_an_unsafe_label_is_ignored(project, config, bids):
    _write_manifest(
        project,
        [
            {
                "file": "sub-991.1/ses-01/anat/sub-991.1_ses-01_run-01_T1w.nii.gz",
                "subject": "sub-991.1",
                "session": "ses-01",
            }
        ],
    )
    assert cv.read_local_exclusions(project, config) == ()


def test_corrupt_manifest_fails_closed(project, config, bids):
    excluded = Path(project.root) / "bids_excluded"
    excluded.mkdir(parents=True, exist_ok=True)
    (excluded / "exclusion_manifest.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.read_local_exclusions(project, config)
    assert excinfo.value.code == "cohort_exclusion_manifest_invalid"


def test_manifest_that_is_not_a_list_fails_closed(project, config, bids):
    excluded = Path(project.root) / "bids_excluded"
    excluded.mkdir(parents=True, exist_ok=True)
    write_json(excluded / "exclusion_manifest.json", {"entries": []})
    with pytest.raises(ServiceRefusal) as excinfo:
        cv.read_local_exclusions(project, config)
    assert excinfo.value.code == "cohort_exclusion_manifest_invalid"


# ---------------------------------------------------------------------------
# bids_excluded_session_labels
# ---------------------------------------------------------------------------


def test_labels_of_a_whole_session_moved_out(project, config):
    make_bids_tree(project.bids_dir, {SUBJECT: ["ses-01"]})
    (Path(project.root) / "bids_excluded" / SUBJECT / "ses-02").mkdir(parents=True)
    (Path(project.bids_dir) / "participants.tsv").write_text(
        f"participant_id\tsession\n{SUBJECT}\tses-01\n{SUBJECT}\tses-02\n",
        encoding="utf-8",
    )
    labels = cv.bids_excluded_session_labels(project, config)
    assert labels == {f"{SUBJECT}/ses-02": "bids_excluded_session_dir"}
    inventory = cv.build_local_inventory(project, config)
    entry = next(item for item in inventory.entries if item.session == "ses-02")
    assert entry.included is False


def test_labels_of_a_whole_subject_moved_out(project, config):
    make_bids_tree(project.bids_dir, {OTHER_SUBJECT: ["ses-01"]})
    (Path(project.root) / "bids_excluded" / SUBJECT / "ses-01").mkdir(parents=True)
    labels = cv.bids_excluded_session_labels(project, config)
    assert labels == {f"{SUBJECT}/ses-01": "bids_excluded_subject_dir"}


def test_labels_of_a_subject_without_session_dirs(project, config, bids):
    (Path(project.root) / "bids_excluded" / "sub-907").mkdir(parents=True)
    labels = cv.bids_excluded_session_labels(project, config)
    assert labels == {"sub-907": "bids_excluded_subject_dir"}


def test_labels_of_a_manifest_t1_exclusion(project, config):
    make_bids_tree(project.bids_dir, {SUBJECT: ["ses-01"]})
    name = next(
        iter((Path(project.bids_dir) / SUBJECT / "ses-01" / "anat").glob("*_T1w.nii.gz"))
    ).name
    (Path(project.bids_dir) / SUBJECT / "ses-01" / "anat" / name).unlink()
    _write_manifest(
        project,
        [{"file": f"{SUBJECT}/ses-01/anat/{name}", "subject": SUBJECT, "session": "ses-01"}],
    )
    labels = cv.bids_excluded_session_labels(project, config)
    assert labels == {f"{SUBJECT}/ses-01": "bids_excluded_t1_manifest"}


def test_labels_are_empty_without_an_excluded_directory(project, config, bids):
    assert cv.bids_excluded_session_labels(project, config) == {}


def test_labels_helper_writes_nothing(project, config, bids):
    _write_manifest(project, [{"file": f"{SUBJECT}/ses-01/anat/x_T1w.nii.gz"}])
    before = snapshot_tree(project.root)
    cv.bids_excluded_session_labels(project, config)
    cv.read_local_exclusions(project, config)
    assert snapshot_tree(project.root) == before
