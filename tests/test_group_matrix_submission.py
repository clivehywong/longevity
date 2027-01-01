"""Stage B graph/network integration — submission, workflow tracking, HPC scan.

Scope:
  * ``neuconn_app/pages_connectivity_submit/04_submit_group_stats.py``
  * ``neuconn_app/utils/connectivity_workflow.py``

Everything is synthetic.  No job is ever submitted, no SSH/HPC connection is
opened (the scan is exercised through a fake connection object), and no real
subject data is read.
"""

from __future__ import annotations

import importlib
import shlex
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils.connectivity_workflow import ConnectivityWorkflowManager  # noqa: E402

SUBMIT_PAGE = "neuconn_app/pages_connectivity_submit/04_submit_group_stats.py"
REMOTE_BASE = "/remote/project"
PIPELINE = "fc"
ATLAS = "4S256Parcels"
MEASURE = "pearson"
CONTRAST = "ses-02_minus_ses-01"
METHOD = "paired_t_fdr"

#: With no XCP-D outputs on disk the page pre-selects nothing and offers this
#: manual text input instead of an atlas selectbox.
MANUAL_ATLAS_LABEL = "Atlas (no XCP-D outputs found on disk, enter manually)"


def _page():
    return importlib.import_module("pages_connectivity_submit.04_submit_group_stats")


# ---------------------------------------------------------------------------
# Submission page (driven through Streamlit AppTest; preview only)
# ---------------------------------------------------------------------------


def _app_test(tmp_path: Path, template: str):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(REPO_ROOT / SUBMIT_PAGE), default_timeout=180)
    at.session_state["config"] = {
        "project_root": str(tmp_path),
        "paths": {"project_root": str(tmp_path)},
    }
    at.session_state["submit_group_template"] = template
    at.run()
    assert not at.exception, [str(e) for e in at.exception]
    return at


def _widget(at, kind, label):
    for w in getattr(at, kind):
        if w.label == label:
            return w
    raise AssertionError(f"{kind} {label!r} not found")


def _preview_command(at) -> str:
    button = next(b for b in at.button if "Build command preview" in b.label)
    button.click().run()
    assert not at.exception, [str(e) for e in at.exception]
    return at.session_state["submit_group_last_command"]


def _click_preview(at) -> None:
    """Click the preview button and re-run, without reading the result."""
    button = next(b for b in at.button if "Build command preview" in b.label)
    button.click().run()
    assert not at.exception, [str(e) for e in at.exception]


def _enter_manual_atlas(at, value: str = ATLAS) -> None:
    """Type an atlas ID into the manual (empty-state) Atlas text input."""
    _widget(at, "text_input", MANUAL_ATLAS_LABEL).set_value(value).run()
    assert not at.exception, [str(e) for e in at.exception]


def test_matrix_contrast_is_restricted_to_the_backend_supported_contrast(tmp_path) -> None:
    at = _app_test(tmp_path, "Matrix")
    options = _widget(at, "selectbox", "Contrast").options
    assert options == ["ses-02_minus_ses-01", "walking_minus_control_delta"]


def test_local_matrix_mode_fails_closed_on_missing_or_unsafe_atlas(tmp_path) -> None:
    at = _app_test(tmp_path, "Matrix")
    _widget(at, "radio", "Execution location").set_value("Local").run()
    assert not at.exception, [str(e) for e in at.exception]
    _click_preview(at)
    assert at.session_state["submit_group_last_command"] == ""
    assert any("require a non-empty atlas" in str(e.value) for e in at.error)

    _enter_manual_atlas(at, " 4S256Parcels")
    _click_preview(at)
    assert at.session_state["submit_group_last_command"] == ""
    assert any("Command build failed" in str(e.value) for e in at.error)


def test_voxel_contrast_options_are_unchanged(tmp_path) -> None:
    at = _app_test(tmp_path, "Voxel")
    options = _widget(at, "selectbox", "Contrast").options
    assert "ses-02_minus_ses-01" in options
    assert "group-walking_minus_control" in options


