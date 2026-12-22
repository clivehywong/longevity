"""Opt-in, fail-closed documentation capture harness for the two functional guides.

This module is **not** collected by the normal Playwright lane: its filename does
not match ``test_*.py`` and every test additionally skips unless the explicit
opt-in environment variable is set::

    NEUCONN_FUNCTIONAL_DOC_CAPTURE=1

Run it explicitly. The default staging root is
``/tmp/opencode/functional-doc-capture``; override it with
``NEUCONN_FUNCTIONAL_DOC_CAPTURE_OUT`` if you need another location outside the
user home (absolute paths the app displays would otherwise leak an account
name)::

    NEUCONN_FUNCTIONAL_DOC_CAPTURE=1 \\
        python -m pytest tests/e2e/functional_doc_capture.py -q

What it does
------------
* Reuses the **pure** capture-safety helpers of
  ``tests/e2e/ingest_doc_capture.py`` by import — the identifier scan, the
  controlled-environment guard, the region measurement, the text-cut guard and
  the screenshot writer are the same code, so a second harness cannot drift into
  a weaker posture. Nothing in that module is modified.
* Stages one isolated synthetic project (a from-scratch BIDS tree, synthetic
  fMRIPrep / XCP-D / connectivity / custom-voxel outputs, controlled
  ``HOME``/``XDG_*`` roots, dynamic port, headless Chromium at 1920x1080).
* Captures tightly cropped element regions into two staging directories —
  ``functional-preprocessing/`` and ``functional-analysis/`` — and **never**
  writes into ``docs/``. Promoting a staged capture into
  ``docs/user/workflows/assets/<guide>/`` is a separate, deliberate, manual step.

What it never does
------------------
* It never clicks **Submit**, **Run**, **Approve**, **Cancel**, **Delete**,
  **Cleanup**, **Upload**, **Download** or the **FD approval** control. Success
  states that would need one of those are **staged on disk** and are recorded as
  ``staged`` provenance, never as a driven analysis.
* It never reads a real project, a real cluster, a real cohort or a quarantined
  test module.

Fail-closed properties
----------------------
* Nothing is written unless ``NEUCONN_PROJECTS_CONFIG``, ``HOME``/``XDG_*``,
  every registered project root and the output directory all resolve **inside**
  the staging root.
* Nothing is written unless the visible text, the control values and the
  identifying attributes inside the captured region pass the identifier scan:
  subject IDs and session IDs must be in the synthetic allowlist, and e-mail
  addresses, user-home paths, tokens, birth dates and hospital-style
  identifiers are rejected outright.
* The staging root is only cleaned when it carries the harness ownership
  marker; a non-empty operator directory is refused and left untouched.
* Screenshot errors are never swallowed: any capture failure propagates.
* Deliberate negative self-tests prove that an uncontrolled environment, an
  unexpected identifier, a cut text run and a foreign directory each abort
  **without writing**. They are pure — no server, no browser — so they live in
  the collected ``tests/test_functional_doc_capture_safety.py`` and run in the
  ordinary unit lane; this module keeps only the opt-in browser captures.

Known limitation: the identifier scan reads DOM text, control values and
identifying attributes. Streamlit dataframes are drawn on a canvas and therefore
contribute none of those, so any identifier inside a dataframe is covered by the
manual pixel review recorded in the capture manifest rather than by the
automatic scan.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Sequence

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "neuconn_app") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

# The pure capture-safety surface of the ingest harness, reused verbatim.
from tests.e2e.ingest_doc_capture import _settle as _ingest_settle  # noqa: E402,F401
from tests.e2e.ingest_doc_capture import (  # noqa: E402
    ALLOWED_SESSIONS,
    ALLOWED_SUBJECTS,
    LEFT_PADDING,
    MAX_BYTES_PER_IMAGE,
    MAX_TOTAL_BYTES,
    MAX_WIDTH,
    MIN_WIDTH,
    CaptureGuardError,
    CaptureLayoutError,
    CaptureSession,
    assert_controlled_environment,
    capture,
    prepare_staging as _prepare_staging,
    scan_region_text,
    _containers,
    _disable_animations,
    _half,
    _png_size,
    _region,
    _union_box,
)


def _start_functional_app(root: Path):
    """Start the isolated app on the shared safe lane.

    The server runs with a controlled ``HOME``, so a package that only exists in
    the *real* user site-packages directory would disappear and the pages that
    need it (the network heatmap, the nilearn viewer) would render their
    "not available" branch instead of the state the guide documents. The real
    user site directory is therefore passed through ``PYTHONPATH``; nothing else
    about the isolated environment changes.
    """

    import site

    from tests.e2e import conftest as cf

    env_overrides = {
        "NEUCONN_PROJECTS_CONFIG": str(root / "projects.yaml"),
        "NEUCONN_ACTIVE_PROJECT": "longevity",
    }
    user_site = site.getusersitepackages()
    if user_site and Path(user_site).is_dir():
        env_overrides["PYTHONPATH"] = user_site
    return cf.synthetic_streamlit_server(
        REPO_ROOT / "neuconn_app" / "app.py",
        root,
        log_name="functional_app",
        env_overrides=env_overrides,
        cwd=REPO_ROOT,
    )


# ---------------------------------------------------------------------------
# Opt-in gate, staging location and budgets
# ---------------------------------------------------------------------------

GATE_ENV = "NEUCONN_FUNCTIONAL_DOC_CAPTURE"
OUTPUT_ENV = "NEUCONN_FUNCTIONAL_DOC_CAPTURE_OUT"
DEFAULT_OUTPUT = Path("/tmp/opencode/functional-doc-capture")
#: Written into the staging root so a later run can tell that the directory
#: is harness-owned and may be cleaned.
OWNERSHIP_MARKER = "functional-doc-capture-staging.json"

PREPROCESSING_DIR = "functional-preprocessing"
ANALYSIS_DIR = "functional-analysis"

PROJECT_LABEL = "Longevity (synthetic demo)"
ANALYST_USER = "analyst1"
ANALYST_PASSWORD = "synthetic-analyst-password-123"

pytestmark = pytest.mark.skipif(
    os.environ.get(GATE_ENV) != "1",
    reason=(
        f"opt-in documentation capture; set {GATE_ENV}=1 and run "
        "tests/e2e/functional_doc_capture.py explicitly"
    ),
)


# ---------------------------------------------------------------------------
# Staging root
# ---------------------------------------------------------------------------


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _resolve_staging_root() -> Path:
    from tests.e2e.ingest_doc_capture import _resolve_staging_root as _ingest_resolve

    raw = os.environ.get(OUTPUT_ENV, "").strip()
    if not raw:
        root = DEFAULT_OUTPUT.resolve()
        forbidden = (
            REPO_ROOT,
            REPO_ROOT / "docs",
            REPO_ROOT / "bids",
            REPO_ROOT / "derivatives",
            REPO_ROOT / "dicom",
            REPO_ROOT / "loneliness",
            REPO_ROOT / "neuconn_app",
        )
        for candidate in forbidden:
            if root == candidate or _is_within(root, candidate):
                raise CaptureGuardError(
                    f"staging root {root} must not live inside {candidate}"
                )
        return root
    # A custom root is validated by the shared resolver, which refuses the repo
    # and any user-home directory.
    os.environ[OUTPUT_ENV] = raw
    return _ingest_resolve()


def prepare_staging(root: Path) -> None:
    """Create the staging root, refusing to delete a directory we do not own.

    The ownership marker is this module's own, so a directory created by the
    ingest harness is treated as foreign and left untouched.
    """

    if root.exists():
        if not root.is_dir():
            raise CaptureGuardError(f"staging root {root} is not a directory")
        marker = root / OWNERSHIP_MARKER
        children = [item for item in root.iterdir() if item.name != OWNERSHIP_MARKER]
        if children and not marker.is_file():
            raise CaptureGuardError(
                f"{root} is not empty and carries no {OWNERSHIP_MARKER} ownership "
                "marker; refusing to delete a directory this harness did not create"
            )
        for child in children:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    root.mkdir(parents=True, exist_ok=True)
    (root / OWNERSHIP_MARKER).write_text(
        json.dumps({"owner": "tests/e2e/functional_doc_capture.py"}, indent=2) + "\n",
        encoding="utf-8",
    )


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


_READY_JS = """
() => {
    if (document.querySelectorAll('[data-stale="true"]').length > 0) return false;
    const status = document.querySelector('[data-testid="stStatusWidget"]');
    if (status && /Running|Computing|Building/i.test(status.innerText || '')) {
        return false;
    }
    const images = Array.from(document.images || []);
    if (images.some((img) => !img.complete)) return false;
    return document.readyState === 'complete';
}
"""


def _settle(page: Any, timeout: float = 30_000) -> None:
    """Wait until Streamlit finished rendering.

    The shared ingest helper additionally waits for ``networkidle``. On these
    pages Streamlit keeps a long-lived connection open, so that wait can hang
    for the whole timeout; the DOM readiness checks below are the ones that
    actually decide whether a crop would show a half-rendered page.
    """

    if hasattr(page, "mouse"):
        page.mouse.move(2, 2)
        page.wait_for_timeout(200)
    page.wait_for_function(_READY_JS, timeout=timeout)
    page.wait_for_timeout(350)
    _disable_animations(page)


# ---------------------------------------------------------------------------
# Synthetic staging
# ---------------------------------------------------------------------------

SUBJECTS = ("sub-901", "sub-902", "sub-957")
SESSIONS = ("ses-01", "ses-02")

#: Which subjects own which sessions in the staged BIDS tree.
BIDS_SESSIONS = {
    "sub-901": ("ses-01", "ses-02"),
    "sub-902": ("ses-01", "ses-02"),
    "sub-957": ("ses-01",),
}

#: Which subjects have which XCP-D variant output. sub-957 / ses-02 is
#: deliberately absent so a coverage gap can be shown.
XCPD_OUTPUTS = {
    "fc": {
        ("sub-901", "ses-01"),
        ("sub-901", "ses-02"),
        ("sub-902", "ses-01"),
        ("sub-902", "ses-02"),
    },
    "fc_gsr": {("sub-901", "ses-01")},
    "ec": {("sub-901", "ses-01")},
}

#: fMRIPrep completion: 901 and 902 are complete, 957 is incomplete.
FMRIPREP_COMPLETE = ("sub-901", "sub-902")

PARCEL_LABELS = (
    "LH_Cont_Par_1",
    "LH_Cont_Par_2",
    "LH_Default_PFC_1",
    "RH_Vis_1",
    "RH_Vis_2",
    "RH_SomMot_1",
)


def _tiny_nifti(path: Path, value: float = 1.0, shape=(6, 6, 6)) -> None:
    import nibabel as nib
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.full(shape, value, dtype=np.float32)
    nib.save(nib.Nifti1Image(data, np.eye(4)), str(path))


def _confounds_tsv(path: Path, seed: int, n_volumes: int = 480) -> None:
    """A synthetic confounds table with a deterministic FD column."""

    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(seed)
    fd = np.clip(rng.normal(0.16, 0.06, size=n_volumes), 0.0, None)
    frame = pd.DataFrame(
        {
            "framewise_displacement": fd,
            "trans_x": rng.normal(0, 0.1, size=n_volumes),
            "trans_y": rng.normal(0, 0.1, size=n_volumes),
            "trans_z": rng.normal(0, 0.1, size=n_volumes),
            "a_comp_cor_00": rng.normal(0, 1, size=n_volumes),
        }
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, sep="\t", index=False)


def _stage_project(staging: Path) -> dict[str, Any]:
    """Build the whole synthetic project: BIDS, derivatives, state and registry."""

    from utils.auth import create_user
    from utils.projects import auth_settings

    root = staging / "project"
    bids = root / "bids"
    derivatives = root / "derivatives"
    preprocessing = derivatives / "preprocessing"
    fmriprep = preprocessing / "fmriprep"
    xcpd = preprocessing / "xcpd"
    connectivity = derivatives / "connectivity"
    qc = derivatives / "qc"

    for directory in (bids, derivatives, preprocessing, fmriprep, xcpd, connectivity, qc):
        directory.mkdir(parents=True, exist_ok=True)
    (root / "dicom").mkdir(parents=True, exist_ok=True)

    # --- BIDS ------------------------------------------------------------
    _write_json(
        bids / "dataset_description.json",
        {
            "Name": "Longevity synthetic demo",
            "BIDSVersion": "1.9.0",
            "DatasetType": "raw",
        },
    )
    _write_text(
        bids / "participants.tsv",
        "participant_id\tgroup\tage\tsex\n"
        "sub-901\tControl\t68\tF\n"
        "sub-902\tWalking\t71\tM\n"
        "sub-957\tControl\t65\tF\n",
    )
    for subject, sessions in BIDS_SESSIONS.items():
        for session in sessions:
            func = bids / subject / session / "func"
            anat = bids / subject / session / "anat"
            func.mkdir(parents=True, exist_ok=True)
            anat.mkdir(parents=True, exist_ok=True)
            _tiny_nifti(
                anat / f"{subject}_{session}_run-01_T1w.nii.gz", shape=(4, 4, 4)
            )
            _write_text(
                func / f"{subject}_{session}_task-rest_bold.nii.gz",
                "synthetic placeholder",
            )

    # --- atlases (synthetic, tiny, inside the staging root) ---------------
    atlases = root / "atlases"
    _tiny_nifti(atlases / "MNI152_T1_2mm_brain_mask_dil.nii.gz", shape=(8, 8, 8))
    dseg_dir = atlases / "xcpd_project_atlases" / "tpl-MNI152NLin2009cAsym"
    dseg_dir.mkdir(parents=True, exist_ok=True)
    _tiny_nifti(
        dseg_dir / "tpl-MNI152NLin2009cAsym_atlas-4S256Parcels_dseg.nii.gz",
        shape=(8, 8, 8),
    )
    _write_text(
        dseg_dir / "tpl-MNI152NLin2009cAsym_atlas-4S256Parcels_dseg.tsv",
        "index\tname\n" + "".join(f"{i + 1}\t{label}\n" for i, label in enumerate(PARCEL_LABELS)),
    )

    # --- fMRIPrep --------------------------------------------------------
    _write_json(
        fmriprep / "dataset_description.json",
        {
            "Name": "fMRIPrep synthetic demo",
            "BIDSVersion": "1.9.0",
            "DatasetType": "derivative",
            "GeneratedBy": [{"Name": "fMRIPrep", "Version": "synthetic"}],
        },
    )
    for subject in SUBJECTS:
        subject_dir = fmriprep / subject
        subject_dir.mkdir(parents=True, exist_ok=True)
        if subject in FMRIPREP_COMPLETE:
            _write_text(
                fmriprep / f"{subject}.html",
                "<html><body><h1>Synthetic fMRIPrep report</h1>"
                f"<p>Participant {subject}. Synthetic demo data.</p></body></html>",
            )
        for index, session in enumerate(BIDS_SESSIONS[subject]):
            func = subject_dir / session / "func"
            anat = subject_dir / session / "anat"
            func.mkdir(parents=True, exist_ok=True)
            anat.mkdir(parents=True, exist_ok=True)
            if subject not in FMRIPREP_COMPLETE:
                # An incomplete subject: the directory exists, but there is no
                # confounds file and no root-level report, so the dashboard
                # must show it as in progress rather than completed.
                continue
            _confounds_tsv(
                func / f"{subject}_{session}_task-rest_desc-confounds_timeseries.tsv",
                seed=index + (1 if subject == "sub-901" else 2),
            )
            _tiny_nifti(
                anat
                / f"{subject}_{session}_space-MNI152NLin6Asym_desc-brain_mask.nii.gz",
                shape=(4, 4, 4),
            )

    # --- XCP-D -----------------------------------------------------------
    for pipeline, pairs in XCPD_OUTPUTS.items():
        for subject, session in sorted(pairs):
            ses_dir = xcpd / pipeline / subject / session
            func = ses_dir / "func"
            figures = ses_dir / "figures"
            func.mkdir(parents=True, exist_ok=True)
            figures.mkdir(parents=True, exist_ok=True)
            prefix = f"{subject}_{session}_task-rest"
            _write_text(ses_dir / "status", "completed\n")
            _tiny_nifti(
                func / f"{prefix}_space-MNI152NLin6Asym_res-2_stat-alff_boldmap.nii.gz",
                shape=(4, 4, 4),
            )
            _tiny_nifti(
                func / f"{prefix}_space-MNI152NLin6Asym_res-2_stat-reho_boldmap.nii.gz",
                shape=(4, 4, 4),
            )
            _tiny_nifti(
                func
                / f"{prefix}_space-MNI152NLin6Asym_res-2_desc-denoisedSmoothed_bold.nii.gz",
                shape=(4, 4, 4),
            )
            _write_text(func / f"{prefix}_motion.tsv", "framewise_displacement\n0.1\n")
            _write_text(
                func
                / f"{prefix}_space-MNI152NLin6Asym_atlas-4S256Parcels_stat-mean_timeseries.tsv",
                "\t".join(PARCEL_LABELS) + "\n" + "\t".join(["0.1"] * len(PARCEL_LABELS)) + "\n",
            )
            _write_text(
                func
                / f"{prefix}_space-MNI152NLin6Asym_atlas-4S256Parcels_stat-pearsoncorrelation_relmat.tsv",
                "\t".join(PARCEL_LABELS)
                + "\n"
                + "\n".join(
                    "\t".join("1.0" if i == j else "0.20" for j in range(len(PARCEL_LABELS)))
                    for i in range(len(PARCEL_LABELS))
                )
                + "\n",
            )
            _write_text(
                func / f"{prefix}_desc-about_bold.html",
                "<html><body><h1>Synthetic XCP-D executive summary</h1></body></html>",
            )
            _write_text(
                figures / f"{prefix}_desc-qc_bold.svg",
                "<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'></svg>",
            )

    # --- FD inspection (staged, never generated by the page) --------------
    fd_dir = qc / "fd_inspection"
    fd_dir.mkdir(parents=True, exist_ok=True)

    # --- connectivity outputs ---------------------------------------------
    seed_id = "atlas-4S256Parcels_parcel-LH_Cont_Par_1"
    seed_dir = connectivity / "fc" / "sub-901" / "ses-01" / "seed" / seed_id
    _tiny_nifti(
        seed_dir
        / "sub-901_ses-01_task-rest_atlas-4S256Parcels_measure-pearson_seed-to-voxel_zmap.nii.gz",
        shape=(4, 4, 4),
    )
    _write_text(
        seed_dir
        / "sub-901_ses-01_task-rest_atlas-4S256Parcels_measure-pearson_seed-to-parcel.tsv",
        "\t".join(PARCEL_LABELS) + "\n" + "\t".join(["0.3"] * len(PARCEL_LABELS)) + "\n",
    )
    _write_json(
        seed_dir / "sub-901_ses-01_task-rest_measure-pearson_meta.json",
        {
            "subject": "sub-901",
            "session": "ses-01",
            "pipeline": "fc",
            "seed": "atlas-4S256Parcels:LH_Cont_Par_1",
            "measure": "pearson",
            "mask_used": str(atlases / "MNI152_T1_2mm_brain_mask_dil.nii.gz"),
        },
    )

    # The viewer and the network script agree on this layout: a ``Node`` index
    # column, then one column per parcel, and a ``relmat-z`` suffix for the
    # Fisher-z transformed correlation measures.
    network_dir = (
        connectivity / "fc" / "sub-901" / "ses-01" / "network" / "atlas-4S256Parcels"
    )
    _write_text(
        network_dir / "sub-901_ses-01_atlas-4S256Parcels_measure-pearson_relmat-z.tsv",
        "Node\t" + "\t".join(PARCEL_LABELS)
        + "\n"
        + "\n".join(
            str(i)
            + "\t"
            + "\t".join("0.85" if i == j else "0.25" for j in range(len(PARCEL_LABELS)))
            for i in range(len(PARCEL_LABELS))
        )
        + "\n",
    )

    # --- group outputs ----------------------------------------------------
    group_alff = (
        connectivity / "fc" / "group" / "alff" / "2x2_mixed" / "randomise_outputs"
    )
    _tiny_nifti(group_alff / "randomise_tstat1.nii.gz", value=3.4)
    _tiny_nifti(group_alff / "randomise_tfce_corrp_tstat1.nii.gz", value=0.99)
    _write_json(
        group_alff / "stats_summary.json",
        {
            "method": "tfce",
            "n_permutations": 5000,
            "contrast": "Group x Time interaction",
        },
    )

    group_matrix = connectivity / "fc" / "group" / "matrix" / "network"
    _write_json(
        group_matrix / "run_metadata.json",
        {
            "kind": "network",
            "atlas": "4S256Parcels",
            "measure": "pearson",
            "contrast": "ses-02_minus_ses-01",
            "method": "tfnbs",
            "n_permutations": 5000,
        },
    )
    _write_text(
        group_matrix / "sub-901_ses-02_minus_ses-01_tfnbs_edges.tsv",
        "edge\tt\tp_fdr\n0-1\t3.2\t0.02\n",
    )

    # --- a staged custom voxel run (read-only panel) -----------------------
    run_dir = connectivity / "custom_voxel" / "synthetic_demo_run"
    _write_json(
        run_dir / "status.json",
        {
            "run_layout_version": "group-voxel-run/1",
            "model_hash": "0" * 64,
            "n_valid": 96,
            "n_invalid": 8,
        },
    )
    _write_json(
        run_dir / "validation.json",
        {
            "run_layout_version": "group-voxel-run/1",
            "estimator": "mixedlm",
            "response_unit": "subject_session",
            "calibration_status": "NOT CALIBRATED",
            "n_voxels": 104,
            "n_valid_voxels": 96,
            "n_excluded_voxels": 8,
            "exclusion_fraction": 0.0769,
            "failure_counts": {"nonfinite": 8},
            "cohort_counts": {"Control": 2, "Walking": 1},
            "engine_metadata": {
                "statistic": "wald_ratio_df_corrected",
                "statistic_scope": "between-within approximate df",
                "retained_asymptotic_statistic": "wald_ratio_asymptotic",
                "retained_asymptotic_scope": "retained, never handed to inference",
                "approximation_labels": ["between-within approximate df"],
                "n_subjects": 3,
                "n_subjects_by_group": {"Control": 2, "Walking": 1},
                "rows_per_subject": 2,
                "random_effects": "subject intercept",
            },
            "residual_df_policy": {
                "residual_df": 4,
                "df_rule": "between-within approximation",
            },
            "model_output_dirs": ["model_outputs/group_x_session"],
        },
    )
    contrast_dir = run_dir / "model_outputs" / "group_x_session"
    _write_json(
        contrast_dir / "contrast_metadata.json",
        {
            "statistic_name": "wald_ratio_df_corrected",
            "statistic_scope": "between-within approximate df",
            "corrected_statistic_name": "wald_ratio_df_corrected",
            "z_map_statistic": "wald_ratio_df_corrected",
            "z_map_is": "the statistic that reached inference",
            "df": 4,
            "df_class": "between-within approximate",
            "df_rule": "between-within approximation",
            "small_df_warning": "approximate df; not validated on a real cohort",
            "z_asymptotic_retained": True,
            "n_valid": 96,
            "n_invalid": 8,
            "interpretation": "exploratory only",
            "estimator": "mixedlm",
            "residual_df": 4,
            "ptfce_compatible": False,
        },
    )
    _write_json(
        contrast_dir / "inference_metadata.json",
        {
            "method": "none",
            "alpha": 0.05,
            "scope": "exploratory, uncorrected",
            "calibration_status": "NOT CALIBRATED",
        },
    )
    _write_text(contrast_dir / "zmap.nii.gz", "synthetic placeholder")

    # --- pipeline state (staged, never approved through the UI) -----------
    _write_json(
        root / ".neuconn" / "xcpd_pipeline_state.json",
        {
            "steps": {
                "fmriprep": {"status": "completed", "summary": "synthetic demo"},
                "fd_inspection": {"status": "completed", "summary": "5 rows"},
                "fd_gate": {"status": "not_started", "summary": ""},
                "xcpd_fc": {"status": "not_started", "summary": ""},
                "xcpd_fc_gsr": {"status": "not_started", "summary": ""},
                "xcpd_ec": {"status": "not_started", "summary": ""},
                "post_xcpd_qc": {"status": "not_started", "summary": ""},
                "qc_gate": {"status": "not_started", "summary": ""},
                "subject_level": {"status": "not_started", "summary": ""},
                "group_level": {"status": "not_started", "summary": ""},
            },
            "approvals": {
                "fd_gate": {"approved": False, "approved_at": None},
                "qc_gate": {"approved": False, "approved_at": None},
            },
            "thresholds": {},
            "runs": {},
            "log": [],
        },
    )

    # --- config + registry -------------------------------------------------
    config_path = staging / "project_config.yaml"
    config_path.write_text(
        f"""project_root: "{root}"
