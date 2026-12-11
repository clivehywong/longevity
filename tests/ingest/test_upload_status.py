"""Stage indicators used by the subject/session upload panels."""

from __future__ import annotations

from utils.ingest_jobs import create_job, update_job
from utils.upload_status import session_stage_icons, stage_icon


def test_stage_icon_distinguishes_upload_from_commit():
    assert stage_icon(False, []) == "🔳"
    assert stage_icon(False, ["queued"]) == "🔄"
    assert stage_icon(False, ["review_ready"]) == "🟡"
    assert stage_icon(False, ["failed"]) == "❌"
    assert stage_icon(True, []) == "✅"
    assert stage_icon(True, ["review_ready"]) == "✅🟡"
    assert stage_icon(True, ["mapping"]) == "✅🔄"
    assert stage_icon(True, ["failed"]) == "✅❌"
    assert stage_icon(False, ["committed"]) == "⚠️"


def test_session_stage_icons_use_bids_and_latest_live_job(temp_project):
    job = create_job(temp_project, "sub-902", "ses-01", "tester", "inbox")
    update_job(job, status="review_ready")
    icons = session_stage_icons(temp_project)
    assert icons[("sub-902", "ses-01")] == "🟡"
    assert ("sub-903", "ses-01") not in icons

    update_job(job, status="committed")
    assert session_stage_icons(temp_project)[("sub-902", "ses-01")] == "⚠️"

    (temp_project.bids_dir / "sub-902" / "ses-01").mkdir(parents=True)
    assert session_stage_icons(temp_project)[("sub-902", "ses-01")] == "✅"

    replacement = create_job(temp_project, "sub-902", "ses-01", "tester", "inbox")
    update_job(replacement, status="review_ready")
    assert session_stage_icons(temp_project)[("sub-902", "ses-01")] == "✅🟡"


def test_session_stage_icons_mark_not_expected_and_keep_bids_truth(temp_project):
    from utils.session_status import set_session_override

    set_session_override(
        temp_project,
        "sub-902",
        "ses-02",
        "withdrawn",
        "Dropped out",
        "admin",
        is_admin=True,
    )
    icons = session_stage_icons(temp_project)
    assert icons[("sub-902", "ses-02")] == "➖"
    assert ("sub-902", "ses-01") not in icons