def test_matrix_submission_passes_the_canonical_out_path(tmp_path) -> None:
    at = _app_test(tmp_path, "Matrix")
    _enter_manual_atlas(at)
    _widget(at, "text_input", "Output root").set_value(
        "derivatives/connectivity/group/"
    ).run()
    cmd = _preview_command(at)
    parts = shlex.split(cmd)

    assert parts[parts.index("--kind") + 1] == "matrix"
    assert parts[parts.index("--matrix-kind") + 1] == "network"
    assert parts[parts.index("--atlas") + 1] == ATLAS
    assert parts[parts.index("--out") + 1] == CANONICAL_OUT


CANONICAL_OUT = (
    "derivatives/connectivity/fc/group/network/atlas-4S256Parcels/"
    "measure-pearson/ses-02_minus_ses-01/paired_t_fdr/"
)


def test_matrix_submission_ignores_a_custom_generic_root(tmp_path) -> None:
    """Network runs always use the canonical location beneath the project."""
    at = _app_test(tmp_path, "Matrix")
    _enter_manual_atlas(at)
    _widget(at, "text_input", "Output root").set_value("/data/custom_base").run()
    cmd = _preview_command(at)
    parts = shlex.split(cmd)

    assert parts[parts.index("--out") + 1] == CANONICAL_OUT


def test_matrix_submission_ignores_a_custom_relative_root(tmp_path) -> None:
    at = _app_test(tmp_path, "Matrix")
    _enter_manual_atlas(at)
    _widget(at, "text_input", "Output root").set_value(
        "derivatives/connectivity/alt"
    ).run()
    cmd = _preview_command(at)
    parts = shlex.split(cmd)

    assert parts[parts.index("--out") + 1] == CANONICAL_OUT


def test_canonical_out_is_the_location_the_viewer_discovers(tmp_path) -> None:
    """The submitted --out must be exactly what discover_runs() finds."""
    import importlib

    from utils.group_matrix_results import canonical_run_relpath, discover_runs

    at = _app_test(tmp_path, "Matrix")
    _enter_manual_atlas(at)
    cmd = _preview_command(at)
    parts = shlex.split(cmd)
    out = parts[parts.index("--out") + 1]

    assert out == canonical_run_relpath(
        PIPELINE, ATLAS, MEASURE, CONTRAST, METHOD
    )

    # Writing the backend files there makes the viewer discover that exact path.
    page = importlib.import_module("pages_connectivity.03_Group_Seed_Connectivity")
    run_dir = tmp_path / out
    run_dir.mkdir(parents=True, exist_ok=True)
    import pandas as pd

    pd.DataFrame([[0.0]], index=["A"], columns=["A"]).to_csv(
        run_dir / "tstat.tsv", sep="\t"
    )
    pd.DataFrame(
        {"parcel_i": [], "parcel_j": [], "t": [], "p_corr": []}
    ).to_csv(run_dir / "significant_edges.tsv", sep="\t", index=False)
    (run_dir / "report.json").write_text("{}", encoding="utf-8")

    runs = discover_runs(tmp_path, PIPELINE)
    assert [r.run_dir for r in runs] == [run_dir]
    assert page is not None


def test_network_matrix_caption_states_the_canonical_rule() -> None:
    text = (REPO_ROOT / SUBMIT_PAGE).read_text(encoding="utf-8")
    assert "Network matrix outputs always use the canonical location" in text
    assert "applies to voxel and seed matrix" in text
    assert "it is not used for network matrix runs" in text


def test_seed_matrix_kind_keeps_the_existing_output_root(tmp_path) -> None:
    """No seed-matrix layout is invented; the seed branch is untouched."""
    at = _app_test(tmp_path, "Matrix")
    _widget(at, "selectbox", "Matrix kind").set_value("seed").run()
    _widget(at, "text_input", "Output root").set_value("/data/custom_base").run()
    cmd = _preview_command(at)
    parts = shlex.split(cmd)

    assert parts[parts.index("--matrix-kind") + 1] == "seed"
    assert parts[parts.index("--out") + 1] == "/data/custom_base"


def test_voxel_submission_out_semantics_are_unchanged(tmp_path) -> None:
    at = _app_test(tmp_path, "Voxel")
    _widget(at, "text_input", "Output root").set_value("derivatives/connectivity/group/").run()
    cmd = _preview_command(at)
    parts = shlex.split(cmd)

    assert parts[parts.index("--kind") + 1] == "voxel"
    assert parts[parts.index("--out") + 1] == "derivatives/connectivity/group/"


