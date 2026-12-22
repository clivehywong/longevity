"""Focused tests for the conflict-safe configuration writers.

Covers ``utils.config.load_config_document`` / ``patch_config`` /
``replace_config`` and the Settings allowlist in ``utils.settings_config``.

Every path lives in ``tmp_path``. No real project configuration is written and
no real project data is read.
"""

from __future__ import annotations

import multiprocessing
import os
import stat
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import config as config_module  # noqa: E402
from utils import paths as paths_module  # noqa: E402
from utils.config import (  # noqa: E402
    ConfigConflictError,
    ConfigFormatError,
    ConfigValidationError,
    DELETE,
    hydrate_config,
    load_config_document,
    patch_config,
    read_raw_config,
    replace_config,
)
from utils.settings_config import (  # noqa: E402
    SETTINGS_EDITABLE_PATHS,
    SETTINGS_EXPLICIT_ONLY_PATHS,
    compute_settings_updates,
    is_editable_path,
    strip_generated_bind_mounts,
)

SPARSE_RAW = """\
project_root: "~/proj"
project:
  name: "Original"
paths:
  bids_dir: "${project_root}/bids"
  cache_dir: "~/.cache/neuconn"
unrelated:
  keep: true
  nested:
    value: 1
"""


def _write(path: Path, text: str = SPARSE_RAW) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _backups(directory: Path) -> list[Path]:
    return sorted(p for p in directory.iterdir() if p.name.endswith(".bak"))


def _temp_leftovers(directory: Path) -> list[Path]:
    return sorted(p for p in directory.iterdir() if p.name.endswith(".tmp"))


# ---------------------------------------------------------------------------
# Document loading
# ---------------------------------------------------------------------------


