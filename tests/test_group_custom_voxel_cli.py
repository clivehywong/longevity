"""Focused tests for the executable custom-voxel CLI (Stage 3).

Dry-run tests assert that **nothing is written**.  The tiny execution tests use
4x4x4 synthetic NIfTI maps and a mocked pTFCE runner (no R, no FSL, no job).
No real subject identifier, no real path, no study data.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

CLI = REPO_ROOT / "script" / "group_custom_voxel_stats.py"

PRE, POST = "ses-01", "ses-02"
SHAPE = (4, 4, 4)
AFFINE = np.eye(4)
SUBJECTS = [f"sub-{900 + n:03d}" for n in range(1, 9)]
GROUPS = ["Control"] * 4 + ["Walking"] * 4


def _load_cli():
    import importlib.util

    spec = importlib.util.spec_from_file_location("group_custom_voxel_stats", CLI)
    module = importlib.util.module_from_spec(spec)
    sys.modules["group_custom_voxel_stats"] = module
    spec.loader.exec_module(module)
    return module


cli = _load_cli()


def mask_array() -> np.ndarray:
    mask = np.zeros(SHAPE, dtype=bool)
    mask[0, 0, 0] = True
    mask[1, 1, 1] = True
    mask[2, 2, 2] = True
    mask[3, 3, 3] = True
    return mask


def write_nifti(path: Path, data: np.ndarray) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    nib.save(nib.Nifti1Image(np.asarray(data, dtype=np.float32), AFFINE), str(path))
    return path


def spec_payload(**kwargs) -> dict:
    payload = {
        "schema_version": "group-model-spec/1",
        "response_unit": "delta",
        "estimator": "pooled_delta_t",
        "inference": "none",
        "alpha": 0.05,
        "identifiers": {
            "subject": "participant_id",
            "session": "session_id",
            "map_id": "map_id",
            "session_pair": [PRE, POST],
        },
        "grouping": {
            "variable": "group",
            "levels": ["Control", "Walking"],
            "reference": "Control",
        },
        "main_effects": ["group"],
        "contrasts": [
            {
                "name": "walking_vs_control",
                "kind": "group",
                "cells": [
                    {"levels": [["group", "Walking"]], "weight": 1.0},
                    {"levels": [["group", "Control"]], "weight": -1.0},
                ],
            }
        ],
    }
    payload.update(kwargs)
    return payload


def make_project(tmp_path: Path, *, spec: dict | None = None) -> dict:
    rows = []
    for index, (subject, group) in enumerate(zip(SUBJECTS, GROUPS)):
        for session in (PRE, POST):
            path = write_nifti(
                tmp_path / "maps" / f"{subject}_{session}.nii.gz",
                np.random.default_rng(index * 10 + (session == POST)).normal(size=SHAPE),
            )
            rows.append(
                {
                    "participant_id": subject,
                    "session_id": session,
                    "map_id": f"{subject}_{session}",
                    "path": str(path),
                }
            )
    manifest = tmp_path / "manifest.tsv"
    pd.DataFrame(rows).to_csv(manifest, sep="\t", index=False)

    participants = tmp_path / "participants.tsv"
    pd.DataFrame(
        {
            "participant_id": SUBJECTS,
            "group": GROUPS,
            "age": [60.0 + index for index in range(len(SUBJECTS))],
        }
    ).to_csv(participants, sep="\t", index=False)

    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec or spec_payload()), encoding="utf-8")

    mask = write_nifti(tmp_path / "mask.nii.gz", mask_array().astype(np.float32))
    derivatives = tmp_path / "derivatives"
    derivatives.mkdir(exist_ok=True)

    return {
        "spec": str(spec_path),
        "manifest": str(manifest),
        "participants": str(participants),
        "mask": str(mask),
        "output": str(derivatives / "run"),
        "allowed_root": str(derivatives),
    }


def base_args(project: dict) -> list[str]:
    return [
        "--spec", project["spec"],
        "--map-manifest", project["manifest"],
        "--participants", project["participants"],
        "--mask", project["mask"],
        "--output", project["output"],
        "--allowed-derivatives-root", project["allowed_root"],
    ]


# ---------------------------------------------------------------------------
# Argument surface
# ---------------------------------------------------------------------------


def test_cli_requires_every_path_explicitly() -> None:
    parser = cli.build_parser()
    for argv in (
        [],
        ["--spec", "s"],
        ["--spec", "s", "--map-manifest", "m"],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)


def test_cli_has_no_default_paths() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(
        [
            "--spec", "s.json",
            "--map-manifest", "m.tsv",
            "--mask", "mask.nii.gz",
            "--output", "out",
            "--allowed-derivatives-root", "root",
        ]
    )
    assert args.participants is None
    assert args.external_tool_config is None
    assert args.overwrite is False
    assert args.dry_run is False
    # nothing defaults to a project / home / host path
    for value in vars(args).values():
        assert not str(value).startswith("/home/")


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------


def test_dry_run_prints_the_resolved_plan_and_writes_nothing(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    completed = subprocess.run(
        [sys.executable, str(CLI), *base_args(project), "--dry-run"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["dry_run"] is True
    assert payload["writes"] == "none"
    assert payload["preview"]["valid"] is True
    assert payload["preview"]["hashes"]["model_hash"]
    assert payload["plan_fingerprint"]
    assert payload["ptfce_directions"] == ["positive", "negative"]
    assert not Path(project["output"]).exists()


def test_dry_run_reports_an_invalid_model_without_writing(tmp_path: Path) -> None:
    bad = spec_payload()
    bad["main_effects"] = ["group", "session_id"]
    project = make_project(tmp_path, spec=bad)
    completed = subprocess.run(
        [sys.executable, str(CLI), *base_args(project), "--dry-run"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 2
    assert "DRY RUN FAILED" in completed.stderr
    assert "session_term_in_collapsed_unit" in completed.stderr
    assert not Path(project["output"]).exists()


def test_dry_run_rejects_an_output_outside_the_allowed_root(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    project["output"] = str(tmp_path / "elsewhere" / "run")
    completed = subprocess.run(
        [sys.executable, str(CLI), *base_args(project), "--dry-run"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 2
    assert "outside the allowed derivatives root" in completed.stderr


def test_cli_rejects_an_unknown_external_tool_key(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    config = tmp_path / "tools.json"
    config.write_text(json.dumps({"rscript": "Rscript", "nope": 1}), encoding="utf-8")
    completed = subprocess.run(
        [
            sys.executable, str(CLI), *base_args(project),
            "--external-tool-config", str(config), "--dry-run",
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 2
    assert "unknown external tool config key" in completed.stderr


# ---------------------------------------------------------------------------
# Tiny execution (no inference)
# ---------------------------------------------------------------------------


def test_cli_refuses_a_pinned_ptfce_version_override(tmp_path: Path) -> None:
    project = make_project(tmp_path, spec=spec_payload(inference="ptfce"))
    config = tmp_path / "tools.json"
    config.write_text(
        json.dumps({"rscript": "Rscript", "pinned_ptfce_version": "0.9.9.9"}),
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            sys.executable, str(CLI), *base_args(project),
            "--external-tool-config", str(config), "--dry-run",
        ],
        capture_output=True, text=True, cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 2
    assert "pinned_ptfce_version cannot be overridden" in completed.stderr
    assert "0.2.2.1" in completed.stderr
    assert not Path(project["output"]).exists()


def test_cli_accepts_the_exact_pinned_ptfce_version(tmp_path: Path) -> None:
    project = make_project(tmp_path, spec=spec_payload(inference="ptfce"))
    config = tmp_path / "tools.json"
    config.write_text(
        json.dumps({"rscript": "Rscript", "pinned_ptfce_version": "0.2.2.1"}),
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            sys.executable, str(CLI), *base_args(project),
            "--external-tool-config", str(config), "--dry-run",
        ],
        capture_output=True, text=True, cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 0, completed.stderr
    assert not Path(project["output"]).exists()


def test_tiny_execution_without_inference(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    completed = subprocess.run(
        [sys.executable, str(CLI), *base_args(project)],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 0, completed.stderr
    summary = json.loads(completed.stdout)
    run_dir = Path(summary["run_dir"])
    assert (run_dir / "validation.json").exists()
    assert (run_dir / "model_outputs" / "walking_vs_control" / "zstat.nii.gz").exists()
    assert not (run_dir / "ptfce_outputs").exists()


def test_tiny_execution_with_fdr(tmp_path: Path) -> None:
    project = make_project(tmp_path, spec=spec_payload(inference="fdr"))
    completed = subprocess.run(
        [sys.executable, str(CLI), *base_args(project)],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 0, completed.stderr
    run_dir = Path(json.loads(completed.stdout)["run_dir"])
    contrast = run_dir / "model_outputs" / "walking_vs_control"
    assert (contrast / "q.nii.gz").exists()
    assert (contrast / "fdr_significant_mask.nii.gz").exists()
    metadata = json.loads((contrast / "inference_metadata.json").read_text())
    assert metadata["method"].startswith("Benjamini-Hochberg")


def test_execution_refuses_an_existing_run_without_overwrite(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    first = subprocess.run(
        [sys.executable, str(CLI), *base_args(project)],
        capture_output=True, text=True, cwd=str(REPO_ROOT),
    )
    assert first.returncode == 0, first.stderr
    second = subprocess.run(
        [sys.executable, str(CLI), *base_args(project)],
        capture_output=True, text=True, cwd=str(REPO_ROOT),
    )
    assert second.returncode == 1
    assert "already exists and is not empty" in second.stderr
    third = subprocess.run(
        [sys.executable, str(CLI), *base_args(project), "--overwrite"],
        capture_output=True, text=True, cwd=str(REPO_ROOT),
    )
    assert third.returncode == 0, third.stderr


# ---------------------------------------------------------------------------
# pTFCE with a mocked runner
# ---------------------------------------------------------------------------


class FakeRunner:
    SMOOTHEST_OUTPUT = "DLH 0.0415231\nVOLUME 292019\nRESELS 111.183\n"

    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def __call__(self, command, capture_output=True, text=True, check=False, env=None):
        command = [str(item) for item in command]
        self.commands.append(command)
        if "smoothest" in command[0]:
            return subprocess.CompletedProcess(command, 0, self.SMOOTHEST_OUTPUT, "")
        out_dir = Path(command[4])
        out_dir.mkdir(parents=True, exist_ok=True)
        mask = np.asanyarray(nib.load(command[3]).dataobj) > 0.5
        values = np.zeros(SHAPE)
        values[mask] = np.linspace(2.0, 6.0, int(mask.sum()))
        nib.save(
            nib.Nifti1Image(values.astype(np.float32), AFFINE),
            str(out_dir / "enhanced_z.nii.gz"),
        )
        nib.save(
            nib.Nifti1Image(np.zeros(SHAPE, dtype=np.float32), AFFINE),
            str(out_dir / "enhanced_p.nii.gz"),
        )
        (out_dir / "summary.tsv").write_text(
            "\n".join(
                [
                    "key\tvalue",
                    "elapsed_seconds\t1.0",
                    "ptfce_version\t0.2.2.1",
                    "r_version\tR version 4.4.1",
                    "oro_nifti_version\t0.11.4",
                    "mmand_version\t1.7.0",
                    "status\tok",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(command, 0, "R log\n", "")


def test_ptfce_execution_per_direction_with_mandatory_hashes(tmp_path: Path) -> None:
    from neuconn_app.utils.group_ptfce_adapter import PTFCEConfig

    project = make_project(tmp_path, spec=spec_payload(inference="ptfce"))
    tool_config = tmp_path / "tools.json"
    tool_config.write_text(
        json.dumps({"rscript": "Rscript", "smoothest": "smoothest"}), encoding="utf-8"
    )
    args = cli.build_parser().parse_args(
        [
            *base_args(project),
            "--external-tool-config",
            str(tool_config),
            "--ptfce-directions",
            "positive",
        ]
    )
    plan = cli.build_plan(args)
    runner = FakeRunner()
    from neuconn_app.utils.group_voxel_pipeline import execute_plan

    summary = execute_plan(plan, runner=runner)
    run_dir = Path(summary["run_dir"])
    contrast = run_dir / "model_outputs" / "walking_vs_control"
    metadata = json.loads((contrast / "inference_metadata.json").read_text())
    assert metadata["input_z_hash"]
    assert metadata["model_hash"] == summary["validation"]["hashes"]["model_hash"]
    assert metadata["cohort_hash"] == summary["validation"]["hashes"]["cohort_hash"]
    assert (run_dir / "ptfce_outputs" / "walking_vs_control-positive").is_dir()
    # only smoothest and Rscript, never randomise
    assert len(runner.commands) == 2
    for command in runner.commands:
        assert not any("randomise" in argument.lower() for argument in command)
    # the pTFCE mask is the effective mask, not the raw brain mask
    assert str(contrast / "ptfce_effective_mask.nii.gz") in runner.commands[0]


def test_ptfce_without_a_tool_config_is_refused(tmp_path: Path) -> None:
    project = make_project(tmp_path, spec=spec_payload(inference="ptfce"))
    completed = subprocess.run(
        [sys.executable, str(CLI), *base_args(project), "--dry-run"],
        capture_output=True, text=True, cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 2
    assert "external tool configuration" in completed.stderr


def test_cli_plan_uses_the_same_compile_as_the_builder(tmp_path: Path) -> None:
    from neuconn_app.utils.group_voxel_pipeline import compile_plan, preview_plan

    project = make_project(tmp_path)
    args = cli.build_parser().parse_args(base_args(project))
    plan = cli.build_plan(args)
    compiled = compile_plan(plan)
    preview = preview_plan(plan)
    assert preview["hashes"] == dict(compiled.hashes)
    assert preview["design_columns"] == list(compiled.design_columns)


# ---------------------------------------------------------------------------
# Session-scoped covariates (Stage 4)
# ---------------------------------------------------------------------------


def mixedlm_session_spec(**kwargs) -> dict:
    payload = spec_payload(
        response_unit="session",
        estimator="mixedlm",
        inference="none",
        main_effects=["group", "session_id", "mean_fd"],
        continuous_covariates=[
            {
                "name": "mean_fd",
                "standardization": "center",
                "temporal_scope": "session",
                "subject_constant": False,
            }
        ],
        random_intercept={"grouping": "participant_id"},
        contrasts=[
            {
                "name": "walking_vs_control",
                "kind": "group",
                "cells": [
                    {"levels": [["group", "Walking"]], "weight": 1.0},
                    {"levels": [["group", "Control"]], "weight": -1.0},
                ],
            },
            {
                "name": "post_vs_pre",
                "kind": "session",
                "cells": [
                    {"levels": [["session_id", POST]], "weight": 1.0},
                    {"levels": [["session_id", PRE]], "weight": -1.0},
                ],
            },
            {
                "name": "fd_slope",
                "kind": "covariate",
                "covariate_weights": [["mean_fd", 1.0]],
            },
        ],
    )
    payload.update(kwargs)
    return payload


def session_fd_project(tmp_path: Path, *, spec: dict | None = None) -> dict:
    """A project whose manifest carries a genuinely session-varying ``mean_fd``."""
    rng = np.random.default_rng(7)
    # a genuine subject-level random intercept, otherwise the between-subject
    # variance is zero and every voxel is (correctly) a boundary fit
    subject_effect = {
        subject: rng.normal(scale=1.0, size=SHAPE)
        for subject in SUBJECTS
    }
    rows = []
    for index, (subject, group) in enumerate(zip(SUBJECTS, GROUPS)):
        for session in (PRE, POST):
            path = write_nifti(
                tmp_path / "maps" / f"{subject}_{session}.nii.gz",
                subject_effect[subject] + rng.normal(scale=0.3, size=SHAPE),
            )
            # genuinely different per (subject, session)
            fd = 0.15 + 0.05 * index + (0.11 if session == POST else 0.0)
            rows.append(
                {
                    "participant_id": subject,
                    "session_id": session,
                    "map_id": f"{subject}_{session}",
                    "path": str(path),
                    "mean_fd": round(fd, 6),
                }
            )
    manifest = tmp_path / "manifest.tsv"
    pd.DataFrame(rows).to_csv(manifest, sep="\t", index=False)

    participants = tmp_path / "participants.tsv"
    pd.DataFrame(
        {"participant_id": SUBJECTS, "group": GROUPS, "age": [60.0 + i for i in range(8)]}
    ).to_csv(participants, sep="\t", index=False)

    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps(spec or mixedlm_session_spec()), encoding="utf-8"
    )
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_array().astype(np.float32))
    derivatives = tmp_path / "derivatives"
    derivatives.mkdir(exist_ok=True)
    return {
        "spec": str(spec_path),
        "manifest": str(manifest),
        "participants": str(participants),
        "mask": str(mask),
        "output": str(derivatives / "run"),
        "allowed_root": str(derivatives),
    }


def test_manifest_columns_are_preserved_and_reach_the_analysis_table(
    tmp_path: Path,
) -> None:
    project = session_fd_project(tmp_path)
    args = cli.build_parser().parse_args(
        [*base_args(project), "--research-acknowledgement"]
    )
    plan = cli.build_plan(args)
    assert "mean_fd" in plan.analysis_table.columns

    from neuconn_app.utils.group_voxel_pipeline import compile_plan

    compiled = compile_plan(plan)
    table = compiled.analysis_table
    assert "mean_fd" in table.columns
    # the two sessions of one subject really carry different values
    per_subject = table.groupby("participant_id")["mean_fd"].nunique()
    assert (per_subject == 2).all()


def test_session_covariate_end_to_end_writes_the_values(tmp_path: Path) -> None:
    project = session_fd_project(tmp_path)
    args = cli.build_parser().parse_args(
        [
            *base_args(project),
            "--nonfinite-policy", "mask",
            "--overwrite",
            "--research-acknowledgement",
        ]
    )
    plan = cli.build_plan(args)
    from neuconn_app.utils.group_voxel_pipeline import execute_plan

    summary = execute_plan(plan)
    run_dir = Path(summary["run_dir"])
    rows = pd.read_csv(run_dir / "analysis_rows.tsv", sep="\t")
    assert "mean_fd" in rows.columns
    assert rows["mean_fd"].notna().all()
    per_subject = rows.groupby("participant_id")["mean_fd"].nunique()
    assert (per_subject == 2).all(), "the written rows must keep the per-session FD"

    # the covariate really entered the design and the df classification
    engine_metadata = summary["validation"]["engine_metadata"]
    scopes = engine_metadata["df_report"]["column_scopes"]
    assert scopes["mean_fd"] == "within"
    assert engine_metadata["df_report"]["per_contrast"]["fd_slope"]["df_class"] == "within"
    # and the corrected Z map exists next to the retained asymptotic one
    contrast_dir = run_dir / "model_outputs" / "walking_vs_control"
    assert (contrast_dir / "zstat.nii.gz").exists()
    assert (contrast_dir / "z_asymptotic.nii.gz").exists()
    assert (contrast_dir / "contrast_df.nii.gz").exists()
    assert (contrast_dir / "optimizer_method.nii.gz").exists()
    metadata = json.loads((contrast_dir / "contrast_metadata.json").read_text())
    assert metadata["calibration"]["calibration_status"] == "NOT CALIBRATED"


def test_a_conflicting_same_name_column_is_refused(tmp_path: Path) -> None:
    project = session_fd_project(tmp_path)
    # the participant table claims a different mean_fd for the same subject
    participants = tmp_path / "participants_conflict.tsv"
    pd.DataFrame(
        {
            "participant_id": SUBJECTS,
            "group": GROUPS,
            "mean_fd": [0.9] * len(SUBJECTS),
        }
    ).to_csv(participants, sep="\t", index=False)
    args = cli.build_parser().parse_args(
        [
            "--spec", project["spec"],
            "--map-manifest", project["manifest"],
            "--participants", str(participants),
            "--mask", project["mask"],
            "--output", project["output"],
            "--allowed-derivatives-root", project["allowed_root"],
        ]
    )
    with pytest.raises(Exception, match="conflicting values"):
        cli.build_plan(args)


def test_a_duplicate_session_metadata_key_is_refused(tmp_path: Path) -> None:
    project = session_fd_project(tmp_path)
    session_meta = tmp_path / "session_meta.tsv"
    pd.DataFrame(
        {
            "participant_id": [SUBJECTS[0], SUBJECTS[0]],
            "session_id": [PRE, PRE],
            "extra": [1.0, 2.0],
        }
    ).to_csv(session_meta, sep="\t", index=False)
    args = cli.build_parser().parse_args(
        [
            "--spec", project["spec"],
            "--map-manifest", project["manifest"],
            "--participants", project["participants"],
            "--session-metadata", str(session_meta),
            "--mask", project["mask"],
            "--output", project["output"],
            "--allowed-derivatives-root", project["allowed_root"],
        ]
    )
    with pytest.raises(Exception, match="duplicate"):
        cli.build_plan(args)


def test_session_metadata_joins_by_subject_and_session(tmp_path: Path) -> None:
    project = session_fd_project(tmp_path)
    session_meta = tmp_path / "session_meta.tsv"
    rows = []
    for subject in SUBJECTS:
        for session in (PRE, POST):
            rows.append(
                {
                    "participant_id": subject,
                    "session_id": session,
                    "session_note": f"{subject}-{session}",
                }
            )
    pd.DataFrame(rows).to_csv(session_meta, sep="\t", index=False)
    args = cli.build_parser().parse_args(
        [
            "--spec", project["spec"],
            "--map-manifest", project["manifest"],
            "--participants", project["participants"],
            "--session-metadata", str(session_meta),
            "--mask", project["mask"],
            "--output", project["output"],
            "--allowed-derivatives-root", project["allowed_root"],
            "--research-acknowledgement",
            "--dry-run",
        ]
    )
    plan = cli.build_plan(args)
    assert "session_note" in plan.analysis_table.columns
    assert plan.analysis_table["session_note"].notna().all()
    # joined per (subject, session), never smeared across sessions
    first = plan.analysis_table.iloc[0]
    assert first["session_note"] == f"{first['participant_id']}-{first['session_id']}"


def test_a_missing_session_covariate_value_is_complete_case_excluded(
    tmp_path: Path,
) -> None:
    project = session_fd_project(tmp_path)
    frame = pd.read_csv(project["manifest"], sep="\t")
    frame.loc[0, "mean_fd"] = np.nan
    frame.to_csv(project["manifest"], sep="\t", index=False)

    args = cli.build_parser().parse_args(
        [*base_args(project), "--research-acknowledgement", "--dry-run"]
    )
    plan = cli.build_plan(args)
    from neuconn_app.utils.group_voxel_pipeline import preview_plan

    preview = preview_plan(plan)
    assert preview["valid"] is True
    exclusions = preview["exclusions"]
    assert exclusions, "a missing covariate must be reported, never imputed"
    assert any("mean_fd" in json.dumps(item) for item in exclusions)
    assert preview["analysis_rows"] < len(frame)


def test_a_subject_constant_covariate_that_varies_is_refused(tmp_path: Path) -> None:
    project = session_fd_project(
        tmp_path,
        spec=mixedlm_session_spec(
            continuous_covariates=[
                {
                    "name": "mean_fd",
                    "standardization": "center",
                    "temporal_scope": "subject_mean",
                    "subject_constant": True,
                }
            ]
        ),
    )
    args = cli.build_parser().parse_args(
        [*base_args(project), "--research-acknowledgement", "--dry-run"]
    )
    plan = cli.build_plan(args)
    from neuconn_app.utils.group_voxel_pipeline import preview_plan

    preview = preview_plan(plan)
    assert preview["valid"] is False
    blob = json.dumps(preview["errors"])
    assert "covariate_not_constant_within_subject" in blob


def test_a_session_covariate_that_never_varies_is_reported(tmp_path: Path) -> None:
    """A session-scoped covariate that is constant inside every subject."""
    project = session_fd_project(tmp_path)
    frame = pd.read_csv(project["manifest"], sep="\t")
    # varies BETWEEN subjects, constant WITHIN each subject
    frame["mean_fd"] = frame["participant_id"].map(
        {subject: 0.2 + 0.01 * index for index, subject in enumerate(SUBJECTS)}
    )
    frame.to_csv(project["manifest"], sep="\t", index=False)

    args = cli.build_parser().parse_args(
        [*base_args(project), "--research-acknowledgement", "--dry-run"]
    )
    plan = cli.build_plan(args)
    from neuconn_app.utils.group_voxel_pipeline import preview_plan

    preview = preview_plan(plan)
    assert preview["valid"] is True, preview["errors"]
    codes = {warning["code"] for warning in preview["warnings"]}
    assert "session_covariate_constant_within_subject" in codes


def test_every_mixedlm_inference_is_refused_without_the_research_acknowledgement(
    tmp_path: Path,
) -> None:
    """Every MixedLM run is gated, not only the pTFCE path."""
    tools = tmp_path / "tools.json"
    tools.write_text(json.dumps({"alpha": 0.05}), encoding="utf-8")
    for inference in ("none", "fdr", "ptfce"):
        project = session_fd_project(
            tmp_path / inference,
            spec=mixedlm_session_spec(inference=inference),
        )
        extra = ["--external-tool-config", str(tools)] if inference == "ptfce" else []
        completed = subprocess.run(
            [
                sys.executable, str(CLI), *base_args(project), *extra, "--dry-run",
            ],
            capture_output=True, text=True, cwd=str(REPO_ROOT),
        )
        assert completed.returncode == 2, (inference, completed.stdout)
        assert "RESEARCH ONLY" in completed.stderr, inference
        assert "NOT CALIBRATED" in completed.stderr, inference


def test_a_non_mixedlm_run_does_not_need_the_research_acknowledgement(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    completed = subprocess.run(
        [sys.executable, str(CLI), *base_args(project), "--dry-run"],
        capture_output=True, text=True, cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["research_acknowledged"] is False


def test_mixedlm_ptfce_is_accepted_with_the_research_acknowledgement(
    tmp_path: Path,
) -> None:
    project = session_fd_project(
        tmp_path, spec=mixedlm_session_spec(inference="ptfce")
    )
    tools = tmp_path / "tools.json"
    tools.write_text(json.dumps({"alpha": 0.05}), encoding="utf-8")
    completed = subprocess.run(
        [
            sys.executable, str(CLI), *base_args(project),
            "--external-tool-config", str(tools),
            "--research-acknowledgement", "--dry-run",
        ],
        capture_output=True, text=True, cwd=str(REPO_ROOT),
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["research_acknowledged"] is True
    assert payload["preview"]["calibration"]["calibration_status"] == "NOT CALIBRATED"