def test_no_job_is_submitted_by_the_submission_tests(tmp_path) -> None:
    """Only the preview button is ever clicked; Submit is never pressed."""
    at = _app_test(tmp_path, "Matrix")
    # A valid atlas, so this exercises a successful preview on purpose rather
    # than passing by accident through the empty-atlas refusal.
    _enter_manual_atlas(at)
    cmd = _preview_command(at)
    state = at.session_state
    assert "submit_group_last_command" in state
    assert cmd and "--atlas" in shlex.split(cmd)
    # The page never records a submission id in these tests.
    assert "hpc_monitor_job_id" not in state


def test_network_matrix_without_an_atlas_refuses_to_build_a_command(tmp_path) -> None:
    """Fail closed: no usable atlas -> no command, and no stale/new preview.

    With no XCP-D outputs the page pre-selects nothing, so the network-matrix
    branch must refuse to build a command instead of emitting a generic
    ``--out`` with no ``--atlas``.  ``submit_group_last_command`` keeps its
    ``""`` default: nothing new is recorded, and nothing stale survives.
    """
    at = _app_test(tmp_path, "Matrix")

    # Nothing is pre-selected when no XCP-D outputs exist.
    assert _widget(at, "text_input", MANUAL_ATLAS_LABEL).value == ""

    _click_preview(at)
    assert at.session_state["submit_group_last_command"] == ""
    assert any("require a non-empty atlas" in str(e.value) for e in at.error)

    # A whitespace-only atlas is blank too and is refused the same way.
    _enter_manual_atlas(at, "   ")
    _click_preview(at)
    assert at.session_state["submit_group_last_command"] == ""
    assert any("require a non-empty atlas" in str(e.value) for e in at.error)


def test_network_matrix_with_an_unsafe_atlas_refuses_to_build_a_command(
    tmp_path,
) -> None:
    """A nonblank but invalid atlas must not fall back to a generic --out.

    The page cannot resolve the canonical run directory for such a value, so
    without the central guard the preview would silently emit the generic
    output root.  The refusal must leave ``submit_group_last_command`` at its
    ``""`` default: no new command, and nothing stale.
    """
    for bad_atlas in (" 4S256Parcels", "4S256Parcels ", "sub/dir", "..", "a\x00b"):
        at = _app_test(tmp_path, "Matrix")
        _enter_manual_atlas(at, bad_atlas)
        _click_preview(at)

        assert at.session_state["submit_group_last_command"] == "", bad_atlas
        assert any(
            "single safe atlas path component" in str(e.value) for e in at.error
        ), bad_atlas


# ---------------------------------------------------------------------------
# Workflow tracking
# ---------------------------------------------------------------------------


def _config(tmp_path: Path) -> dict:
    project_root = tmp_path / "project"
    project_root.mkdir(parents=True, exist_ok=True)
    return {
        "project_root": str(project_root),
        "paths": {
            "project_root": str(project_root),
            "subject_level_dir": str(project_root / "derivatives" / "subject_level"),
            "group_level_dir": str(project_root / "derivatives" / "group_level"),
        },
        "hpc": {
            "host": "cluster.example.edu",
            "user": "tester",
            "remote_paths": {"base": str(project_root)},
            "slurm": {"partition": "default"},
        },
    }


def test_group_stats_output_dir_honours_options_out(tmp_path) -> None:
    manager = ConnectivityWorkflowManager(_config(tmp_path))
    out = "derivatives/connectivity/fc/group/network/atlas-A/measure-pearson/c/m/"
    assert manager._output_dir("group_stats", {"out": out}) == out


def test_explicit_output_dir_still_wins_over_out(tmp_path) -> None:
    manager = ConnectivityWorkflowManager(_config(tmp_path))
    assert manager._output_dir(
        "group_stats", {"output_dir": "/explicit", "out": "/from-out"}
    ) == "/explicit"


def test_group_stats_falls_back_to_group_level_dir_without_out(tmp_path) -> None:
    manager = ConnectivityWorkflowManager(_config(tmp_path))
    expected = str(tmp_path / "project" / "derivatives" / "group_level")
    assert manager._output_dir("group_stats", {}) == expected


