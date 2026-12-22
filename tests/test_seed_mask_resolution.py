"""Brain-mask resolution for ``script/compute_seed_connectivity_xcpd.py``.

The project dilated-MNI mask must be resolved from the explicit ``--bids-root``
the caller passes. It must never come from the current working directory, and
never from an attribute of the discovered XCP-D outputs: ``XcpdOutputs`` has no
``bids_root`` field, so the previous ``hasattr`` probe always fell through to
``Path.cwd()`` and silently masked with whatever ``atlases/`` tree happened to
sit next to the process.

Each test runs the real ``_process_seed`` on a tiny synthetic subject from an
unrelated working directory that carries its own decoy ``atlases/`` tree, and
asserts on the provenance recorded in ``*_meta.json``.

Run:
    python -m pytest tests/test_seed_mask_resolution.py -v
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import nibabel as nib
import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "script"))
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

import compute_seed_connectivity_xcpd as csc  # noqa: E402
from utils import brain_mask_policy as bmp  # noqa: E402

SUBJECT = "sub-901"
SESSION = "ses-01"
PIPELINE = "fc"
ATLAS = "DemoAtlas"
PARCEL = "ParcelA"
PARCELS = ("ParcelA", "ParcelB", "ParcelC")

BOLD_SHAPE = (4, 4, 4)
N_TIMEPOINTS = 24
TR = 0.8

#: Voxel counts chosen so the three candidate masks are distinguishable.
PROJECT_MASK_VOXELS = 10
FSL_MASK_VOXELS = 20
CWD_DECOY_MASK_VOXELS = 40


# ---------------------------------------------------------------------------
# Synthetic inputs
# ---------------------------------------------------------------------------


def _write_mask(path: Path, n_voxels: int) -> Path:
    data = np.zeros(BOLD_SHAPE, dtype=np.float32)
    data.ravel()[:n_voxels] = 1.0
    path.parent.mkdir(parents=True, exist_ok=True)
    nib.save(nib.Nifti1Image(data, np.eye(4)), str(path))
    return path


def _write_bold(path: Path) -> Path:
    rng = np.random.default_rng(7)
    data = rng.normal(100.0, 5.0, size=(*BOLD_SHAPE, N_TIMEPOINTS)).astype(np.float32)
    path.parent.mkdir(parents=True, exist_ok=True)
    nib.save(nib.Nifti1Image(data, np.eye(4)), str(path))
    return path


def _write_atlas_timeseries(path: Path) -> Path:
    rng = np.random.default_rng(11)
    frame = pd.DataFrame(
        {parcel: rng.normal(0.0, 1.0, size=N_TIMEPOINTS) for parcel in PARCELS}
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, sep="\t", index=False)
    return path


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A project root plus an unrelated working directory with a decoy mask."""

    project = tmp_path / "project"
    (project / "bids").mkdir(parents=True)

    cwd = tmp_path / "unrelated-cwd"
    _write_mask(cwd / "atlases" / csc.BRAIN_MASK_FILENAME, CWD_DECOY_MASK_VOXELS)

    # A FSL tree that exists but is empty unless a test stages a mask in it.
    fsl = tmp_path / "fsl"
    (fsl / "data" / "standard").mkdir(parents=True)
    monkeypatch.setenv("FSLDIR", str(fsl))
    monkeypatch.chdir(cwd)

    bold = _write_bold(tmp_path / "inputs" / "bold.nii.gz")
    timeseries = _write_atlas_timeseries(
        tmp_path / "inputs" / f"{ATLAS}_timeseries.tsv"
    )

    return SimpleNamespace(
        project=project.resolve(),
        cwd=cwd.resolve(),
        fsl=fsl.resolve(),
        bold=bold,
        timeseries=timeseries,
        out_root=tmp_path / "out",
    )


def _run_seed(
    workspace: SimpleNamespace,
    bids_root: Path,
    caplog: pytest.LogCaptureFixture | None = None,
) -> dict:
    """Run one synthetic seed through ``_process_seed``; return its meta.json."""

    seed = csc._parse_seed_spec(f"atlas-{ATLAS}:{PARCEL}")
    xcpd_out = SimpleNamespace(
        subject=SUBJECT,
        session=SESSION,
        pipeline=PIPELINE,
        mean_timeseries={ATLAS: workspace.timeseries},
    )

    def _call() -> None:
        csc._process_seed(
            seed=seed,
            xcpd_out=xcpd_out,
            bold_path=workspace.bold,
            measures=["pearson"],
            atlases=[ATLAS],
            out_root=workspace.out_root,
            subject=SUBJECT,
            session=SESSION,
            pipeline=PIPELINE,
            bold_variant="denoisedSmoothed",
            tr=TR,
            force=True,
            t0=time.time(),
            bids_root=bids_root,
        )

    if caplog is None:
        _call()
    else:
        with caplog.at_level("INFO", logger=csc.__name__):
            _call()

    seed_dir = (
        workspace.out_root
        / PIPELINE
        / SUBJECT
        / SESSION
        / "seed"
        / csc._seed_output_id(seed)
    )
    meta_files = sorted(seed_dir.glob("*_meta.json"))
    assert meta_files, f"no meta.json written under {seed_dir}"
    return json.loads(meta_files[0].read_text(encoding="utf-8"))


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records]


