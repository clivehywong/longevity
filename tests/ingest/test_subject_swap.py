"""Transactional pending-job subject swap tests."""

from __future__ import annotations

import json

import pytest

from utils.ingest_jobs import create_job, load_job, update_job
from utils.subject_swap import SwapError, apply_subject_swap, plan_subject_swap


def _make_job(project, subject, session, patient_name):
    job = create_job(project, subject, session, "tester", "inbox")
    update_job(job, status="review_ready")
    dicom = job / "dicoms" / "series-001" / "raw.dcm"
    dicom.parent.mkdir(parents=True, exist_ok=True)
    dicom.write_bytes(b"source-preserved")
    target = f"{subject}/{session}/anat/{subject}_{session}_run-01_T1w"
    payload = {
        "series": [
            {
                "series_uid": "series-1",
                "series_number": 6,
                "description": "t1_mprage",
                "identity_hash": f"identity-{subject}",
                "patient_name": patient_name,
                "mapping": {
                    "action": "include",
                    "target_path": target,
                    "target": f"{subject}_{session}_run-01_T1w",
                    "suffix": "T1w",
                    "entities": {"sub": subject[4:], "ses": session[4:], "run": "01"},
                },
            }
        ]
    }
    (job / "series.json").write_text(json.dumps(payload), encoding="utf-8")
    (job / "t1_identity.json").write_text(
        json.dumps({"status": "pass", "best_score": 1.2, "pairs": []}),
        encoding="utf-8",
    )
    return job, dicom


def test_preview_and_apply_swap_preserves_sessions_and_sources(temp_project):
    first, first_dicom = _make_job(temp_project, "sub-902", "ses-01", "SYNTHPATIENT DELTA")
    second, second_dicom = _make_job(temp_project, "sub-903", "ses-02", "SYNTHPATIENT EPSILON")

    plan = plan_subject_swap(temp_project, first.name, second.name)
    assert plan["jobs"][0]["new_subject"] == "sub-903"
    assert plan["jobs"][0]["new_session"] == "ses-01"
    assert plan["jobs"][1]["new_subject"] == "sub-902"
    assert plan["jobs"][1]["new_session"] == "ses-02"
    assert plan["jobs"][0]["patient_names"] == ["SYNTHPATIENT DELTA"]

    record = apply_subject_swap(temp_project, plan, "ra1")
    assert load_job(first)["subject"] == "sub-903"
    assert load_job(first)["session"] == "ses-01"
    assert load_job(second)["subject"] == "sub-902"
    assert load_job(second)["session"] == "ses-02"
    assert load_job(first)["t1_status"] == "unavailable"
    assert load_job(second)["t1_status"] == "unavailable"
    first_mapping = json.loads((first / "series.json").read_text())["series"][0]["mapping"]
    second_mapping = json.loads((second / "series.json").read_text())["series"][0]["mapping"]
    assert first_mapping["target_path"].startswith("sub-903/ses-01/")
    assert second_mapping["target_path"].startswith("sub-902/ses-02/")
    assert first_dicom.read_bytes() == b"source-preserved"
    assert second_dicom.read_bytes() == b"source-preserved"
    assert not (temp_project.bids_dir / "sub-902").exists()
    assert not (temp_project.bids_dir / "sub-903").exists()
    assert record["bids_modified"] is False
    assert record["dicom_sources_modified"] is False
    assert (temp_project.audit_dir / "subject_swap.jsonl").exists()


def test_swap_rejects_unregistered_destination(temp_project):
    first, _ = _make_job(temp_project, "sub-902", "ses-01", "A")
    second, _ = _make_job(temp_project, "sub-903", "ses-02", "B")
    (temp_project.bids_dir / "participants.tsv").write_text(
        "participant_id\nsub-902\n", encoding="utf-8"
    )
    with pytest.raises(SwapError, match="not registered"):
        plan_subject_swap(temp_project, first.name, second.name)


def test_swap_rejects_non_pending_job(temp_project):
    first, _ = _make_job(temp_project, "sub-902", "ses-01", "A")
    second, _ = _make_job(temp_project, "sub-903", "ses-02", "B")
    update_job(second, status="committed")
    with pytest.raises(SwapError, match="only review_ready"):
        plan_subject_swap(temp_project, first.name, second.name)


def test_swap_rejects_changed_series_after_preview(temp_project):
    first, _ = _make_job(temp_project, "sub-902", "ses-01", "A")
    second, _ = _make_job(temp_project, "sub-903", "ses-02", "B")
    plan = plan_subject_swap(temp_project, first.name, second.name)
    payload = json.loads((first / "series.json").read_text())
    payload["series"][0]["description"] = "changed"
    (first / "series.json").write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(SwapError, match="mappings changed"):
        apply_subject_swap(temp_project, plan, "ra1")
    assert load_job(first)["subject"] == "sub-902"
    assert load_job(second)["subject"] == "sub-903"


def test_second_job_failure_rolls_back_both_jobs(temp_project, monkeypatch):
    first, _ = _make_job(temp_project, "sub-902", "ses-01", "A")
    second, _ = _make_job(temp_project, "sub-903", "ses-02", "B")
    plan = plan_subject_swap(temp_project, first.name, second.name)
    before = {
        job: {
            name: (job / name).read_bytes() if (job / name).exists() else None
            for name in ("job.json", "series.json", "data_checks.json", "t1_identity.json")
        }
        for job in (first, second)
    }
    calls = []

    def flaky_refresh(project, job_dir, subject):
        calls.append(str(job_dir))
        if len(calls) == 2:
            raise RuntimeError("simulated second-job failure")
        return {"status": "pass"}

    monkeypatch.setattr("utils.subject_swap._refresh_data_checks", flaky_refresh)
    with pytest.raises(RuntimeError, match="simulated"):
        apply_subject_swap(temp_project, plan, "ra1")
    for job, files in before.items():
        for name, content in files.items():
            target = job / name
            if content is None:
                assert not target.exists()
            else:
                assert target.read_bytes() == content