def test_other_analysis_types_are_unchanged(tmp_path) -> None:
    manager = ConnectivityWorkflowManager(_config(tmp_path))
    expected = str(tmp_path / "project" / "derivatives" / "subject_level")
    assert manager._output_dir("seed_connectivity", {"out": "/ignored"}) == expected


def test_dry_run_group_submission_records_the_out_directory(tmp_path) -> None:
    manager = ConnectivityWorkflowManager(_config(tmp_path))
    out = "derivatives/connectivity/fc/group/network/atlas-A/measure-pearson/c/m/"
    submission = manager.submit(
        "group_stats",
        # matrix_kind is mandatory since the fail-closed matrix-kind guard: a
        # network matrix run declares its atlas, a seed matrix run does not.
        {"kind": "matrix", "matrix_kind": "network", "atlas": "A",
         "pipeline": "fc", "out": out},
        [],
        dry_run=True,
    )
    assert submission.output_dir == out


def test_manager_refuses_a_network_matrix_command_without_an_atlas(tmp_path) -> None:
    """The guard lives in the builder, so preview, dry-run and submit all fail."""
    manager = ConnectivityWorkflowManager(_config(tmp_path))
    base = {
        "kind": "matrix",
        "matrix_kind": "network",
        "pipeline": PIPELINE,
        "measure": MEASURE,
        "contrast": CONTRAST,
        "method": METHOD,
        "out": "derivatives/connectivity/group/",
    }

    for blank in ({}, {"atlas": ""}, {"atlas": "   "}):
        options = {**base, **blank}
        with pytest.raises(ValueError, match="require a non-empty atlas"):
            manager.build_group_level_command(options)
        with pytest.raises(ValueError, match="require a non-empty atlas"):
            manager.submit("group_stats", options, [], dry_run=True)

    # A valid atlas is still accepted, and seed-matrix is untouched.
    cmd = manager.build_group_level_command({**base, "atlas": ATLAS})
    assert shlex.split(cmd)[shlex.split(cmd).index("--atlas") + 1] == ATLAS
    seed_cmd = manager.build_group_level_command({**base, "matrix_kind": "seed"})
    assert "--atlas" not in shlex.split(seed_cmd)


def test_manager_refuses_an_unsafe_network_matrix_atlas(tmp_path) -> None:
    """Nonblank but invalid atlases are refused, never silently normalized.

    Each value below cannot be a single safe path component, so the canonical
    run directory is unresolvable; emitting the generic ``--out`` instead would
    hide that.  Valid existing atlas IDs must keep working byte-for-byte.
    """
    manager = ConnectivityWorkflowManager(_config(tmp_path))
    base = {
        "kind": "matrix",
        "matrix_kind": "network",
        "pipeline": PIPELINE,
        "measure": MEASURE,
        "contrast": CONTRAST,
        "method": METHOD,
        "out": "derivatives/connectivity/group/",
    }

    unsafe = [
        " 4S256Parcels",       # leading whitespace
        "4S256Parcels ",       # trailing whitespace
        "\t4S256Parcels",      # leading tab
        "sub/dir",             # path separator
        "..\\escape",          # backslash separator
        "..",                  # traversal
        ".",                   # traversal
        "a\x00b",              # NUL byte
        ["4S256Parcels", "Schaefer400"],  # not exactly one atlas
    ]
    for atlas in unsafe:
        options = {**base, "atlas": atlas}
        with pytest.raises(ValueError, match="atlas"):
            manager.build_group_level_command(options)
        with pytest.raises(ValueError, match="atlas"):
            manager.submit("group_stats", options, [], dry_run=True)

    # Existing atlas IDs are unchanged and are emitted verbatim.
    for valid in (ATLAS, "Schaefer400", "DiFuMo256", "4S256Parcels+"):
        parts = shlex.split(manager.build_group_level_command({**base, "atlas": valid}))
        assert parts[parts.index("--atlas") + 1] == valid

    # Unsafe atlases stay harmless for the seed-matrix and voxel branches.
    for kind in ({"matrix_kind": "seed"}, {"kind": "voxel", "matrix_kind": None}):
        options = {**base, "atlas": "sub/dir", **kind}
        assert manager.build_group_level_command(options)


