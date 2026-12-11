"""Dashboard failed-job re-ingest controls."""

from __future__ import annotations

import importlib.util
from contextlib import contextmanager
from pathlib import Path

from utils.ingest_jobs import job_paths


def _dashboard():
    path = Path(__file__).resolve().parents[2] / "neuconn_app/pages_ingest/00_ingest_dashboard.py"
    spec = importlib.util.spec_from_file_location("ingest_dashboard_retry_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_csv_export_includes_project_id():
    dashboard = _dashboard()
    data = dashboard._csv_export(
        [{"project_id": "longevity", "subject": "sub-902", "session": "ses-01"}]
    ).decode("utf-8")
    assert data.splitlines()[0].startswith("project_id,")
    assert "longevity" in data


def test_open_identity_issue_replaces_stale_case_link():
    dashboard = _dashboard()
    dashboard.st.session_state.clear()
    for key in list(dashboard.st.query_params):
        dashboard.st.query_params.pop(key, None)
    dashboard.st.session_state["identity_selected_case"] = "old-case"
    dashboard.st.query_params["identity_case"] = "old-case"
    dashboard.st.query_params["identity_project"] = "longevity"
    dashboard._open_identity_case_from_issue(
        {
            "job_id": "new-job",
            "subject": "sub-961",
            "session": "ses-02",
            "code": "identity_t1_warn",
        }
    )
    assert dashboard.st.session_state["identity_requested_job"] == "new-job"
    assert dashboard.st.session_state["identity_requested_subject"] == "sub-961"
    assert "identity_selected_case" not in dashboard.st.session_state
    assert "identity_case" not in dashboard.st.query_params
    assert "identity_project" not in dashboard.st.query_params


def test_resolved_history_shortcut_sets_session_filter():
    dashboard = _dashboard()
    dashboard.st.session_state.clear()
    dashboard._open_resolved_identity_history()
    assert dashboard.st.session_state["verify_identity_view_mode"] == "Identity cases"
    assert dashboard.st.session_state["identity_case_status_filter"] == "Resolved"
    assert dashboard.st.session_state["ingest_page"] == "Verify Identity"


def test_copy_session_link_uses_project_session_and_attempt(monkeypatch):
    dashboard = _dashboard()
    captured = {}

    class Popover:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        dashboard.st, "popover", lambda *args, **kwargs: Popover()
    )
    monkeypatch.setattr(
        dashboard.st,
        "text_input",
        lambda label, value, key, **kwargs: captured.update(
            value=value, key=key, help=kwargs.get("help")
        ),
    )
    dashboard._copy_session_link(
        {
            "category": "protocol",
            "project_id": "longevity",
            "subject": "sub-902",
            "session": "ses-02",
            "job_id": "job-123",
            "code": "protocol_series_missing",
            "sequence": "T1w",
        },
        "test",
    )
    assert captured["help"] == dashboard.ui_help.resolve_tooltip("control.copy_link")
    content = captured["value"]
    assert "review_project=longevity" in content
    assert "review_subject=sub-902" in content
    assert "review_session=ses-02" in content
    assert "review_job=job-123" in content
    assert "review_code=protocol_series_missing" in content
    assert "review_sequence=T1w" in content


def test_source_available(tmp_path):
    dashboard = _dashboard()
    paths = job_paths(tmp_path)
    paths["source"].mkdir(parents=True)
    assert not dashboard._source_available(tmp_path)
    (paths["source"] / "inbox").mkdir()
    assert dashboard._source_available(tmp_path)


def test_retry_starts_worker_and_opens_history(tmp_path, monkeypatch):
    dashboard = _dashboard()
    (tmp_path / "source" / "inbox").mkdir(parents=True)
    calls = []
    monkeypatch.setattr(dashboard, "start_worker", lambda job_dir: calls.append(job_dir))
    project = type("Project", (), {"id": "test"})()
    dashboard._retry_ingest_job(project, tmp_path)
    assert calls == [tmp_path]
    assert dashboard.st.session_state["ingest_page"] == "Jobs & History"
    assert dashboard.st.session_state["ingest_history_job"] == tmp_path.name


def test_restore_panel_handles_corrupt_status_without_traceback(monkeypatch):
    dashboard = _dashboard()
    errors = []

    def corrupt(project):
        raise dashboard.SessionStatusError("corrupt session table")

    monkeypatch.setattr(dashboard, "session_overrides", corrupt)
    monkeypatch.setattr(dashboard.st, "error", errors.append)
    dashboard._render_not_expected_restore(object(), {})
    assert errors == ["corrupt session table"]


def test_refresh_orphan_uses_job_lock(temp_project, monkeypatch):
    import utils.ingest_jobs as jobs

    job_dir = jobs.create_job(temp_project, "sub-902", "ses-01", "tester", "inbox")
    jobs.update_job(job_dir, status="queued", heartbeat=0, worker_pid=None)
    original_lock = jobs.file_lock
    locked = []

    @contextmanager
    def tracked_lock(path):
        locked.append(Path(path))
        with original_lock(path):
            yield

    monkeypatch.setattr(jobs, "file_lock", tracked_lock)
    refreshed = jobs.refresh_orphan(job_dir)
    assert refreshed["status"] == "failed"
    assert job_dir / "job.lock" in locked