project:
  name: "Longevity (synthetic demo)"
paths:
  project_root: "{root}"
  bids_dir: "{bids}"
  derivatives_dir: "{derivatives}"
  preprocessing_dir: "{preprocessing}"
  fmriprep_dir: "{fmriprep}"
  legacy_fmriprep_dir: "{root}/fmriprep"
  xcpd_dir: "{xcpd}"
  xcpd_fc_dir: "{xcpd}/fc"
  xcpd_fc_gsr_dir: "{xcpd}/fc_gsr"
  xcpd_ec_dir: "{xcpd}/ec"
  qc_dir: "{qc}"
  fd_inspection_dir: "{fd_dir}"
  excluded_dir: "{root}/bids_excluded"
  atlases_dir: "{atlases}"
  atlas_resources_dir: "{REPO_ROOT}/neuconn_app/resources"
  roi_config_path: "{REPO_ROOT}/neuconn_app/roi_config.json"
  atlas_label_file: "{REPO_ROOT}/neuconn_app/resources/Schaefer2018_200Parcels_7Networks_order_Tian_Subcortex_S2_label.txt"
connectivity:
  local_measures:
    tr: 0.8
hpc:
  enabled: false
  host: "hpc-synthetic.invalid"
  user: "synthetic-user"
  port: 2222
  ssh_key: null
  remote_paths:
    base: "/srv/synthetic/project"
    bids: "${{base}}/bids"
    fmriprep: "${{base}}/derivatives/preprocessing/fmriprep"
    xcpd_fc: "${{base}}/derivatives/preprocessing/xcpd/fc"
    xcpd_fc_gsr: "${{base}}/derivatives/preprocessing/xcpd/fc_gsr"
    xcpd_ec: "${{base}}/derivatives/preprocessing/xcpd/ec"
    work: "${{base}}/work"
  singularity_images:
    fmriprep: "/srv/synthetic/images/fmriprep.sif"
    xcp_d: "/srv/synthetic/images/xcp-d.sif"
    freesurfer_license: "/srv/synthetic/license.txt"
  transfer:
    modalities: ["anat", "fmap", "func"]
    cleanup_after_download: true
  slurm:
    partition: "shared_cpu"
    default_cpus: 8
    default_memory: "32GB"
    default_time: "24:00:00"
    max_concurrent_jobs: 4
    batch_size: 4