# ---------------------------------------------------------------------------
# Fail-closed matrix-kind guard
# ---------------------------------------------------------------------------


def test_matrix_command_without_a_matrix_kind_is_refused(tmp_path) -> None:
    """A direct kind=matrix call must not bypass the network-atlas guard.

    ``_require_network_matrix_atlas`` keys on ``matrix_kind``; without one it
    returns immediately, so a direct ``build_group_level_command`` /
    ``submit`` call could emit a matrix command whose branch was never
    validated.  The builder now refuses instead of defaulting.
    """
    manager = ConnectivityWorkflowManager(_config(tmp_path))
    base = {
        "kind": "matrix",
        "pipeline": PIPELINE,
        "measure": MEASURE,
        "contrast": CONTRAST,
        "method": METHOD,
        "out": "derivatives/connectivity/group/",
    }

    for missing in ({}, {"matrix_kind": None}, {"matrix_kind": ""}):
        options = {**base, **missing}
        with pytest.raises(ValueError, match="require an explicit matrix_kind"):
            manager.build_group_level_command(options)
        with pytest.raises(ValueError, match="require an explicit matrix_kind"):
            manager.submit("group_stats", options, [], dry_run=True)

    # A well-formed atlas does not rescue a missing matrix kind: the branch
    # itself is undetermined, so nothing is emitted.
    with pytest.raises(ValueError, match="require an explicit matrix_kind"):
        manager.build_group_level_command({**base, "atlas": ATLAS})


def test_matrix_command_with_an_unrecognised_matrix_kind_is_refused(tmp_path) -> None:
    """The value is forwarded verbatim, so it is never normalized or guessed."""
    manager = ConnectivityWorkflowManager(_config(tmp_path))
    base = {
        "kind": "matrix",
        "pipeline": PIPELINE,
        "measure": MEASURE,
        "contrast": CONTRAST,
        "method": METHOD,
        "out": "derivatives/connectivity/group/",
        "atlas": ATLAS,
    }
    for bad in ("Network", " network ", "network ", "seed_", "nbs", "NETWORK"):
        with pytest.raises(ValueError, match="exactly"):
            manager.build_group_level_command({**base, "matrix_kind": bad})

    # A non-string value is not a matrix kind at all, so it fails closed on the
    # "explicit matrix_kind" branch instead of being coerced.
    for bad in (1, ["network"], {"kind": "network"}, True):
        with pytest.raises(ValueError, match="require an explicit matrix_kind"):
            manager.build_group_level_command({**base, "matrix_kind": bad})


def test_explicit_matrix_kinds_are_unchanged(tmp_path) -> None:
    """network still needs a usable atlas; seed keeps its existing behaviour."""
    manager = ConnectivityWorkflowManager(_config(tmp_path))
    base = {
        "kind": "matrix",
        "pipeline": PIPELINE,
        "measure": MEASURE,
        "contrast": CONTRAST,
        "method": METHOD,
        "out": "derivatives/connectivity/group/",
    }

    network = manager.build_group_level_command(
        {**base, "matrix_kind": "network", "atlas": ATLAS})
    assert shlex.split(network)[shlex.split(network).index("--matrix-kind") + 1] == "network"

    with pytest.raises(ValueError, match="require a non-empty atlas"):
        manager.build_group_level_command({**base, "matrix_kind": "network"})

    seed = manager.build_group_level_command({**base, "matrix_kind": "seed"})
    assert shlex.split(seed)[shlex.split(seed).index("--matrix-kind") + 1] == "seed"
    assert "--atlas" not in shlex.split(seed)


def test_voxel_and_legacy_commands_do_not_need_a_matrix_kind(tmp_path) -> None:
    """The new guard is scoped to kind=matrix only."""
    manager = ConnectivityWorkflowManager(_config(tmp_path))
    assert manager.build_group_level_command(
        {"kind": "voxel", "pipeline": PIPELINE, "measure": MEASURE,
         "contrast": CONTRAST, "method": METHOD, "out": "results/group_voxel"}
    )
    assert manager.build_group_level_command(
        {"kind": "custom_voxel", "pipeline": PIPELINE, "out": "results/custom"}
    )
    assert manager.build_group_level_command({"subject_job_id": "12345"})