def test_document_exposes_raw_mapping_hash_and_hydrated_baseline(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")

    document = load_config_document(target)

    assert document.path == target
    assert document.exists is True
    assert document.sha256 and len(document.sha256) == 64
    # Raw stays sparse and keeps templates and ~.
    assert document.raw["project_root"] == "~/proj"
    assert document.raw["paths"]["bids_dir"] == "${project_root}/bids"
    # Hydrated is the full runtime view.
    assert document.hydrated["paths"]["bids_dir"].endswith("/proj/bids")
    assert document.hydrated["project"]["name"] == "Original"
    assert "derivatives_dir" in document.hydrated["paths"]


def test_loading_never_writes_to_the_target(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    before = target.read_bytes()
    entries_before = sorted(p.name for p in tmp_path.iterdir())

    load_config_document(target)

    assert target.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == entries_before


def test_missing_file_is_an_absent_document(tmp_path: Path):
    document = load_config_document(tmp_path / "absent.yaml")
    assert document.raw == {}
    assert document.sha256 is None
    assert document.exists is False


def test_a_non_mapping_document_is_rejected(tmp_path: Path):
    target = tmp_path / "project.yaml"
    target.write_text("- one\n- two\n", encoding="utf-8")

    with pytest.raises(ConfigFormatError):
        read_raw_config(target)
    with pytest.raises(ConfigFormatError):
        load_config_document(target)


def test_unreadable_yaml_is_rejected(tmp_path: Path):
    target = tmp_path / "project.yaml"
    target.write_text("a: [1, 2\n", encoding="utf-8")

    with pytest.raises(ConfigFormatError):
        read_raw_config(target)


# ---------------------------------------------------------------------------
# Patching
# ---------------------------------------------------------------------------


def test_patch_applies_every_update_and_keeps_unrelated_keys(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)

    patch_config(
        target,
        {
            "project.name": "Renamed",
            ("hpc", "slurm", "default_cpus"): 4,
            "unrelated.nested.value": 2,
        },
        document.sha256,
    )

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert written["project"]["name"] == "Renamed"
    assert written["hpc"]["slurm"]["default_cpus"] == 4
    assert written["unrelated"] == {"keep": True, "nested": {"value": 2}}
    # Templates and ~ survive untouched.
    assert written["project_root"] == "~/proj"
    assert written["paths"]["bids_dir"] == "${project_root}/bids"
    assert written["paths"]["cache_dir"] == "~/.cache/neuconn"


def test_patch_replaces_lists_wholesale(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)

    patch_config(
        target,
        {"fmriprep.output_spaces": ["T1w", "fsnative"]},
        document.sha256,
    )

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert written["fmriprep"]["output_spaces"] == ["T1w", "fsnative"]


def test_patch_can_delete_a_key(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)

    patch_config(target, {("unrelated", "keep"): DELETE}, document.sha256)

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert "keep" not in written["unrelated"]
    assert written["unrelated"]["nested"]["value"] == 1


def test_deleting_an_absent_path_creates_no_intermediate_mappings():
    raw = {"project": {"name": "A"}}

    candidate = config_module.apply_config_updates(
        raw,
        {
            ("software", "singularity_bind_mounts"): DELETE,
            ("group_analysis", "qc_profiles", "strict"): DELETE,
            ("absent",): DELETE,
        },
    )

    assert candidate == raw


def test_deleting_an_absent_path_writes_nothing(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)
    before = target.read_bytes()

    patch_config(
        target,
        {("software", "singularity_bind_mounts"): DELETE},
        document.sha256,
    )

    assert target.read_bytes() == before
    assert _backups(tmp_path) == []


def test_a_new_file_mode_follows_the_process_umask(tmp_path: Path):
    target = tmp_path / "new.yaml"

    patch_config(target, {"project.name": "Created"}, None)

    expected = 0o666 & ~config_module._current_umask()
    assert stat.S_IMODE(target.stat().st_mode) == expected


def test_reading_the_umask_never_changes_it(tmp_path: Path):
    """The umask is read once at import; no call may mutate process state."""

    def _proc_umask() -> int:
        with open("/proc/self/status", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("Umask:"):
                    return int(line.split()[1], 8)
        raise AssertionError("no Umask field")

    before = _proc_umask()

    assert config_module._current_umask() == before
    assert config_module._current_umask() == config_module._PROCESS_UMASK
    assert _proc_umask() == before

    target = tmp_path / "new.yaml"
    patch_config(target, {"project.name": "Created"}, None)
    assert _proc_umask() == before
    assert stat.S_IMODE(target.stat().st_mode) == 0o666 & ~before


def test_a_symlink_target_fails_closed(tmp_path: Path):
    real = _write(tmp_path / "real.yaml")
    link = tmp_path / "link.yaml"
    link.symlink_to(real)
    original = real.read_bytes()
    document = load_config_document(real)

    with pytest.raises(config_module.ConfigTargetError):
        patch_config(link, {"project.name": "Renamed"}, document.sha256)

    assert link.is_symlink()
    assert real.read_bytes() == original
    assert _backups(tmp_path) == []


def test_the_returned_document_is_the_file_this_writer_produced(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)

    result = patch_config(target, {"project.name": "Renamed"}, document.sha256)

    on_disk = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert result.raw == on_disk
    assert result.hydrated["project"]["name"] == "Renamed"
    assert result.sha256 == config_module.read_raw_config(target)[1]


def test_patch_returns_the_reloaded_document(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)

    result = patch_config(target, {"project.name": "Renamed"}, document.sha256)

    assert result.sha256 == config_module.read_raw_config(target)[1]
    assert result.hydrated["project"]["name"] == "Renamed"


def test_a_no_op_patch_writes_nothing_and_creates_no_backup(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)
    before = target.read_bytes()

    patch_config(target, {}, document.sha256)
    patch_config(target, {"project.name": "Original"}, document.sha256)

    assert target.read_bytes() == before
    assert _backups(tmp_path) == []


def test_patch_creates_exactly_one_backup_and_preserves_mode(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)
    original = target.read_text(encoding="utf-8")
    os.chmod(target, 0o640)

    patch_config(target, {"project.name": "Renamed"}, document.sha256)

    backups = _backups(tmp_path)
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == original
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert _temp_leftovers(tmp_path) == []


def test_patch_creates_a_missing_target(tmp_path: Path):
    target = tmp_path / "new.yaml"
    document = load_config_document(target)

    patch_config(target, {"project.name": "Created"}, document.sha256)

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert written == {"project": {"name": "Created"}}
    assert _backups(tmp_path) == []


# ---------------------------------------------------------------------------
# Conflicts and locking
# ---------------------------------------------------------------------------


def test_a_stale_hash_conflicts_without_writing_or_backing_up(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)
    before = target.read_bytes()

    with pytest.raises(ConfigConflictError):
        patch_config(target, {"project.name": "Renamed"}, "0" * 64)

    assert target.read_bytes() == before
    assert _backups(tmp_path) == []


def test_an_external_edit_between_load_and_patch_conflicts(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)

    target.write_text(SPARSE_RAW + 'extra: "added elsewhere"\n', encoding="utf-8")
    externally_written = target.read_bytes()

    with pytest.raises(ConfigConflictError):
        patch_config(target, {"project.name": "Renamed"}, document.sha256)

    assert target.read_bytes() == externally_written
    assert _backups(tmp_path) == []


def test_the_lock_is_bounded(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)
    before = target.read_bytes()

    with paths_module.file_lock(
        config_module.config_lock_path(target), timeout_seconds=1
    ):
        with pytest.raises(TimeoutError):
            patch_config(
                target, {"project.name": "Renamed"}, document.sha256, timeout=0.2
            )

    assert target.read_bytes() == before
    assert _backups(tmp_path) == []


def _race_worker(target: str, name: str, expected: str, queue) -> None:
    try:
        config_module.patch_config(
            target, {("project", "name"): name}, expected, timeout=20
        )
        queue.put("ok")
    except ConfigConflictError:
        queue.put("conflict")
    except BaseException as exc:  # pragma: no cover - surfaced by the assertion
        queue.put(f"error:{exc!r}")


def test_two_processes_with_the_same_hash_produce_exactly_one_winner(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)

    context = multiprocessing.get_context("fork")
    queue = context.Queue()
    workers = [
        context.Process(
            target=_race_worker,
            args=(str(target), name, document.sha256, queue),
        )
        for name in ("First", "Second")
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=60)

    results = sorted(queue.get() for _ in workers)
    assert results == ["conflict", "ok"], results
    # Only the winner replaced the file, so only the winner made a backup.
    assert len(_backups(tmp_path)) == 1
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["project"][
        "name"
    ] in {"First", "Second"}


# ---------------------------------------------------------------------------
# Candidate validation and failure behaviour
# ---------------------------------------------------------------------------


def test_a_malformed_candidate_is_rejected_before_any_write(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)
    before = target.read_bytes()

    with pytest.raises(ConfigValidationError):
        patch_config(target, {"paths": "not-a-mapping"}, document.sha256)

    assert target.read_bytes() == before
    assert _backups(tmp_path) == []


def test_a_failed_serialisation_writes_nothing(tmp_path: Path, monkeypatch):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)
    before = target.read_bytes()

    def _boom(*args, **kwargs):
        raise ValueError("simulated serialisation failure")

    monkeypatch.setattr(config_module.yaml, "dump", _boom)

    with pytest.raises(ValueError):
        patch_config(target, {"project.name": "Renamed"}, document.sha256)

    assert target.read_bytes() == before
    assert _backups(tmp_path) == []
    assert _temp_leftovers(tmp_path) == []


def test_a_failed_backup_aborts_before_touching_the_target(
    tmp_path: Path, monkeypatch
):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)
    before = target.read_bytes()

    def _boom(src, dst, *args, **kwargs):
        raise OSError("simulated backup failure")

    monkeypatch.setattr(config_module.shutil, "copy2", _boom)

    with pytest.raises(OSError):
        patch_config(target, {"project.name": "Renamed"}, document.sha256)

    assert target.read_bytes() == before
    assert _temp_leftovers(tmp_path) == []


def test_a_failed_replace_leaves_the_original_and_no_temp_file(
    tmp_path: Path, monkeypatch
):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)
    before = target.read_bytes()
    mode = stat.S_IMODE(target.stat().st_mode)

    def _boom(src, dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(paths_module.os, "replace", _boom)

    with pytest.raises(OSError):
        patch_config(target, {"project.name": "Renamed"}, document.sha256)

    assert target.read_bytes() == before
    assert stat.S_IMODE(target.stat().st_mode) == mode
    assert _temp_leftovers(tmp_path) == []


# ---------------------------------------------------------------------------
# replace_config
# ---------------------------------------------------------------------------


def test_replace_config_swaps_the_whole_raw_document(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)

    candidate = {"project": {"name": "Imported"}, "project_root": "~/other"}
    result = replace_config(target, candidate, document.sha256)

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert written == candidate
    assert result.hydrated["project"]["name"] == "Imported"


def test_replace_config_rejects_a_non_mapping(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)

    with pytest.raises(ConfigFormatError):
        replace_config(target, ["not", "a", "mapping"], document.sha256)


def test_replace_config_conflicts_on_a_stale_hash(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    before = target.read_bytes()

    with pytest.raises(ConfigConflictError):
        replace_config(target, {"project": {"name": "X"}}, "0" * 64)

    assert target.read_bytes() == before
    assert _backups(tmp_path) == []


def test_secure_save_config_requires_and_uses_the_expected_hash(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)

    config_module.save_config(
        {"project": {"name": "Secure"}}, str(target), expected_sha256=document.sha256
    )
    assert yaml.safe_load(target.read_text(encoding="utf-8")) == {
        "project": {"name": "Secure"}
    }

    with pytest.raises(ConfigConflictError):
        config_module.save_config(
            {"project": {"name": "Again"}}, str(target), expected_sha256=document.sha256
        )


# ---------------------------------------------------------------------------
# Settings allowlist
# ---------------------------------------------------------------------------


def test_only_allowlisted_paths_are_reported_as_editable():
    assert is_editable_path("project.name")
    assert is_editable_path(("hpc", "slurm", "default_cpus"))
    assert is_editable_path("group_analysis.qc_profiles.custom.fd_threshold")
    # Derived paths, facade fields and generated values are never editable.
    assert not is_editable_path("paths.bids_dir")
    assert not is_editable_path("project.root")
    assert not is_editable_path("xcpd.singularity_bind_mounts")
    assert not is_editable_path("pipeline.steps")
    assert not is_editable_path("unrelated.keep")


def test_untouched_values_produce_no_updates():
    baseline = {"project": {"name": "A"}, "paths": {"bids_dir": "/x/bids"}}
    current = {"project": {"name": "A"}, "paths": {"bids_dir": "/x/bids"}}
    assert compute_settings_updates(baseline, current) == {}


def test_an_edit_outside_the_allowlist_produces_no_update():
    baseline = {"paths": {"bids_dir": "/x/bids"}}
    current = {"paths": {"bids_dir": "/somewhere/else"}}
    assert compute_settings_updates(baseline, current) == {}


def test_dynamic_qc_profile_subtree_is_diffed_leaf_by_leaf():
    baseline = {
        "group_analysis": {
            "qc_profiles": {
                "strict": {"fd_threshold": 0.3, "name": "Strict"},
                "moderate": {"fd_threshold": 0.5},
            }
        }
    }
    current = {
        "group_analysis": {
            "qc_profiles": {
                "strict": {"fd_threshold": 0.4, "name": "Strict"},
                "lenient": {"fd_threshold": 0.8},
            }
        }
    }

    updates = compute_settings_updates(baseline, current)

    assert updates[("group_analysis", "qc_profiles", "strict", "fd_threshold")] == 0.4
    assert updates[("group_analysis", "qc_profiles", "lenient")] == {
        "fd_threshold": 0.8
    }
    assert updates[("group_analysis", "qc_profiles", "moderate")] is DELETE


def test_a_settings_save_never_materialises_defaults_or_derived_paths(tmp_path: Path):
    """The full Settings round trip: hydrate, edit one widget, save."""

    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)

    current = config_module.deepcopy(document.hydrated)
    current["project"]["name"] = "Renamed"

    updates = compute_settings_updates(document.hydrated, current)
    assert set(updates) == {("project", "name")}

    patch_config(target, updates, document.sha256)

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    # Only the edited leaf changed: no derived path, no facade field, no
    # default and no generated bind mount was written.
    assert written == {
        "project_root": "~/proj",
        "project": {"name": "Renamed"},
        "paths": {
            "bids_dir": "${project_root}/bids",
            "cache_dir": "~/.cache/neuconn",
        },
        "unrelated": {"keep": True, "nested": {"value": 1}},
    }


def test_the_allowlist_covers_the_widget_editing_surface():
    # Every tab contributes at least one editable path.
    for dotted in (
        "project.name",
        "project_root",
        "hpc.host",
        "hpc.slurm.partition",
        "hpc.resources.gpu_partitions",
        "software.singularity_images.xcp_d",
        "fmriprep.output_spaces",
        "xcpd.fc.fd_thresh",
        "connectivity.local_measures.bandpass",
        "group_analysis.permutations",
        "external_tools.julia_executable",
        "ec_methods.granger_lag_order",
        "study_design.covariates",
    ):
        assert dotted in SETTINGS_EDITABLE_PATHS, dotted


# ---------------------------------------------------------------------------
# Project-root edits and facade-generated bind mounts
# ---------------------------------------------------------------------------


def _root_edit_round_trip(target: Path, document, new_root: str):
    """Mirror the Paths tab: edit the root, re-hydrate, save the diff."""

    current = config_module.deepcopy(document.hydrated)
    current["project_root"] = new_root
    current = config_module.project_config.ensure_project_defaults(current)
    updates = compute_settings_updates(document.hydrated, current)
    return patch_config(target, updates, document.sha256)


def test_repeated_root_edits_never_persist_generated_bind_mounts(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)
    assert "software" not in document.raw

    lengths = []
    for new_root, previous_root in (
        ("/tmp/opencode/root-b", "/tmp/opencode/root-a"),
        ("/tmp/opencode/root-c", "/tmp/opencode/root-b"),
    ):
        document = _root_edit_round_trip(target, document, new_root)
        written = yaml.safe_load(target.read_text(encoding="utf-8"))
        # The raw file never gains a bind-mount list...
        assert "software" not in written, written
        assert written["project_root"] == new_root

        mounts = document.hydrated["software"]["singularity_bind_mounts"]
        # ...the required mounts for the new root are present...
        assert set(
            config_module.project_config.default_bind_mounts(Path(new_root))
        ) <= set(mounts)
        # ...nothing from the previous root survives...
        assert not [entry for entry in mounts if entry.startswith(previous_root)]
        # ...and nothing is duplicated.
        assert len(mounts) == len(set(mounts))
        lengths.append(len(mounts))

    # Repeated edits must not accumulate entries.
    assert lengths[0] == lengths[1], lengths


def test_root_edits_do_not_accumulate_mounts_when_the_file_stores_some(
    tmp_path: Path,
):
    target = _write(
        tmp_path / "project.yaml",
        SPARSE_RAW + 'software:\n  singularity_bind_mounts:\n    - "/data/keep"\n',
    )
    document = load_config_document(target)
    stored_before = document.raw["software"]["singularity_bind_mounts"]

    document = _root_edit_round_trip(target, document, "/tmp/opencode/root-b")
    document = _root_edit_round_trip(target, document, "/tmp/opencode/root-c")

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert written["software"]["singularity_bind_mounts"] == stored_before


def test_an_explicit_bind_mount_edit_strips_generated_entries(tmp_path: Path):
    target = _write(tmp_path / "project.yaml")
    document = load_config_document(target)
    displayed = list(document.hydrated["software"]["singularity_bind_mounts"])

    updates = compute_settings_updates(
        document.hydrated,
        document.hydrated,
        {
            "software.singularity_bind_mounts": strip_generated_bind_mounts(
                displayed + ["/data/extra"], document.hydrated
            )
        },
    )
    patch_config(target, updates, document.sha256)

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert written["software"]["singularity_bind_mounts"] == ["/data/extra"]

    # Round trip: hydration puts the required mounts back, so the hydrated view
    # is unchanged and a second save is a no-op.
    reloaded = load_config_document(target)
    assert "/data/extra" in reloaded.hydrated["software"]["singularity_bind_mounts"]
    assert compute_settings_updates(reloaded.hydrated, reloaded.hydrated) == {}


def test_bind_mounts_are_never_written_from_the_hydrated_diff():
    baseline = {"software": {"singularity_bind_mounts": ["/a"]}}
    current = {"software": {"singularity_bind_mounts": ["/a", "/b"]}}

    assert compute_settings_updates(baseline, current) == {}


def test_stripping_uses_both_the_current_and_the_baseline_root(tmp_path: Path):
    baseline = hydrate_config({"project_root": "/tmp/opencode/root-a"})
    current = hydrate_config({"project_root": "/tmp/opencode/root-b"})
    submitted = (
        list(baseline["software"]["singularity_bind_mounts"])
        + list(current["software"]["singularity_bind_mounts"])
        + ["/data/extra"]
    )

    stripped = strip_generated_bind_mounts(submitted, current, baseline)

    assert stripped == ["/data/extra"]
    # Without the baseline root the previous root's generated paths survive.
    assert any(
        entry.startswith("/tmp/opencode/root-a")
        for entry in strip_generated_bind_mounts(submitted, current)
    )


def test_an_explicit_update_outside_the_allowlist_is_ignored():
    updates = compute_settings_updates(
        {}, {}, {"paths.bids_dir": "/somewhere", "software.singularity_bind_mounts": ["/x"]}
    )

    assert updates == {("software", "singularity_bind_mounts"): ["/x"]}