external_tools:
  dcm2niix: "{staging}/tools/bin/dcm2niix"
  fsl_dir: "{staging}/tools/fsl"
subject_exclusion:
  mean_fd_threshold: 0.5
  min_scan_time: 240
""",
        encoding="utf-8",
    )

    tools = staging / "tools"
    (tools / "bin").mkdir(parents=True, exist_ok=True)
    (tools / "fsl").mkdir(parents=True, exist_ok=True)
    fake = tools / "bin" / "dcm2niix"
    fake.write_text(
        "#!/bin/sh\necho 'fake dcm2niix: not a real converter' >&2\nexit 97\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)

    registry = staging / "projects.yaml"
    rules = staging / "ingest_rules_longevity.yaml"
    rules.write_text(
        (REPO_ROOT / "neuconn_app/config/ingest_rules_longevity.yaml").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    registry.write_text(
        f"""projects:
  longevity:
    label: "{PROJECT_LABEL}"
    root: "{root}"
    config: "{config_path}"
    bids_dir: "{bids}"
    dicom_dir: "{root}/dicom"
    ingest_dir: "{root}/.neuconn/ingest"
    archive_dir: "{root}/.neuconn/dicom_archive"
    rules: "{rules}"
    roles: ["admin", "ra_longevity"]
    expected_sessions: ["ses-01", "ses-02"]