def test_submit_page_always_supplies_an_explicit_matrix_kind() -> None:
    """Page 04 is unchanged: it always passes matrix_kind to the builder."""
    text = (REPO_ROOT / SUBMIT_PAGE).read_text(encoding="utf-8")
    assert '"matrix_kind": matrix_kind,' in text
    assert '"kind": "matrix",' in text


# ---------------------------------------------------------------------------
# HPC scan parsing (fake connection only — no SSH, no HPC)
# ---------------------------------------------------------------------------


class FakeConnection:
    """Records the executed command and returns a canned ``find`` result."""

    def __init__(self, stdout: str, exit_code: int = 0) -> None:
        self.stdout = stdout
        self.exit_code = exit_code
        self.commands: list[str] = []
        self.connected = False
        self.disconnected = False

    def connect(self) -> None:
        self.connected = True

    def disconnect(self) -> None:
        self.disconnected = True

    def execute(self, command: str, timeout: int = 60):
        self.commands.append(command)
        return self.stdout, "", self.exit_code


def _hpc_config() -> dict:
    return {
        "hpc": {
            "host": "cluster.example.edu",
            "user": "tester",
            "remote_paths": {"base": REMOTE_BASE},
        }
    }


def _run_dir(atlas: str, measure: str, contrast: str, method: str) -> str:
    return (
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/network/"
        f"atlas-{atlas}/measure-{measure}/{contrast}/{method}"
    )


def test_scan_command_includes_the_new_matrix_markers(tmp_path) -> None:
    page = _page()
    conn = FakeConnection("")
    page._scan_hpc_group_stats(_hpc_config(), PIPELINE, tmp_path, connection=conn)
    cmd = conn.commands[0]
    assert "-name 'tstat.tsv'" in cmd
    assert "-name 'significant_edges.tsv'" in cmd
    assert "-name 'report.json'" in cmd
    # Legacy markers are preserved.
    assert "-name 'tstat*.nii.gz'" in cmd
    assert "-name '*connectivity_matrix.h5'" in cmd
    assert "-name 'matrix_stats.csv'" in cmd
    assert "-name 'randomise_tstat*.nii.gz'" in cmd


def test_scan_records_the_exact_run_directory_and_dedups_markers(tmp_path) -> None:
    page = _page()
    run_dir = _run_dir(ATLAS, MEASURE, CONTRAST, METHOD)
    stdout = "\n".join(
        f"{run_dir}/{name}"
        for name in ("tstat.tsv", "significant_edges.tsv", "report.json")
    )
    conn = FakeConnection(stdout)
    results = page._scan_hpc_group_stats(
        _hpc_config(), PIPELINE, tmp_path, connection=conn
    )

    assert len(results) == 1
    key, info = next(iter(results.items()))
    # The key is a unique relative run key, not the broad group/network dir.
    assert key == (
        f"derivatives/connectivity/{PIPELINE}/group/network/atlas-{ATLAS}/"
        f"measure-{MEASURE}/{CONTRAST}/{METHOD}"
    )
    # All three markers collapse to exactly one exact run directory.
    assert info["remote"] == [run_dir]
    assert info["missing"] is True


def test_scan_does_not_collapse_distinct_runs(tmp_path) -> None:
    page = _page()
    runs = [
        _run_dir(ATLAS, MEASURE, CONTRAST, METHOD),
        _run_dir("Schaefer400", MEASURE, CONTRAST, METHOD),
        _run_dir(ATLAS, "spearman", CONTRAST, METHOD),
        _run_dir(ATLAS, MEASURE, CONTRAST, "nbs"),
    ]
    stdout = "\n".join(f"{d}/tstat.tsv" for d in runs)
    conn = FakeConnection(stdout)
    results = page._scan_hpc_group_stats(
        _hpc_config(), PIPELINE, tmp_path, connection=conn
    )

    assert len(results) == 4
    assert len({v["remote"][0] for v in results.values()}) == 4