# ---------------------------------------------------------------------------
# Candidate order
# ---------------------------------------------------------------------------


def test_candidates_start_at_the_explicit_bids_root(
    workspace: SimpleNamespace,
) -> None:
    candidates = csc._brain_mask_candidates(workspace.project)

    assert candidates[0] == workspace.project / "atlases" / csc.BRAIN_MASK_FILENAME
    assert candidates[1] == (
        workspace.fsl / "data" / "standard" / csc.BRAIN_MASK_FILENAME
    )


# ---------------------------------------------------------------------------
# The project mask wins, from an unrelated working directory
# ---------------------------------------------------------------------------


def test_project_mask_is_used_from_an_unrelated_cwd(
    workspace: SimpleNamespace,
) -> None:
    project_mask = _write_mask(
        workspace.project / "atlases" / csc.BRAIN_MASK_FILENAME, PROJECT_MASK_VOXELS
    )
    # A decoy mask also sits in the FSL tree, so a wrong candidate order would
    # be visible in the recorded voxel count.
    _write_mask(
        workspace.fsl / "data" / "standard" / csc.BRAIN_MASK_FILENAME,
        FSL_MASK_VOXELS,
    )

    meta = _run_seed(workspace, workspace.project)

    assert meta["brain_mask_path"] == str(project_mask)
    assert meta["n_brain_voxels"] == PROJECT_MASK_VOXELS
    # The decoy under the working directory was never consulted.
    assert meta["brain_mask_path"] != str(
        workspace.cwd / "atlases" / csc.BRAIN_MASK_FILENAME
    )
    assert meta["n_brain_voxels"] != CWD_DECOY_MASK_VOXELS


def test_a_mask_beside_the_process_is_never_used(
    workspace: SimpleNamespace,
) -> None:
    """The project root has no ``atlases/``; the CWD decoy must stay unused."""

    meta = _run_seed(workspace, workspace.project)

    assert meta["brain_mask_path"] is None
    assert meta["n_brain_voxels"] is None


# ---------------------------------------------------------------------------
# Documented fallbacks and warnings
# ---------------------------------------------------------------------------


def test_fsl_fallback_is_retained_when_the_project_mask_is_absent(
    workspace: SimpleNamespace,
) -> None:
    fsl_mask = _write_mask(
        workspace.fsl / "data" / "standard" / csc.BRAIN_MASK_FILENAME,
        FSL_MASK_VOXELS,
    )

    meta = _run_seed(workspace, workspace.project)

    assert meta["brain_mask_path"] == str(fsl_mask)
    assert meta["n_brain_voxels"] == FSL_MASK_VOXELS


