"""Focused tests for the locked, reload-latest pipeline-state writers.

Every path lives in ``tmp_path``. No real project state file is read or written.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import pipeline_state as state_module  # noqa: E402
from utils.pipeline_state import (  # noqa: E402
    append_pipeline_log,
    commit_gate_approval,
    load_pipeline_state,
    pipeline_state_lock_path,
    save_pipeline_state,
    set_approval,
    set_run_info,
    set_step_status,
    update_pipeline_state,
)


def _config(tmp_path: Path) -> dict:
    bids = tmp_path / "project" / "bids"
    bids.mkdir(parents=True, exist_ok=True)
    return {"paths": {"bids_dir": str(bids)}}


def _state_path(config: dict) -> Path:
    return state_module.get_pipeline_state_path(config)


def test_state_path_and_lock_path_are_unchanged(tmp_path):
    config = _config(tmp_path)
    path = _state_path(config)
    assert path.name == "xcpd_pipeline_state.json"
    assert path.parent.name == ".neuconn"
    assert pipeline_state_lock_path(path).name == "xcpd_pipeline_state.json.lock"


def test_update_reloads_the_latest_document_and_writes_once(tmp_path, monkeypatch):
    config = _config(tmp_path)
    writes = []
    real_write = state_module.atomic_write_json

    def _spy(path, payload, mode=0o664):
        writes.append(Path(path))
        return real_write(path, payload, mode=mode)

    monkeypatch.setattr(state_module, "atomic_write_json", _spy)

    update_pipeline_state(config, lambda s: s["steps"]["fmriprep"].update(status="running"))
    update_pipeline_state(config, lambda s: s["steps"]["fmriprep"].update(summary="later"))

    assert len(writes) == 2
    state = load_pipeline_state(config)
    assert state["steps"]["fmriprep"]["status"] == "running"
    assert state["steps"]["fmriprep"]["summary"] == "later"


def test_a_stale_caller_state_does_not_clobber_a_concurrent_change(tmp_path):
    config = _config(tmp_path)
    stale = load_pipeline_state(config)
    append_pipeline_log(config, "first writer")

    # The caller still holds the copy it loaded before the other writer ran.
    set_step_status(config, "fmriprep", "completed", "done", state=stale)

    state = load_pipeline_state(config)
    assert state["steps"]["fmriprep"]["status"] == "completed"
    assert [entry["message"] for entry in state["log"]] == ["first writer"]


def test_a_failed_mutation_writes_nothing(tmp_path):
    config = _config(tmp_path)
    save_pipeline_state(config, load_pipeline_state(config))
    before = _state_path(config).read_bytes()

    def _boom(_candidate):
        raise RuntimeError("mutation failed")

    with pytest.raises(RuntimeError):
        update_pipeline_state(config, _boom)

    assert _state_path(config).read_bytes() == before


def test_the_passed_state_is_only_a_fallback_when_no_file_exists(tmp_path):
    config = _config(tmp_path)
    in_memory = load_pipeline_state(config)
    in_memory["runs"]["xcpd_fc"] = {"status": "queued"}

    state = update_pipeline_state(config, lambda s: None, state=in_memory)
    assert state["runs"]["xcpd_fc"] == {"status": "queued"}

    # Once a file exists the on-disk document wins over a stale session copy.
    on_disk = load_pipeline_state(config)
    on_disk["runs"].pop("xcpd_fc")
    save_pipeline_state(config, on_disk)
    state = update_pipeline_state(config, lambda s: None, state=in_memory)
    assert "xcpd_fc" not in state["runs"]


def test_set_helpers_keep_their_shape_and_add_no_schema_changes(tmp_path):
    config = _config(tmp_path)
    set_step_status(config, "xcpd_fc", "running", "pid 1")
    set_approval(config, "qc_gate", True, payload={"a": 1})
    set_run_info(config, "xcpd_fc", {"job_id": "7"})
    append_pipeline_log(config, "hello", level="warning")

    state = load_pipeline_state(config)
    assert set(state) == {"steps", "approvals", "thresholds", "runs", "log"}
    assert state["steps"]["xcpd_fc"]["status"] == "running"
    assert state["approvals"]["qc_gate"]["approved"] is True
    assert state["approvals"]["qc_gate"]["payload"] == {"a": 1}
    assert state["runs"]["xcpd_fc"] == {"job_id": "7"}
    assert state["log"][-1]["level"] == "warning"
    assert set(state["log"][-1]) == {"timestamp", "level", "message"}


def test_gate_approval_is_one_commit(tmp_path, monkeypatch):
    config = _config(tmp_path)
    writes = []
    real_write = state_module.atomic_write_json

    def _spy(path, payload, mode=0o664):
        writes.append(json.loads(json.dumps(payload)))
        return real_write(path, payload, mode=mode)

    monkeypatch.setattr(state_module, "atomic_write_json", _spy)

    state = commit_gate_approval(
        config,
        approval_key="fd_gate",
        record={
            "schema_version": 1,
            "approval_id": "abc",
            "approved": True,
            "approved_at": "2026-12-18T00:00:00+00:00",
            "approved_by": "ann",
            "approved_role": "analyst",
            "payload": {"xcpd.fc.fd_thresh": 0.3},
        },
        step="fd_gate",
        step_status="completed",
        step_summary="summary",
        log_entry={"timestamp": "t", "level": "info", "message": "Approved FD thresholds"},
    )

    assert len(writes) == 1
    assert state["approvals"]["fd_gate"]["approval_id"] == "abc"
    assert state["approvals"]["fd_gate"]["approved_at"] == "2026-12-18T00:00:00+00:00"
    assert state["steps"]["fd_gate"]["status"] == "completed"
    assert state["log"][-1]["message"] == "Approved FD thresholds"


def test_the_writer_is_atomic_and_leaves_no_temporary_file(tmp_path):
    config = _config(tmp_path)
    update_pipeline_state(config, lambda s: s["thresholds"].update({"fd": 0.3}))
    state_dir = _state_path(config).parent
    leftovers = [p.name for p in state_dir.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []
    assert json.loads(_state_path(config).read_text(encoding="utf-8"))["thresholds"] == {
        "fd": 0.3
    }


def test_two_real_concurrent_writers_both_survive(tmp_path):
    """Two threads contend for the same state lock; neither change is lost."""
    import threading

    config = _config(tmp_path)
    barrier = threading.Barrier(2)
    errors = []

    def _writer(message: str) -> None:
        try:
            barrier.wait(timeout=5)
            for _ in range(5):
                append_pipeline_log(config, message)
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(exc)

    threads = [
        threading.Thread(target=_writer, args=("first",)),
        threading.Thread(target=_writer, args=("second",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    messages = [entry["message"] for entry in load_pipeline_state(config)["log"]]
    assert messages.count("first") == 5
    assert messages.count("second") == 5


def test_a_held_state_lock_makes_the_writer_time_out(tmp_path):
    """The lock is bounded: a stuck writer cannot block a caller forever."""
    import threading

    config = _config(tmp_path)
    state_path = _state_path(config)
    started = threading.Event()
    release = threading.Event()

    def _holder() -> None:
        with state_module.file_lock(pipeline_state_lock_path(state_path)):
            started.set()
            release.wait(timeout=10)

    thread = threading.Thread(target=_holder)
    thread.start()
    try:
        assert started.wait(timeout=5)
        with pytest.raises(TimeoutError):
            update_pipeline_state(
                config,
                lambda s: s["thresholds"].update({"fd": 0.3}),
                timeout=0.3,
            )
    finally:
        release.set()
        thread.join(timeout=10)

    # Once the lock is free the same write succeeds.
    update_pipeline_state(config, lambda s: s["thresholds"].update({"fd": 0.3}))
    assert load_pipeline_state(config)["thresholds"] == {"fd": 0.3}


def test_skip_if_unchanged_leaves_the_file_alone(tmp_path, monkeypatch):
    config = _config(tmp_path)
    update_pipeline_state(config, lambda s: s["thresholds"].update({"fd": 0.3}))
    before = _state_path(config).read_bytes()
    writes = []
    real_write = state_module.atomic_write_json
    monkeypatch.setattr(
        state_module,
        "atomic_write_json",
        lambda path, payload, mode=0o664: writes.append(path) or real_write(path, payload, mode=mode),
    )

    state = update_pipeline_state(
        config,
        lambda s: s["thresholds"].update({"fd": 0.3}),
        skip_if_unchanged=True,
    )

    assert writes == []
    assert _state_path(config).read_bytes() == before
    assert state["thresholds"] == {"fd": 0.3}


def test_capture_is_filled_while_the_lock_is_held(tmp_path):
    config = _config(tmp_path)
    update_pipeline_state(config, lambda s: s["thresholds"].update({"fd": 0.3}))
    previous = _state_path(config).read_bytes()

    capture: dict = {}
    update_pipeline_state(
        config, lambda s: s["thresholds"].update({"fd": 0.4}), capture=capture
    )

    assert capture["previous_bytes"] == previous
    assert capture["written_sha256"] == state_module.sha256_bytes(
        _state_path(config).read_bytes()
    )


def test_restore_puts_the_previous_bytes_back_under_the_lock(tmp_path):
    config = _config(tmp_path)
    update_pipeline_state(config, lambda s: s["thresholds"].update({"fd": 0.3}))
    previous = _state_path(config).read_bytes()
    capture: dict = {}
    update_pipeline_state(
        config, lambda s: s["thresholds"].update({"fd": 0.4}), capture=capture
    )

    state_module.restore_pipeline_state_bytes(
        config, capture["previous_bytes"], capture["written_sha256"]
    )

    assert _state_path(config).read_bytes() == previous
    assert load_pipeline_state(config)["thresholds"] == {"fd": 0.3}


def test_restore_refuses_to_overwrite_a_third_party_writer(tmp_path):
    config = _config(tmp_path)
    update_pipeline_state(config, lambda s: s["thresholds"].update({"fd": 0.3}))
    capture: dict = {}
    update_pipeline_state(
        config, lambda s: s["thresholds"].update({"fd": 0.4}), capture=capture
    )

    # A third-party writer replaces the document after our write.
    _state_path(config).write_text('{"third": "party"}', encoding="utf-8")

    with pytest.raises(state_module.PipelineStateConflictError):
        state_module.restore_pipeline_state_bytes(
            config, capture["previous_bytes"], capture["written_sha256"]
        )
    assert json.loads(_state_path(config).read_text(encoding="utf-8")) == {
        "third": "party"
    }