def test_scan_maps_a_present_local_run_directory(tmp_path) -> None:
    page = _page()
    run_dir = _run_dir(ATLAS, MEASURE, CONTRAST, METHOD)
    relative = Path(run_dir).relative_to(REMOTE_BASE)
    local = tmp_path / relative
    local.mkdir(parents=True)

    conn = FakeConnection(f"{run_dir}/tstat.tsv")
    results = page._scan_hpc_group_stats(
        _hpc_config(), PIPELINE, tmp_path, connection=conn
    )
    key, info = next(iter(results.items()))
    assert info["missing"] is False
    assert info["local"] == [str(local)]


def test_scan_preserves_legacy_voxel_and_hdf5_behaviour(tmp_path) -> None:
    page = _page()
    lines = [
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/seed/"
        "sphere-0_-52_26_r6/measure-pearson/2x2_mixed/randomise_outputs/"
        "randomise_tstat1.nii.gz",
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/alff/"
        "2x2_mixed/tstat1.nii.gz",
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/network/"
        "matrix_stats.csv",
    ]
    conn = FakeConnection("\n".join(lines))
    results = page._scan_hpc_group_stats(
        _hpc_config(), PIPELINE, tmp_path, connection=conn
    )

    assert "sphere-0_-52_26_r6" in results
    assert results["sphere-0_-52_26_r6"]["remote"] == [
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/seed/"
        "sphere-0_-52_26_r6"
    ]
    assert "alff" in results
    assert results["alff"]["remote"] == [
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/alff"
    ]
    assert "network" in results


def test_non_canonical_matrix_marker_is_skipped_entirely(tmp_path) -> None:
    """A report.json under a legacy seed/voxel path must not create a result."""
    page = _page()
    lines = [
        # Legacy seed path with a matrix marker -> must be skipped.
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/seed/"
        "sphere-0_-52_26_r6/measure-pearson/report.json",
        # Legacy voxel path with a matrix marker -> must be skipped.
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/alff/"
        "2x2_mixed/report.json",
        # Wrong depth under group/network -> must be skipped.
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/network/"
        "atlas-4S256Parcels/report.json",
        # Missing measure- level -> must be skipped.
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/network/"
        "atlas-4S256Parcels/2x2_mixed/nbs/tstat.tsv",
        # A genuine legacy marker still works.
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/alff/"
        "2x2_mixed/tstat1.nii.gz",
    ]
    conn = FakeConnection("\n".join(lines))
    results = page._scan_hpc_group_stats(
        _hpc_config(), PIPELINE, tmp_path, connection=conn
    )

    assert list(results) == ["alff"], results
    assert results["alff"]["remote"] == [
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/alff"
    ]


def test_canonical_matrix_marker_is_still_recognised(tmp_path) -> None:
    page = _page()
    run_dir = _run_dir(ATLAS, MEASURE, CONTRAST, METHOD)
    conn = FakeConnection(f"{run_dir}/report.json")
    results = page._scan_hpc_group_stats(
        _hpc_config(), PIPELINE, tmp_path, connection=conn
    )
    assert len(results) == 1
    info = next(iter(results.values()))
    assert info["remote"] == [run_dir]


def test_matrix_marker_with_empty_atlas_or_measure_is_skipped(tmp_path) -> None:
    page = _page()
    lines = [
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/network/"
        f"atlas-/measure-{MEASURE}/{CONTRAST}/{METHOD}/tstat.tsv",
        f"{REMOTE_BASE}/derivatives/connectivity/{PIPELINE}/group/network/"
        f"atlas-{ATLAS}/measure-/{CONTRAST}/{METHOD}/tstat.tsv",
    ]
    conn = FakeConnection("\n".join(lines))
    results = page._scan_hpc_group_stats(
        _hpc_config(), PIPELINE, tmp_path, connection=conn
    )
    assert results == {}


def test_scan_raises_on_a_failed_find(tmp_path) -> None:
    page = _page()
    conn = FakeConnection("", exit_code=1)
    with pytest.raises(RuntimeError, match="HPC find command failed"):
        page._scan_hpc_group_stats(
            _hpc_config(), PIPELINE, tmp_path, connection=conn
        )


def test_scan_never_opens_a_connection_when_one_is_supplied(tmp_path) -> None:
    page = _page()
    conn = FakeConnection("")
    page._scan_hpc_group_stats(_hpc_config(), PIPELINE, tmp_path, connection=conn)
    assert conn.connected is False
    assert conn.disconnected is False