auth:
  users_file: "{root}/.neuconn/auth/users.yaml"
  session_hours: 8
  max_failed_attempts: 5
  lockout_minutes: 15
  min_password_length: 10
""",
        encoding="utf-8",
    )

    os.environ["NEUCONN_PROJECTS_CONFIG"] = str(registry)
    os.environ["NEUCONN_ACTIVE_PROJECT"] = "longevity"
    auth = auth_settings()
    create_user(auth, ANALYST_USER, ANALYST_PASSWORD, role="analyst", projects=["longevity"])

    return {
        "root": root,
        "bids": bids,
        "derivatives": derivatives,
        "fmriprep": fmriprep,
        "xcpd": xcpd,
        "connectivity": connectivity,
        "qc": qc,
        "fd_dir": fd_dir,
        "atlases": atlases,
        "registry": registry,
        "config": config_path,
        "run_dir": run_dir,
        "state_path": root / ".neuconn" / "xcpd_pipeline_state.json",
    }


def _stage_fd_summary(staged: dict[str, Any]) -> None:
    """Write the FD summary table and its three plots (staged, not generated)."""

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import pandas as pd

    fd_dir = staged["fd_dir"]
    rows = []
    for index, path in enumerate(
        sorted(staged["fmriprep"].glob("sub-*/ses-*/func/*_desc-confounds_timeseries.tsv"))
    ):
        confounds = pd.read_csv(path, sep="\t")
        fd = confounds["framewise_displacement"].fillna(0.0)
        subject = next(p for p in path.parts if p.startswith("sub-"))
        session = next(p for p in path.parts if p.startswith("ses-"))
        rows.append(
            {
                "subject_id": subject,
                "session": session,
                "mean_fd": float(fd.mean()),
                "median_fd": float(fd.median()),
                "peak_fd": float(fd.max()),
                "pct_vols_gt_0.3": float((fd > 0.3).mean() * 100),
                "pct_vols_gt_0.5": float((fd > 0.5).mean() * 100),
                "pct_vols_gt_0.8": float((fd > 0.8).mean() * 100),
                "pct_vols_gt_1.5": float((fd > 1.5).mean() * 100),
                "total_volumes": int(fd.shape[0]),
                "tr": 0.8,
                "est_remaining_60s": float((fd <= 0.3).sum() * 0.8),
                "est_remaining_100s": float((fd <= 0.5).sum() * 0.8),
                "confounds_file": str(path),
            }
        )
    summary = pd.DataFrame(rows).sort_values(["subject_id", "session"])
    fd_dir.mkdir(parents=True, exist_ok=True)
    summary.to_csv(fd_dir / "fd_summary.csv", index=False)

    fig, ax = plt.subplots(figsize=(6, 3.2))
    ax.hist(summary["mean_fd"], bins=10, color="#4c72b0")
    for threshold, colour in ((0.3, "green"), (0.5, "orange"), (0.8, "red")):
        ax.axvline(threshold, color=colour, linestyle="--", linewidth=2)
    ax.set_title("Mean FD distribution (synthetic demo)")
    ax.set_xlabel("Mean FD (mm)")
    fig.tight_layout()
    fig.savefig(fd_dir / "fd_group_histogram.png", dpi=110)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(5, 3.0))
    for session in sorted(summary["session"].unique()):
        values = summary.loc[summary["session"] == session, "mean_fd"]
        ax.boxplot(values, positions=[int(session.split("-")[1])], widths=0.4)
    ax.set_title("Mean FD by session (synthetic demo)")
    fig.tight_layout()
    fig.savefig(fd_dir / "fd_boxplot_by_session.png", dpi=110)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(6, 3.0))
    for _, row in summary.iterrows():
        confounds = pd.read_csv(row["confounds_file"], sep="\t")
        ax.plot(
            confounds["framewise_displacement"].to_numpy(),
            linewidth=0.6,
            alpha=0.7,
        )
    ax.set_title("FD time series (synthetic demo)")
    fig.tight_layout()
    fig.savefig(fd_dir / "fd_timeseries_all_subjects.png", dpi=110)
    plt.close(fig)


def _set_gate(staged: dict[str, Any], gate: str, approved: bool) -> None:
    """Stage a gate approval on disk. The UI control is never clicked."""

    state = json.loads(staged["state_path"].read_text(encoding="utf-8"))
    if gate == "fd_gate" and approved:
        # The FD gate is now verified against the configured values, so the
        # staged record must be a real approval of exactly those values.
        from utils.config import load_config_document
        from utils.xcpd_approval import (
            build_approval_record,
            current_fd_gate_payload,
        )

        document = load_config_document(staged["config"])
        state["approvals"][gate] = build_approval_record(
            approved_by="synthetic-analyst",
            approved_role="analyst",
            project_id="longevity",
            payload=current_fd_gate_payload(document.hydrated),
            config_path=staged["config"],
            config_sha256_before=document.sha256,
            config_sha256_after=document.sha256,
        )
    else:
        state["approvals"][gate] = {
            "approved": approved,
            "approved_at": "2026-01-01T00:00:00" if approved else None,
        }
    step = {"fd_gate": "fd_gate", "qc_gate": "qc_gate"}[gate]
    state["steps"][step] = {
        "status": "completed" if approved else "not_started",
        "summary": "staged synthetic demo approval" if approved else "",
    }
    staged["state_path"].write_text(
        json.dumps(state, indent=2, sort_keys=True), encoding="utf-8"
    )


def _enable_hpc(staged: dict[str, Any]) -> None:
    """Turn HPC on in the staged project config (a Settings change, not a click)."""

    text = staged["config"].read_text(encoding="utf-8")
    if "hpc:\n  enabled: false" not in text:
        return
    staged["config"].write_text(
        text.replace("hpc:\n  enabled: false", "hpc:\n  enabled: true"),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def staging_root() -> Path:
    root = _resolve_staging_root()
    prepare_staging(root)
    return root


@pytest.fixture(scope="session")
def staged(staging_root: Path) -> dict[str, Any]:
    return _stage_project(staging_root)


@pytest.fixture(scope="session")
def preprocessing_session(staging_root: Path) -> CaptureSession:
    output_dir = staging_root / "captures" / PREPROCESSING_DIR
    output_dir.mkdir(parents=True, exist_ok=True)
    return CaptureSession(
        staging_root=staging_root,
        output_dir=output_dir,
        report_path=staging_root / f"capture-report-{PREPROCESSING_DIR}.json",
    )


@pytest.fixture(scope="session")
def analysis_session(staging_root: Path) -> CaptureSession:
    output_dir = staging_root / "captures" / ANALYSIS_DIR
    output_dir.mkdir(parents=True, exist_ok=True)
    return CaptureSession(
        staging_root=staging_root,
        output_dir=output_dir,
        report_path=staging_root / f"capture-report-{ANALYSIS_DIR}.json",
    )


@pytest.fixture(scope="session")
def app_server(staging_root: Path, staged: dict[str, Any]):
    with _start_functional_app(staging_root) as base_url:
        yield base_url


@pytest.fixture(scope="session")
def server_env(staging_root: Path) -> dict[str, str]:
    from tests.e2e import conftest as cf

    return cf.isolated_env(staging_root)


def _registry(staging_root: Path) -> Path:
    return staging_root / "projects.yaml"


# ---------------------------------------------------------------------------
# Page interaction helpers
# ---------------------------------------------------------------------------


def _sign_in(page: Any, base_url: str) -> None:
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=PROJECT_LABEL).click()
    page.locator('input[type="text"]').first.fill(ANALYST_USER)
    page.locator('input[type="password"]').first.fill(ANALYST_PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.locator('[data-testid="stSidebar"]').get_by_text(
        "Select Category", exact=False
    ).wait_for(timeout=30_000)
    _apply_capture_layout(page)
    _settle(page)


def _sidebar(page: Any):
    return page.locator('[data-testid="stSidebar"]')


def _open_fmri(page: Any, stage: str, tool: str) -> None:
    """Navigate to one fMRI Analysis page through the real sidebar."""

    sidebar = _sidebar(page)
    sidebar.get_by_text("🧠 fMRI Analysis", exact=True).click()
    _settle(page)
    sidebar.get_by_text(stage, exact=True).click()
    _settle(page)
    select = sidebar.locator('[data-testid="stSelectbox"]').last
    select.click()
    page.get_by_role("option", name=tool, exact=True).click()
    _settle(page)


def _main(page: Any):
    return page.locator(
        '[data-testid="stMainBlockContainer"] [data-testid="stElementContainer"]'
    )


def _region_main(page: Any, first_text: str, last_text: str) -> list[Any]:
    containers = _main(page)
    start = end = None
    count = containers.count()
    for index in range(count):
        text = containers.nth(index).inner_text()
        if start is None and first_text in text:
            start = index
        if start is not None and last_text in text:
            end = index
            break
    if start is None or end is None:
        raise CaptureLayoutError(
            f"could not locate the region between {first_text!r} and {last_text!r}"
        )
    return [containers.nth(index) for index in range(start, end + 1)]


#: The narrowest desktop content column the generated guide is read in.
NARROW_REVIEW_WIDTH = 672
#: The normal desktop content column.
TARGET_PRESENTATION_WIDTH = 900

#: Right edge of everything that actually carries pixels inside a box: visible
#: text, and images, canvases and inline SVG. The shared text-only scan cannot
#: see a Streamlit canvas dataframe, so a crop fitted to text alone would cut
#: the table; this measurement is what makes a fitted crop safe.
_CONTENT_RIGHT_JS = """
(args) => {
  const {x, y, width, height} = args;
  let maxRight = 0;
  const visible = (el) => el.checkVisibility
    ? el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})
    : true;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const value = node.nodeValue;
    if (!value || !value.trim()) continue;
    const host = node.parentElement;
    if (!host || !visible(host)) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    for (const rect of range.getClientRects()) {
      if (rect.width === 0 || rect.height === 0) continue;
      if (rect.right > x && rect.left < x + width &&
          rect.bottom > y && rect.top < y + height) {
        if (rect.right > maxRight) maxRight = rect.right;
      }
    }
  }
  for (const el of document.querySelectorAll('img, canvas, svg, video')) {
    if (!visible(el)) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) continue;
    if (rect.right > x && rect.left < x + width &&
        rect.bottom > y && rect.top < y + height) {
      if (rect.right > maxRight) maxRight = rect.right;
    }
  }
  return {maxRight: maxRight};
}
"""


#: The app is configured with ``layout="wide"``, so on a 1920x1080 viewport the
#: main column is about 1500px wide. A capture of that width is scaled to 45% in
#: the guide's 672px column, which makes 13px UI text about 6px. The harness
#: therefore constrains the main content column to the guide's own presentation
#: width before it measures anything: the page re-wraps at that width, exactly as
#: it does for a reader on a narrower screen, and the text in the screenshot is
#: the size the reader actually sees. The viewport itself stays 1920x1080.
CAPTURE_LAYOUT_WIDTH = 900

_LAYOUT_STYLE_ID = "functional-capture-layout"


def _apply_capture_layout(page: Any, width: int = CAPTURE_LAYOUT_WIDTH) -> None:
    """Constrain the main content column to the guide's presentation width.

    Idempotent: Streamlit reruns do not reload the document, so the style tag is
    added once per page load and re-added after a navigation.
    """

    page.evaluate(
        """([id, width]) => {
            const rule =
                '[data-testid="stMainBlockContainer"]{max-width:' + width + 'px;}';
            const existing = document.getElementById(id);
            if (existing) { existing.textContent = rule; return; }
            const style = document.createElement('style');
            style.id = id;
            style.textContent = rule;
            document.head.appendChild(style);
        }""",
        [_LAYOUT_STYLE_ID, int(width)],
    )


#: Geometry of two marker strings inside a code block. The markers are located
#: in the concatenated text of the block and turned into a Range, so a marker
#: that the syntax highlighter splits across several spans still resolves.
_CODE_MARKERS_JS = """
(el, markers) => {
  const target = el.querySelector('code') || el;
  const walker = document.createTreeWalker(target, NodeFilter.SHOW_TEXT);
  const nodes = [];
  let full = '';
  while (walker.nextNode()) {
    const node = walker.currentNode;
    nodes.push({node: node, start: full.length});
    full += node.nodeValue;
  }
  const out = {};
  for (const [key, marker] of Object.entries(markers)) {
    const index = full.indexOf(marker);
    if (index < 0) continue;
    const last = index + marker.length;
    let startNode = null, startOffset = 0, endNode = null, endOffset = 0;
    for (const entry of nodes) {
      const length = entry.node.nodeValue.length;
      if (!startNode && index >= entry.start && index < entry.start + length) {
        startNode = entry.node;
        startOffset = index - entry.start;
      }
      if (last > entry.start && last <= entry.start + length) {
        endNode = entry.node;
        endOffset = last - entry.start;
        break;
      }
    }
    if (!startNode || !endNode) continue;
    const range = document.createRange();
    range.setStart(startNode, startOffset);
    range.setEnd(endNode, endOffset);
    const rect = range.getBoundingClientRect();
    if (rect.height > 0) {
      out[key] = {top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right};
    }
  }
  return out;
}
"""


#: Shift the app's content *down* by ``shift`` pixels, so a region that is above
#: the viewport comes into view. Increasing ``scrollTop`` moves content up, so
#: the sign is inverted here on purpose.
_SCROLL_BY_JS = """
(shift) => {
  let node = document.querySelector('[data-testid="stMainBlockContainer"]');
  while (node && node !== document.body) {
    if (node.scrollHeight > node.clientHeight + 1) {
      node.scrollTop -= shift;
      return true;
    }
    node = node.parentElement;
  }
  window.scrollBy(0, -shift);
  return false;
}
"""


def _scroll_code_slice(page: Any, code: Any, start_marker: str, end_marker: str) -> None:
    """Bring a code slice fully into the viewport before it is measured.

    ``capture`` scrolls its locators into view, which for a very tall code block
    moves the *block* into view rather than the slice. Scrolling the slice here
    first means both of the measurements ``capture`` takes agree.
    """

    geometry = code.evaluate(
        _CODE_MARKERS_JS, {"start": start_marker, "end": end_marker}
    )
    if "start" not in geometry or "end" not in geometry:
        raise CaptureLayoutError(
            f"could not locate the code rows {start_marker!r} .. {end_marker!r}"
        )
    top = float(geometry["start"]["top"])
    bottom = float(geometry["end"]["bottom"])
    viewport = page.viewport_size or {"width": 1920, "height": 1080}
    upper = 96
    lower = viewport["height"] - 24
    if top < upper or bottom > lower:
        delta = (upper - top) if top < upper else (lower - bottom)
        page.evaluate(_SCROLL_BY_JS, delta)
        page.wait_for_timeout(250)


def _code_rows_box(
    page: Any,
    code: Any,
    start_marker: str,
    end_marker: str,
    *,
    limit: int = TARGET_PRESENTATION_WIDTH,
    pad: int = 24,
):
    """A ``box_override`` covering only the code rows between two markers.

    A generated SLURM script contains lines far wider than the presentation
    column, and a horizontal crop would cut them. Selecting a run of short rows
    keeps every line whole at native size. The row geometry is measured from the
    rendered text, and the helper fails closed when a marker cannot be located.
    """

    def compute() -> dict[str, float]:
        box = _union_box([code])
        markers = {"start": start_marker, "end": end_marker}
        geometry = code.evaluate(_CODE_MARKERS_JS, markers)
        if "start" not in geometry or "end" not in geometry:
            raise CaptureLayoutError(
                f"could not locate the code rows {start_marker!r} .. "
                f"{end_marker!r}; refusing to guess the row geometry"
            )
        top = float(geometry["start"]["top"])
        bottom = float(geometry["end"]["bottom"])
        # ``capture`` scrolls its locators into view before it measures, which
        # for a very tall code block moves the block rather than the slice.
        # Bring the slice itself into view here, then re-measure, so both of the
        # measurements ``capture`` takes agree.
        viewport = page.viewport_size or {"width": 1920, "height": 1080}
        upper = 96
        lower = viewport["height"] - 24
        if top < upper or bottom > lower:
            delta = (upper - top) if top < upper else (lower - bottom)
            page.evaluate(_SCROLL_BY_JS, delta)
            page.wait_for_timeout(250)
            geometry = code.evaluate(_CODE_MARKERS_JS, markers)
            if "start" not in geometry or "end" not in geometry:
                raise CaptureLayoutError(
                    "the code rows moved while the slice was scrolled into view"
                )
            top = float(geometry["start"]["top"])
            bottom = float(geometry["end"]["bottom"])
        sub = {
            "x": box["x"],
            "y": top,
            "width": box["width"],
            "height": max(bottom - top, 1.0),
        }
        measured = page.evaluate(_CONTENT_RIGHT_JS, sub)
        right = float(measured.get("maxRight") or 0.0)
        natural = sub["x"] + sub["width"]
        if right <= 0:
            right = natural
        width = min(float(limit), max(right - sub["x"] + pad, float(MIN_WIDTH)))
        return {**sub, "width": min(width, sub["width"])}

    return compute


def _fit_box(
    page: Any,
    locators: Sequence[Any],
    *,
    limit: int = TARGET_PRESENTATION_WIDTH,
    pad: int = 24,
):
    """A ``box_override`` narrowed to the right edge of the visible content.

    The app uses a wide layout, so most regions span the full main column while
    their text is short and left-aligned. Cropping to the content extent keeps
    the native pixel size of the text, so the image stays legible in a 672px
    column instead of being scaled to 45%. ``capture`` still runs its text-cut
    guard against the fitted box, so a crop that would cut text is refused.
    """

    def compute() -> dict[str, float]:
        box = _union_box(locators)
        measured = page.evaluate(_CONTENT_RIGHT_JS, box)
        right = float(measured.get("maxRight") or 0.0)
        natural = box["x"] + box["width"]
        if right <= 0:
            right = natural
        width = min(float(limit), max(right - box["x"] + pad, float(MIN_WIDTH)))
        return {**box, "width": min(width, box["width"])}

    return compute


def _shot(page, session, server_env, staging_root, capture_id, locators, **kwargs):
    if kwargs.get("box_override") is None and kwargs.pop("fit", True):
        kwargs["box_override"] = _fit_box(
            page, locators, limit=int(kwargs.get("max_width", TARGET_PRESENTATION_WIDTH))
        )
    else:
        kwargs.pop("fit", None)
    return capture(
        page,
        session,
        capture_id=capture_id,
        filename=f"{capture_id}.png",
        locators=locators,
        server_env=server_env,
        registry=_registry(staging_root),
        **kwargs,
    )


def _expander(page: Any, text: str):
    return page.locator('[data-testid="stExpander"]').filter(has_text=text).first


def _open_expander(page: Any, text: str) -> None:
    expander = _expander(page, text)
    expander.locator("summary").first.click()
    _settle(page)


def _tab(page: Any, name: str) -> None:
    page.get_by_role("tab", name=name, exact=False).first.click()
    _settle(page)


# ---------------------------------------------------------------------------
# Shared navigation helpers used by every capture
# ---------------------------------------------------------------------------


def _preprocessing(page, app_server, tool: str) -> None:
    _sign_in(page, app_server)
    _open_fmri(page, "🔧 Preprocessing", tool)


def _subject_level(page, app_server, tool: str) -> None:
    _sign_in(page, app_server)
    _open_fmri(page, "👤 Subject-Level", tool)


def _group_level(page, app_server, tool: str) -> None:
    _sign_in(page, app_server)
    _open_fmri(page, "👥 Group-Level", tool)


def _dataframe(page: Any):
    return page.locator('[data-testid="stDataFrame"]').first


def _pick(page: Any, label: str, option: str) -> None:
    """Choose *option* in the selectbox whose label contains *label*."""

    box = page.locator('[data-testid="stSelectbox"]').filter(has_text=label).first
    box.click()
    page.get_by_role("option", name=option, exact=False).first.click()
    _settle(page)


def _radio(page: Any, label: str, option: str) -> None:
    page.get_by_role("radio", name=option, exact=False).first.click()
    _settle(page)


# ---------------------------------------------------------------------------
# Preprocessing captures
# ---------------------------------------------------------------------------


def test_capture_p01_dashboard_status(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _preprocessing(page, app_server, "📊 fMRI Dashboard")
    region = _region_main(page, "fMRI Preprocessing Dashboard", "Subjects")
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p01-dashboard-status", region, max_width=900,
    )


def test_capture_p02_dashboard_table(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    """The per-subject traffic-light table (a canvas dataframe)."""

    _preprocessing(page, app_server, "📊 fMRI Dashboard")
    frame = _dataframe(page)
    frame.wait_for(timeout=30_000)
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p02-dashboard-table", [frame], max_width=900,
    )


def test_capture_p03_dashboard_scanned_dirs(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _preprocessing(page, app_server, "📊 fMRI Dashboard")
    _preprocessing(page, app_server, "📊 fMRI Dashboard")
    _open_expander(page, "Scanned directories")
    region = [_expander(page, "Scanned directories")]
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p03-dashboard-scanned-dirs", region, max_width=900,
    )


def test_capture_p04_fmriprep_hpc_disabled(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _preprocessing(page, app_server, "fMRIPrep Submit")
    region = _region_main(page, "HPC Submit - fMRIPrep", "To enable HPC processing")
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p04-fmriprep-hpc-disabled", region, max_width=900,
    )


def test_capture_p05_fmriprep_no_subjects(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    """HPC enabled, but every longitudinal subject is already processed."""

    _enable_hpc(staged)
    _preprocessing(page, app_server, "fMRIPrep Submit")
    _tab(page, "Subject Selection")
    region = _region_main(page, "Subject Selection", "No subjects available")
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p05-fmriprep-no-subjects", region, max_width=900,
    )


def test_capture_p06_fmriprep_script_preview(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _enable_hpc(staged)
    _preprocessing(page, app_server, "fMRIPrep Submit")
    _tab(page, "Subject Selection")
    page.get_by_text("Exclude already processed subjects", exact=False).click()
    _settle(page)
    _tab(page, "Configuration")
    region = _region_main(page, "Max concurrent jobs", "SLURM Script Preview")
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p06-fmriprep-configuration", region, max_width=900,
    )


def test_capture_p07_fmriprep_script_body(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _enable_hpc(staged)
    _preprocessing(page, app_server, "fMRIPrep Submit")
    _tab(page, "Subject Selection")
    page.get_by_text("Exclude already processed subjects", exact=False).click()
    _settle(page)
    _tab(page, "Configuration")
    _enable_hpc(staged)
    code = page.locator('[data-testid="stCode"]').first
    code.wait_for(timeout=30_000)
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p07-fmriprep-script-header",
        [code],
        max_width=900,
        box_override=_code_rows_box(page, code, "#!/bin/bash", "#SBATCH --error"),
    )


def test_capture_p07b_fmriprep_script_checks(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    """The completion checks the generated script performs on its own outputs."""

    _enable_hpc(staged)
    _preprocessing(page, app_server, "fMRIPrep Submit")
    _tab(page, "Subject Selection")
    page.get_by_text("Exclude already processed subjects", exact=False).click()
    _settle(page)
    _tab(page, "Configuration")
    code = page.locator('[data-testid="stCode"]').first
    code.wait_for(timeout=30_000)
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p07b-fmriprep-script-checks",
        [code],
        max_width=900,
        box_override=_code_rows_box(
            page,
            code,
            "# Required for a complete NIfTI run",
            "MNI-space brain mask in anat/",
        ),
    )


def test_capture_p08_fmriprep_monitor_no_job(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _enable_hpc(staged)
    _preprocessing(page, app_server, "fMRIPrep Submit")
    _tab(page, "Monitor")
    region = _region_main(page, "Monitor Jobs", "Scan Local Only")
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p08-fmriprep-monitor-no-job", region, max_width=900,
    )


def test_capture_p09_fmriprep_download_guards(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _enable_hpc(staged)
    _preprocessing(page, app_server, "fMRIPrep Submit")
    _tab(page, "Download & Cleanup")
    region = _region_main(page, "Download & Cleanup", "No workflow state")
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p09-fmriprep-download-guards", region, max_width=900,
    )


def test_capture_p10_fmriprep_qc_reports(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _preprocessing(page, app_server, "fMRIPrep QC Reports")
    region = _region_main(page, "📊 fMRIPrep Reports", "Showing:")
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p10-fmriprep-qc-reports", region, max_width=900,
    )


def test_capture_p11_fd_no_summary(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    for stale in sorted(staged["fd_dir"].glob("*")):
        stale.unlink()
    _preprocessing(page, app_server, "XCP-D Pipeline")
    _tab(page, "FD Inspection")
    region = _region_main(
        page, "Generate / Refresh FD Summary", "No FD summary yet"
    )
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p11-fd-no-summary", region, max_width=900,
    )


def test_capture_p12_fd_summary(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _stage_fd_summary(staged)
    _preprocessing(page, app_server, "XCP-D Pipeline")
    _tab(page, "FD Inspection")
    region = _region_main(
        page, "Subject-session runs", "Minimum Remaining Scan Time"
    )
    # The FD gate form now renders two dataframes: the "Values this approval
    # covers" table and, below it, the per-run preview. A bare page-wide
    # ``.first`` resolves to the approval-values table, which does not show the
    # per-run preview this capture documents, so the preview is located through
    # the form that carries the "Minimum Remaining Scan Time" input and taken as
    # the last dataframe inside it. A text filter on the dataframe itself is not
    # usable: the grid is drawn on a canvas and contributes no DOM text.
    forms = page.locator('[data-testid="stForm"]:visible').filter(
        has_text="Minimum Remaining Scan Time"
    )
    assert forms.count() == 1, (
        f"expected exactly one visible FD gate form, found {forms.count()}"
    )
    table = forms.first.locator('[data-testid="stDataFrame"]').last
    table.wait_for(timeout=30_000)
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p12-fd-summary", [*region, table], max_width=900,
    )


def test_capture_p12b_fd_distribution(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _stage_fd_summary(staged)
    _preprocessing(page, app_server, "XCP-D Pipeline")
    _tab(page, "FD Inspection")
    plot = page.locator('[data-testid="stImage"]').first
    plot.wait_for(timeout=30_000)
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p12b-fd-distribution", [plot], max_width=900,
    )


def test_capture_p13_fd_threshold_form(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _stage_fd_summary(staged)
    _preprocessing(page, app_server, "XCP-D Pipeline")
    _tab(page, "FD Inspection")
    # The FD tab shows three plots; the histogram is the first and the
    # per-session boxplot the second. p12b already captures the histogram.
    plot = page.locator('[data-testid="stImage"]').nth(1)
    plot.wait_for(timeout=30_000)
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p13-fd-session-plot", [plot], max_width=900,
    )


def test_capture_p13b_fd_approve_gate(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _stage_fd_summary(staged)
    _preprocessing(page, app_server, "XCP-D Pipeline")
    _tab(page, "FD Inspection")
    region = _region_main(
        page,
        # The first words of the rendered ``gating.approve_threshold``
        # consequence caption in neuconn_app/utils/ui_help.py. The caption
        # opens "The displayed values are written to the active project
        # configuration file, ..."; an anchor that still expected the older
        # "displayed threshold values" wording no longer matches the page.
        "Consequence: The displayed values are written",
        "Approve Thresholds and Proceed",
    )
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p13b-fd-approve-gate", region, max_width=900,
    )


def test_capture_p14_xcpd_gate_locked(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _set_gate(staged, "fd_gate", False)
    _preprocessing(page, app_server, "XCP-D Pipeline")
    _tab(page, "XCP-D Runs")
    region = _region_main(
        page, "The FD gate is not approved", "The FD gate is not approved"
    )
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p14-xcpd-gate-locked", region, max_width=900,
    )


def test_capture_p15_xcpd_variants(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _set_gate(staged, "fd_gate", True)
    _preprocessing(page, app_server, "XCP-D Pipeline")
    _tab(page, "XCP-D Runs")
    # The three variant panels sit side by side, so a 900px column would leave
    # each panel about 240px wide and the atlas list would overflow it. This one
    # capture widens the column so a single panel keeps its own layout; the
    # panel itself is still narrower than the presentation width.
    _apply_capture_layout(page, 1450)
    _settle(page)
    panel = page.locator('[data-testid="stColumn"]').filter(
        has_text="FC (no GSR)"
    ).first
    panel.wait_for(timeout=30_000)
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p15-xcpd-variants", [panel], max_width=900,
    )


def test_capture_p16_xcpd_subject_completion(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _preprocessing(page, app_server, "XCP-D Pipeline")
    _tab(page, "XCP-D Runs")
    _open_expander(page, "Subject Completion Status")
    region = _region_main(page, "Scans the local XCP-D output directories", "xcpd/ec")
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p16-xcpd-subject-completion", region, max_width=900,
    )


def test_capture_p17_post_xcpd_qc(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _preprocessing(page, app_server, "XCP-D Pipeline")
    _tab(page, "Post-XCP-D QC")
    # Every tab renders its content in the DOM, so the first dataframe on the
    # page belongs to an inactive tab. Only the visible one is the QC table.
    table = page.locator('[data-testid="stDataFrame"]:visible').first
    table.wait_for(timeout=30_000)
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p17-post-xcpd-qc", [table], max_width=900,
    )


def test_capture_p18_xcpd_qc_reports(
    page, preprocessing_session, server_env, staging_root, app_server, staged
) -> None:
    _preprocessing(page, app_server, "XCP-D QC Reports")
    _tab(page, "HTML Reports")
    _tab(page, "FC")
    region = _region_main(page, "XCP-D Session Reports", "Showing:")
    _shot(
        page, preprocessing_session, server_env, staging_root,
        "p18-xcpd-qc-reports", region, max_width=900,
    )


# ---------------------------------------------------------------------------
# Analysis captures
# ---------------------------------------------------------------------------


def _approve_gates(staged: dict[str, Any]) -> None:
    """Stage both gates as approved so the analysis pages render their normal state."""

    _set_gate(staged, "fd_gate", True)
    _set_gate(staged, "qc_gate", True)


def test_capture_a01_local_coverage(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _approve_gates(staged)
    _subject_level(page, app_server, "📊 Local Measures Coverage")
    region = _region_main(page, "Local Measures Coverage", "Total scans")
    _shot(
        page, analysis_session, server_env, staging_root,
        "a01-local-coverage", region, max_width=900,
    )


def test_capture_a02_local_coverage_table(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _subject_level(page, app_server, "📊 Local Measures Coverage")
    frame = _dataframe(page)
    frame.wait_for(timeout=30_000)
    _shot(
        page, analysis_session, server_env, staging_root,
        "a02-local-coverage-table", [frame], max_width=900,
    )


def test_capture_a03_seed_builder(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _subject_level(page, app_server, "📤 Submit Seed Connectivity")
    region = _region_main(page, "🌱 Seed Builder", "No seeds added yet")
    _shot(
        page, analysis_session, server_env, staging_root,
        "a03-seed-builder", region, max_width=900,
    )


def test_capture_a04_seed_command_preview(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _subject_level(page, app_server, "📤 Submit Seed Connectivity")
    page.get_by_role("button", name="🔍 Build command preview").click()
    _settle(page)
    # The generated command is one very long unwrapped line, so it cannot be
    # cropped without cutting text; the preflight arithmetic below it is the
    # part a reader has to check before submitting.
    region = _region_main(page, "Preflight:", "Preflight:")
    _shot(
        page, analysis_session, server_env, staging_root,
        "a04-seed-preflight-count", region, max_width=900,
    )


def test_capture_a05_seed_preflight_missing_mask(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    mask = staged["atlases"] / "MNI152_T1_2mm_brain_mask_dil.nii.gz"
    backup = mask.with_suffix(".bak")
    mask.rename(backup)
    try:
        _subject_level(page, app_server, "📤 Submit Seed Connectivity")
        page.get_by_role("button", name="Run pre-flight checks").click()
        _settle(page)
        region = _region_main(page, "🔍 Pre-flight Checks", "critical check")
        _shot(
            page, analysis_session, server_env, staging_root,
            "a05-seed-preflight-missing-mask", region, max_width=900,
        )
    finally:
        backup.rename(mask)


def test_capture_a06_seed_preflight_pass(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _subject_level(page, app_server, "📤 Submit Seed Connectivity")
    page.get_by_role("button", name="Run pre-flight checks").click()
    _settle(page)
    region = _region_main(page, "🔍 Pre-flight Checks", "critical check")
    _shot(
        page, analysis_session, server_env, staging_root,
        "a06-seed-preflight-pass", region, max_width=900,
    )


def test_capture_a07_seed_monitor_empty(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _subject_level(page, app_server, "📤 Submit Seed Connectivity")
    _tab(page, "📡 Monitor")
    region = _region_main(
        page,
        "🔄 Refresh All",
        "No seed connectivity submissions yet",
    )
    _shot(
        page, analysis_session, server_env, staging_root,
        "a07-seed-monitor-empty", region, max_width=900,
    )


def test_capture_a08_seed_viewer_dashboard(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _subject_level(page, app_server, "🎯 Seed Connectivity Viewer")
    region = _region_main(page, "🔗 Seed-Based Connectivity", "Seed selection")
    _shot(
        page, analysis_session, server_env, staging_root,
        "a08-seed-viewer-dashboard", region, max_width=900,
    )


def test_capture_a09_network_preflight(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _subject_level(page, app_server, "📤 Submit Network Connectivity")
    region = _region_main(page, "Submit Network Connectivity", "Preflight:")
    _shot(
        page, analysis_session, server_env, staging_root,
        "a09-network-preflight", region, max_width=900,
    )


def test_capture_a10_network_viewer_no_subjects(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    """The Network Viewer when the resolved project root has no XCP-D output.

    The viewer resolves its root through the canonical
    ``neuconn_app.config.get_project_root``, so this state is reached by staging
    a project root under which the selected pipeline genuinely has no XCP-D
    output — never by pointing a configuration key at the wrong directory.

    Every staged variant (``fc``, ``fc_gsr``, ``ec``) has output, so this
    capture moves the staged XCP-D tree aside for the duration of the capture
    and restores it afterwards. That is a staged state, never a click. The
    restore is unconditional, so a failed capture cannot leave the staged
    project without XCP-D output for a later capture, and the pipeline picker
    is left on its default so no later capture inherits a selection from here.
    """

    xcpd_dir = staged["xcpd"]
    aside = xcpd_dir.parent / ".xcpd-staged-aside-for-a10"

    assert xcpd_dir.is_dir(), "the staged project must carry XCP-D output"
    assert not aside.exists(), "the aside path must not already exist"

    xcpd_dir.rename(aside)
    try:
        _subject_level(page, app_server, "🕸️ Network Viewer")
        region = _region_main(
            page, "🧩 Network Connectivity", "No preprocessed subjects found"
        )
        _shot(
            page, analysis_session, server_env, staging_root,
            "a10-network-viewer-no-subjects", region, max_width=900,
        )
    finally:
        if aside.is_dir() and not xcpd_dir.exists():
            aside.rename(xcpd_dir)


def test_capture_a11_network_matrix_heatmap(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    """The parcel × parcel matrix view.

    The viewer resolves the project root through the canonical
    ``neuconn_app.config.get_project_root`` and the staged project carries
    XCP-D output for the picker's default pipeline, so the documented matrix
    view is reached on the staged project as it stands.
    """

    _subject_level(page, app_server, "🕸️ Network Viewer")
    chart = page.locator('[data-testid="stPlotlyChart"]').first
    chart.wait_for(timeout=30_000)
    caption = _region_main(page, "Shape:", "Shape:")
    _shot(
        page, analysis_session, server_env, staging_root,
        "a11-network-matrix-heatmap", [*caption, chart], max_width=900,
    )


def test_capture_a12_group_voxel_preflight(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _group_level(page, app_server, "📤 Submit Group Statistics")
    region = _region_main(page, "🗺️ Voxel-level settings", "Brain mask path")
    _shot(
        page, analysis_session, server_env, staging_root,
        "a12-group-voxel-settings", region, max_width=900,
    )


def test_capture_a12b_group_voxel_preflight(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _group_level(page, app_server, "📤 Submit Group Statistics")
    region = _region_main(
        page, "🔎 Manifest preflight", "No matching input files found"
    )
    _shot(
        page, analysis_session, server_env, staging_root,
        "a12b-group-voxel-preflight", region, max_width=900,
    )


def test_capture_a13_group_matrix_settings(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _group_level(page, app_server, "📤 Submit Group Statistics")
    _pick(page, "Choose analysis type", "Matrix-level Group Stats")
    region = _region_main(page, "🔢 Matrix-level settings", "Alpha")
    _shot(
        page, analysis_session, server_env, staging_root,
        "a13-group-matrix-settings", region, max_width=900,
    )


def test_capture_a13b_group_matrix_preflight(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _group_level(page, app_server, "📤 Submit Group Statistics")
    _pick(page, "Choose analysis type", "Matrix-level Group Stats")
    region = _region_main(page, "🔎 Manifest preflight", "Found 1 matrix files")
    _shot(
        page, analysis_session, server_env, staging_root,
        "a13b-group-matrix-preflight", region, max_width=900,
    )


def test_capture_a14_group_mixed_design(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _group_level(page, app_server, "📤 Submit Group Statistics")
    _pick(page, "Choose analysis type", "Mixed-Design Group Analysis")
    region = _region_main(
        page, "🧬 Mixed-Design Group Analysis", "📋 Section 1: Analysis Setup"
    )
    _shot(
        page, analysis_session, server_env, staging_root,
        "a14-group-mixed-design", region, max_width=900,
    )


def test_capture_a15_group_results_summary(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _group_level(page, app_server, "📊 Results Summary")
    region = _region_main(page, "📊 Group Results Summary", "ALFF / ReHo")
    _shot(
        page, analysis_session, server_env, staging_root,
        "a15-group-results-summary", region, max_width=900,
    )


def _custom_voxel(
    page, app_server, *, mixedlm: bool = False, acknowledge: bool = False
) -> None:
    """Open the structured custom voxel builder.

    ``acknowledge`` ticks the default-off research acknowledgement. It is a
    checkbox, not an approval control, and the capture that shows the valid
    preview has to tick it because the builder refuses a MixedLM plan without
    it.
    """

    _group_level(page, app_server, "📤 Submit Group Statistics")
    _pick(page, "Choose analysis type", "Custom Voxel Model")
    if mixedlm:
        _pick(page, "Response unit", "session")
        _pick(page, "Estimator", "mixedlm")
        page.get_by_text(
            "Random subject intercept (MixedLM only)", exact=True
        ).click()
        _settle(page)
    if acknowledge:
        page.get_by_text(
            "I acknowledge this path is research only and not calibrated",
            exact=True,
        ).click()
        _settle(page)


def test_capture_a16_custom_voxel_research_gate(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _custom_voxel(page, app_server, mixedlm=True)
    region = _region_main(
        page,
        "I acknowledge this path is RESEARCH ONLY",
        "Cannot build the plan",
    )
    _shot(
        page, analysis_session, server_env, staging_root,
        "a16-custom-voxel-research-gate", region, max_width=900,
    )


def test_capture_a17_custom_voxel_valid_preview(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _custom_voxel(page, app_server, mixedlm=True, acknowledge=True)
    page.get_by_role("button", name="Validate and preview").click()
    _settle(page)
    region = _region_main(page, "Validated preview", "Design")
    _shot(
        page, analysis_session, server_env, staging_root,
        "a17-custom-voxel-valid-preview", region, max_width=900,
    )


def test_capture_a18_custom_voxel_stale(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    """Changing a field after a validated preview must re-gate the run."""

    _custom_voxel(page, app_server, mixedlm=True, acknowledge=True)
    page.get_by_role("button", name="Validate and preview").click()
    _settle(page)
    alpha = page.get_by_label("Alpha").first
    alpha.fill("0.06")
    alpha.press("Enter")
    _settle(page)
    region = _region_main(
        page,
        "The configuration changed since the last validated preview",
        "Run locally",
    )
    _shot(
        page, analysis_session, server_env, staging_root,
        "a18-custom-voxel-stale", region, max_width=900,
    )


def test_capture_a19_custom_voxel_missing_tools(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _custom_voxel(page, app_server)
    _pick(page, "Inference", "ptfce")
    region = _region_main(
        page,
        "Executable paths are read from the application configuration only",
        "pTFCE cannot run",
    )
    _shot(
        page, analysis_session, server_env, staging_root,
        "a19-custom-voxel-missing-tools", region, max_width=900,
    )


def test_capture_a20_custom_run_not_calibrated(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _group_level(page, app_server, "📊 Results Summary")
    _open_expander(page, "Custom voxel model runs")
    payload = page.locator('[data-testid="stJson"]')
    payload.first.wait_for(timeout=30_000)
    _shot(
        page, analysis_session, server_env, staging_root,
        "a20-custom-run-calibration", [payload.nth(0)], max_width=900,
    )


def test_capture_a20b_custom_run_voxel_coverage(
    page, analysis_session, server_env, staging_root, app_server, staged
) -> None:
    _group_level(page, app_server, "📊 Results Summary")
    _open_expander(page, "Custom voxel model runs")
    payload = page.locator('[data-testid="stJson"]')
    payload.first.wait_for(timeout=30_000)
    _shot(
        page, analysis_session, server_env, staging_root,
        "a20b-custom-run-voxel-coverage", [payload.nth(1)], max_width=900,
    )
