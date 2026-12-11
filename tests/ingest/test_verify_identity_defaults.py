"""Default selections for interactive identity comparison."""

from __future__ import annotations

import importlib.util
import json
from dataclasses import replace
from pathlib import Path


def _module():
    path = (
        Path(__file__).resolve().parents[2]
        / "neuconn_app/pages_ingest/06_verify_identity.py"
    )
    spec = importlib.util.spec_from_file_location("verify_identity_defaults_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_default_sessions_follow_project_configuration(temp_project):
    module = _module()
    assert module._preferred_session(temp_project, "A") == "ses-01"
    assert module._preferred_session(temp_project, "B") == "ses-02"
    custom = replace(temp_project, expected_sessions=("ses-baseline", "ses-year1"))
    assert module._preferred_session(custom, "A") == "ses-baseline"
    assert module._preferred_session(custom, "B") == "ses-year1"


def test_default_file_prefers_t1_run01_then_other_t1(temp_project):
    module = _module()
    paths = [
        Path("sub-902_ses-01_task-rest_bold.nii.gz"),
        Path("sub-902_ses-01_run-02_T1w.nii.gz"),
        Path("sub-902_ses-01_run-01_T1w.nii.gz"),
    ]
    assert module._preferred_file_index(paths) == 2
    assert module._preferred_file_index(paths[:2]) == 1


def test_default_subject_has_t1_in_both_default_sessions(temp_project):
    module = _module()
    # sub-902 lacks ses-02 T1w; sub-903 is complete and must be preferred.
    for session in ("ses-01", "ses-02"):
        suffixes = (
            ("task-rest_bold", "run-02_T1w")
            if session == "ses-01"
            else ("task-rest_bold",)
        )
        for suffix in suffixes:
            path = temp_project.bids_dir / "sub-902" / session / "anat"
            path.mkdir(parents=True, exist_ok=True)
            (path / f"sub-902_{session}_{suffix}.nii.gz").write_bytes(b"x")
        path = temp_project.bids_dir / "sub-903" / session / "anat"
        path.mkdir(parents=True, exist_ok=True)
        (path / f"sub-903_{session}_run-01_T1w.nii.gz").write_bytes(b"x")
    assert module._default_compare_subject(temp_project) == "sub-903"


def test_requested_context_overrides_stale_widgets_and_preserves_manual_changes(
    temp_project,
):
    module = _module()
    state = module.st.session_state
    state.clear()
    try:
        (temp_project.bids_dir / "sub-903").mkdir(parents=True)
        state["identity_compare_subject"] = "sub-903"
        state["identity_compare_session"] = "ses-02"
        state["identity_compare_job_id"] = "job-new"
        for label in ("A", "B"):
            state[f"verify_{label}_subject"] = "sub-902"
            state[f"verify_{label}_session"] = "ses-01"
            state[f"verify_{label}_file"] = "old-file"

        preferred = module._default_compare_subject(temp_project)
        assert preferred == "sub-903"
        assert module._comparison_sessions(temp_project) == ("ses-02", "ses-01")
        module._apply_compare_context(temp_project, preferred)
        for label in ("A", "B"):
            assert f"verify_{label}_subject" not in state
            assert f"verify_{label}_session" not in state
            assert f"verify_{label}_file" not in state

        # A normal rerun must not undo the reviewer's manual choices.
        state["verify_A_subject"] = "sub-902"
        module._apply_compare_context(temp_project, preferred)
        assert state["verify_A_subject"] == "sub-902"

        # Explicitly opening another issue forces a fresh set of defaults.
        state["identity_compare_reset_pending"] = True
        module._apply_compare_context(temp_project, preferred)
        assert "verify_A_subject" not in state
    finally:
        state.clear()


def test_bids_defaults_use_requested_subject_and_different_sessions(
    temp_project, monkeypatch
):
    module = _module()
    state = module.st.session_state
    state.clear()
    try:
        for subject in ("sub-902", "sub-903"):
            for session in ("ses-01", "ses-02"):
                path = temp_project.bids_dir / subject / session / "anat"
                path.mkdir(parents=True, exist_ok=True)
                (path / f"{subject}_{session}_run-01_T1w.nii.gz").write_bytes(b"x")
        state["identity_compare_subject"] = "sub-903"
        state["identity_compare_session"] = "ses-02"
        state["verify_A_subject"] = "sub-902"
        state["verify_A_session"] = "ses-01"
        state["verify_B_subject"] = "sub-902"
        state["verify_B_session"] = "ses-01"
        preferred = module._default_compare_subject(temp_project)
        module._apply_compare_context(temp_project, preferred)

        def selectbox(label, options, index=0, key=None, **kwargs):
            value = state.get(key)
            if value not in options:
                value = options[index]
            state[key] = value
            return value

        monkeypatch.setattr(module.st, "selectbox", selectbox)
        first = module._bids_source(
            temp_project, "A", preferred, preferred_session="ses-02"
        )
        second = module._bids_source(
            temp_project,
            "B",
            preferred,
            preferred_session="ses-01",
            other_source=first,
        )
        assert (first["subject"], first["session"]) == ("sub-903", "ses-02")
        assert (second["subject"], second["session"]) == ("sub-903", "ses-01")
        assert first["path"].name.endswith("run-01_T1w.nii.gz")
        assert second["path"].name.endswith("run-01_T1w.nii.gz")
    finally:
        state.clear()


def test_job_defaults_use_requested_attempt_and_other_session(
    temp_project, monkeypatch
):
    module = _module()
    state = module.st.session_state
    state.clear()
    try:
        (temp_project.bids_dir / "sub-903").mkdir(parents=True)
        jobs = []
        for job_id, session in (
            ("job-old", "ses-01"),
            ("job-other", "ses-02"),
            ("job-new", "ses-02"),
        ):
            job_dir = temp_project.root / "jobs" / job_id
            job_dir.mkdir(parents=True)
            nifti = job_dir / "series-6.nii.gz"
            nifti.write_bytes(b"x")
            (job_dir / "series.json").write_text(
                json.dumps(
                    {
                        "series": [
                            {
                                "series_number": 6,
                                "description": "t1_mprage",
                                "primary_output": {"nifti": str(nifti)},
                                "mapping": {
                                    "suffix": "T1w",
                                    "entities": {"run": "01"},
                                    "action": "include",
                                },
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            jobs.append(
                {
                    "subject": "sub-903",
                    "session": session,
                    "job_id": job_id,
                    "status": "review_ready",
                    "_job_dir": str(job_dir),
                }
            )
        monkeypatch.setattr(module, "list_jobs", lambda *args, **kwargs: jobs)
        state["identity_compare_subject"] = "sub-903"
        state["identity_compare_session"] = "ses-02"
        state["identity_compare_job_id"] = "job-new"
        preferred = module._default_compare_subject(temp_project)
        module._apply_compare_context(temp_project, preferred)

        def selectbox(label, options, index=0, key=None, **kwargs):
            value = state.get(key)
            if value not in options:
                value = options[index]
            state[key] = value
            return value

        monkeypatch.setattr(module.st, "selectbox", selectbox)
        first = module._job_source(
            temp_project,
            "A",
            preferred,
            preferred_session="ses-02",
            preferred_job_id="job-new",
        )
        second = module._job_source(
            temp_project,
            "B",
            preferred,
            preferred_session="ses-01",
            other_source=first,
        )
        assert Path(first["job_dir"]).name == "job-new"
        assert (first["subject"], first["session"]) == ("sub-903", "ses-02")
        assert Path(second["job_dir"]).name == "job-old"
        assert (second["subject"], second["session"]) == ("sub-903", "ses-01")

        # If a requested session is absent, stay on the requested subject rather
        # than falling through to the alphabetically first other subject.
        foreign = dict(jobs[0], subject="sub-902", job_id="job-foreign")
        monkeypatch.setattr(module, "list_jobs", lambda *args, **kwargs: [foreign] + jobs)
        state["identity_compare_session"] = "ses-03"
        state["identity_compare_reset_pending"] = True
        module._apply_compare_context(temp_project, preferred)
        fallback = module._job_source(
            temp_project,
            "A",
            preferred,
            preferred_session="ses-03",
        )
        assert fallback["subject"] == "sub-903"
        assert fallback["session"] == "ses-01"
    finally:
        state.clear()


def test_switching_from_guided_case_carries_subject_session_and_attempt(temp_project):
    module = _module()
    state = module.st.session_state
    state.clear()
    try:
        state["active_project_obj"] = temp_project
        state["identity_selected_case"] = "case-1"
        state[f"identity_cases_{temp_project.id}"] = [
            {
                "case_id": "case-1",
                "subject": "sub-903",
                "session": "ses-02",
                "job_id": "job-new",
            }
        ]
        state["verify_identity_view_mode"] = "Interactive series comparison"
        module._verify_identity_mode_changed()
        assert state["identity_compare_subject"] == "sub-903"
        assert state["identity_compare_session"] == "ses-02"
        assert state["identity_compare_job_id"] == "job-new"
        assert state["verify_A_kind"] == "Ingest job"
        assert state["identity_compare_reset_pending"] is True
    finally:
        state.clear()