def test_missing_project_mask_warns_before_the_fsl_fallback(
    workspace: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    """The fallback is legacy behaviour; the log must say the policy is unmet."""

    fsl_mask = _write_mask(
        workspace.fsl / "data" / "standard" / csc.BRAIN_MASK_FILENAME,
        FSL_MASK_VOXELS,
    )
    project_mask = workspace.project / "atlases" / csc.BRAIN_MASK_FILENAME

    meta = _run_seed(workspace, workspace.project, caplog=caplog)

    assert meta["brain_mask_path"] == str(fsl_mask)
    warnings = [
        message
        for message in _messages(caplog)
        if "Project dilated MNI mask not found" in message
    ]
    assert len(warnings) == 1, _messages(caplog)
    # The full path of the mask that is missing, not its basename.
    assert str(project_mask) in warnings[0]
    # The log must state that the fallback does not meet project policy.
    assert "does not meet project policy" in warnings[0]


def test_no_missing_project_mask_warning_when_the_project_mask_exists(
    workspace: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    _write_mask(
        workspace.project / "atlases" / csc.BRAIN_MASK_FILENAME, PROJECT_MASK_VOXELS
    )

    _run_seed(workspace, workspace.project, caplog=caplog)

    assert not any(
        "Project dilated MNI mask not found" in message
        for message in _messages(caplog)
    )


def test_mask_load_logs_the_full_path_not_the_basename(
    workspace: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    """Every candidate shares one filename, so the basename cannot identify it."""

    project_mask = _write_mask(
        workspace.project / "atlases" / csc.BRAIN_MASK_FILENAME, PROJECT_MASK_VOXELS
    )

    _run_seed(workspace, workspace.project, caplog=caplog)

    loaded = [
        message
        for message in _messages(caplog)
        if message.strip().startswith("Loading brain mask:")
    ]
    assert len(loaded) == 1, _messages(caplog)
    assert str(project_mask) in loaded[0]
    # A basename-only log would be identical for the project and FSL copies.
    assert loaded[0].strip() != f"Loading brain mask: {csc.BRAIN_MASK_FILENAME}"


def test_fsl_fallback_load_also_logs_its_full_path(
    workspace: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    fsl_mask = _write_mask(
        workspace.fsl / "data" / "standard" / csc.BRAIN_MASK_FILENAME,
        FSL_MASK_VOXELS,
    )

    _run_seed(workspace, workspace.project, caplog=caplog)

    loaded = [
        message
        for message in _messages(caplog)
        if message.strip().startswith("Loading brain mask:")
    ]
    assert len(loaded) == 1, _messages(caplog)
    assert str(fsl_mask) in loaded[0]


def test_without_any_mask_the_map_is_still_written_and_provenance_is_null(
    workspace: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING", logger=csc.__name__):
        meta = _run_seed(workspace, workspace.project)

    assert meta["brain_mask_path"] is None
    assert meta["n_brain_voxels"] is None
    assert meta["zmap_shape"] == list(BOLD_SHAPE)

    messages = _messages(caplog)
    assert any("No brain mask found" in message for message in messages), messages
    # The "nothing found" warning must name every path that was searched.
    not_found = next(m for m in messages if "No brain mask found" in m)
    assert str(workspace.project / "atlases" / csc.BRAIN_MASK_FILENAME) in not_found
    assert str(workspace.fsl / "data" / "standard" / csc.BRAIN_MASK_FILENAME) in not_found


def test_xcpd_outputs_exposes_no_bids_root_attribute() -> None:
    """The removed ``hasattr(xcpd_out, 'bids_root')`` probe could never succeed."""

    from utils.xcpd_outputs import XcpdOutputs

    assert "bids_root" not in XcpdOutputs.__dataclass_fields__


# ---------------------------------------------------------------------------
# Actual-mask provenance and policy compliance
# ---------------------------------------------------------------------------


def test_project_mask_records_the_actual_mask_and_compliance(
    workspace: SimpleNamespace,
) -> None:
    """Project-mask success is unchanged, and now says *which* mask was used."""

    project_mask = _write_mask(
        workspace.project / "atlases" / csc.BRAIN_MASK_FILENAME, PROJECT_MASK_VOXELS
    )

    meta = _run_seed(workspace, workspace.project)

    assert meta["brain_mask_path"] == str(project_mask)
    assert meta["brain_mask_source"] == bmp.SOURCE_PROJECT
    assert meta["brain_mask_policy_compliant"] is True

    prov = bmp.read_brain_mask_provenance(meta)
    assert prov.source == bmp.SOURCE_PROJECT
    assert prov.policy_compliant is True
    assert prov.label == bmp.COMPLIANT_LABEL
    assert prov.explicitly_recorded is True


def test_fsl_fallback_is_recorded_as_noncompliant(
    workspace: SimpleNamespace,
) -> None:
    """A fallback-masked map must never read back as policy-compliant."""

    fsl_mask = _write_mask(
        workspace.fsl / "data" / "standard" / csc.BRAIN_MASK_FILENAME,
        FSL_MASK_VOXELS,
    )

    meta = _run_seed(workspace, workspace.project)

    assert meta["brain_mask_path"] == str(fsl_mask)
    assert meta["brain_mask_source"] == bmp.SOURCE_FSL_FALLBACK
    assert meta["brain_mask_policy_compliant"] is False

    prov = bmp.read_brain_mask_provenance(meta)
    assert prov.source == bmp.SOURCE_FSL_FALLBACK
    assert prov.policy_compliant is False
    assert prov.label == bmp.NONCOMPLIANT_LABEL


def test_fallback_run_logs_a_noncompliant_warning(
    workspace: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    _write_mask(
        workspace.fsl / "data" / "standard" / csc.BRAIN_MASK_FILENAME,
        FSL_MASK_VOXELS,
    )

    _run_seed(workspace, workspace.project, caplog=caplog)

    assert any(
        "NONCOMPLIANT" in message for message in _messages(caplog)
    ), _messages(caplog)


def test_project_mask_run_logs_no_noncompliant_warning(
    workspace: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    _write_mask(
        workspace.project / "atlases" / csc.BRAIN_MASK_FILENAME, PROJECT_MASK_VOXELS
    )

    _run_seed(workspace, workspace.project, caplog=caplog)

    assert not any("NONCOMPLIANT" in message for message in _messages(caplog))


def test_unmasked_map_records_none_and_is_noncompliant(
    workspace: SimpleNamespace,
) -> None:
    meta = _run_seed(workspace, workspace.project)

    assert meta["brain_mask_path"] is None
    assert meta["brain_mask_source"] == bmp.SOURCE_NONE
    assert meta["brain_mask_policy_compliant"] is False

    prov = bmp.read_brain_mask_provenance(meta)
    assert prov.policy_compliant is False
    assert prov.label == bmp.NONCOMPLIANT_LABEL
