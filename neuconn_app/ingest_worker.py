"""Background worker for one DICOM ingest job.

Run with::

    python -m neuconn_app.ingest_worker <job_dir>

The worker never writes to BIDS. It only stages DICOMs, converts them, builds
the mapping proposal, generates previews, and runs the T1 identity check.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

from .utils.bids_mapping import Ruleset, map_series
from .utils.data_checks import evaluate_dicom_checks
from .utils.dicom_ingest import (
    IngestError,
    collect_dcm2niix_outputs,
    find_dicom_files,
    group_dicom_series,
    montage_png,
    nifti_info,
    read_sidecar,
    run_dcm2niix,
    safe_extract_zip,
    stage_series_files,
    write_preview_volume,
)
from .utils.identity_history import (
    compare_with_history,
    history_path,
    load_identity_history,
    series_identity_facts,
)
from .utils.ingest_jobs import REPO_ROOT, JobError, job_paths, load_job, update_job
from .utils.paths import atomic_write_json, chmod_private
from .utils.projects import get_project
from .utils.protocol_checks import evaluate_job_protocol
from .utils.t1_identity import (
    IdentityResult,
    evaluate_identity,
    load_identity_registry,
)
from .utils.within_session_identity import evaluate_within_session_similarity


def _apply_stored_identity_key_check(
    identity: IdentityResult,
    stored_hash: Optional[str],
    new_hashes: List[str],
) -> IdentityResult:
    """Apply the stored-key mismatch overlay without masking duplicate sessions."""

    if not stored_hash or not new_hashes or stored_hash in new_hashes:
        return identity
    if identity.code == "identity_duplicate_session":
        return identity
    # PatientName is intentionally not part of the stable key, but an
    # old registry entry may still use the previous name-inclusive
    # hash. If the T1 image check passed, surface a warning rather than
    # a hard failure so legitimate name spelling changes can proceed.
    status = "warn" if identity.status == "pass" else (
        "unavailable"
        if identity.status in ("unavailable", "not_applicable")
        else "fail"
    )
    if identity.status == "pass":
        reason_suffix = "T1 image check passed; verify the DICOM identifiers."
    elif identity.status in ("unavailable", "not_applicable"):
        reason_suffix = (
            "No T1w series was available for a valid image identity check; "
            "administrator or authorized identity reviewer review required."
        )
    else:
        reason_suffix = (
            "T1 image check did not pass; administrator or authorized identity "
            "reviewer review required."
        )
    return IdentityResult(
        status=status,
        best_score=identity.best_score,
        pairs=identity.pairs,
        reason=(
            "DICOM identity hash differs from the stored key "
            "(possible name spelling/ID change). " + reason_suffix
        ),
        threshold_pass=identity.threshold_pass,
        threshold_warn=identity.threshold_warn,
        code="identity_stored_key_mismatch",
    )


def _load_config(project) -> Dict[str, Any]:
    try:
        from .utils.config import load_config

        return load_config(str(project.config_path))
    except Exception:
        return {}


def _setup_logging(log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"neuconn.ingest.{log_path.parent.parent.name}")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    )
    logger.addHandler(handler)
    return logger


def _source_root(job_dir: Path, paths: Dict[str, Path]) -> Path:
    upload = paths["source"] / "upload.zip"
    inbox = paths["source"] / "inbox"
    if upload.exists():
        extracted = Path(job_dir) / "extracted"
        safe_extract_zip(upload, extracted)
        return extracted
    if inbox.exists():
        return inbox
    raise IngestError("No uploaded ZIP or inbox source found for this job.")


def _find_primary_output(outputs: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not outputs:
        return None
    if len(outputs) == 1:
        return outputs[0]

    def score(output: Dict[str, Any]) -> tuple:
        sidecar = output.get("sidecar") or {}
        image_type = [str(v).upper() for v in sidecar.get("ImageType", [])]
        is_phase = any("PHASE" in value for value in image_type)
        is_magnitude = any("MAGNITUDE" in value for value in image_type)
        return (0 if is_magnitude else 1, 1 if is_phase else 0)

    return sorted(outputs, key=score)[0]


def run_job(job_dir: Path) -> Dict[str, Any]:
    job_dir = Path(job_dir)
    paths = job_paths(job_dir)
    logger = _setup_logging(paths["logs"] / "worker.log")
    job = load_job(job_dir)
    project = get_project(str(job["project_id"]))
    config = _load_config(project)
    external = config.get("external_tools", {}) if isinstance(config, dict) else {}
    dcm2niix = str(
        os.environ.get("NEUCONN_DCM2NIIX")
        or external.get("dcm2niix")
        or "dcm2niix"
    )
    fsl_dir = str(os.environ.get("FSLDIR") or external.get("fsl_dir") or "")
    identity_cfg = (
        config.get("ingest", {}).get("t1_identity", {})
        if isinstance(config, dict)
        else {}
    )

    try:
        update_job(
            job_dir,
            expected_statuses={"created", "queued", "extracting"},
            status="extracting",
            heartbeat=time.time(),
            error="",
        )
        source_root = _source_root(job_dir, paths)
        dicom_files = find_dicom_files(source_root)
        if not dicom_files:
            raise IngestError("No DICOM files were found in the uploaded data.")

        logger.info("Found %d DICOM files", len(dicom_files))
        series_raw = group_dicom_series(dicom_files)
        if not series_raw:
            raise IngestError("DICOM headers could not be read; no series were found.")
        logger.info("Grouped into %d series", len(series_raw))

        private_map: Dict[str, str] = {}
        converted: List[Dict[str, Any]] = []
        for index, series in enumerate(series_raw, 1):
            stage_dir = paths["dicoms"] / f"series-{index:03d}"
            stage_series_files(series, stage_dir, private_map)
            out_dir = paths["nifti"] / f"series-{index:03d}"
            outputs: List[Dict[str, Any]] = []
            conversion_error = ""
            try:
                run_dcm2niix(stage_dir, out_dir, dcm2niix)
                for output in collect_dcm2niix_outputs(out_dir):
                    sidecar = read_sidecar(Path(output["json"])) if output.get("json") else {}
                    info = nifti_info(Path(output["nifti"]))
                    output["sidecar"] = sidecar
                    output["info"] = info
                    preview_png = paths["previews"] / f"series-{index:03d}-{Path(output['stem']).name}.png"
                    montage_png(Path(output["nifti"]), preview_png)
                    output["preview_png"] = str(preview_png) if preview_png.exists() else ""
                    if info.get("volumes", 0) <= 1:
                        preview_nifti = paths["previews"] / f"series-{index:03d}-{Path(output['stem']).name}_preview.nii.gz"
                        write_preview_volume(Path(output["nifti"]), preview_nifti)
                        output["preview_nifti"] = (
                            str(preview_nifti) if preview_nifti.exists() else ""
                        )
                    else:
                        output["preview_nifti"] = ""
                    outputs.append(output)
            except Exception as exc:
                conversion_error = str(exc)
                logger.warning(
                    "Series %s (%s) conversion failed: %s",
                    series.get("series_number"),
                    series.get("description", ""),
                    conversion_error,
                )

            entry = dict(series)
            entry.pop("files", None)
            entry["outputs"] = outputs
            entry["primary_output"] = _find_primary_output(outputs)
            entry["conversion_error"] = conversion_error
            converted.append(entry)

        # Private source-name map is admin-only and never rendered by the UI.
        for digest, source in private_map.items():
            private_map[digest] = str(source)
        chmod_private(paths["private"])
        atomic_write_json(paths["private"] / "source_map.json", private_map, mode=0o600)

        update_job(
            job_dir,
            expected_statuses={"created", "queued", "extracting", "mapping"},
            status="mapping",
            heartbeat=time.time(),
        )
        ruleset = Ruleset.load(project.rules_path)
        mapping = map_series(
            converted,
            ruleset,
            str(job["subject"]),
            str(job["session"]),
            project.bids_dir,
        )
        mapping_by_uid = {
            str(item.get("series_uid", "")): item for item in mapping["series"]
        }
        for entry in converted:
            entry["mapping"] = mapping_by_uid.get(
                str(entry.get("series_uid", "")),
                {
                    "action": "review",
                    "reason": "No mapping produced for this series.",
                    "target_path": "",
                    "suffix": "",
                },
            )
            # Keep the preview paths attached to the mapping entry for the UI.
            primary = entry.get("primary_output") or {}
            entry["mapping"]["primary_output"] = primary

        data_checks = evaluate_dicom_checks(converted, str(job["subject"]))
        atomic_write_json(paths["data_checks_json"], data_checks, mode=0o600)
        protocol_checks = evaluate_job_protocol(
            {"series": converted, "mapping_summary": mapping}, ruleset
        )
        atomic_write_json(paths["protocol_checks_json"], protocol_checks, mode=0o600)
        identity_facts = series_identity_facts(converted)
        identity_comparison = compare_with_history(
            identity_facts,
            load_identity_history(
                history_path(project.identity_dir, str(job["subject"]))
            ),
            str(job["session"]),
        )
        atomic_write_json(
            paths["identity_comparison_json"], identity_comparison, mode=0o600
        )
        # Raw patient IDs and instance lists are used only for checks, never
        # rendered in the RA-facing series table.
        for entry in converted:
            entry.pop("patient_id", None)
            entry.pop("instance_numbers", None)

        # T1 identity check (only when a T1w was mapped).
        t1_candidates = [
            Path(entry["primary_output"]["nifti"])
            for entry in converted
            if entry.get("mapping", {}).get("suffix") == "T1w"
            and entry.get("mapping", {}).get("action") in ("include", "flag_fail")
            and entry.get("primary_output", {}).get("nifti")
        ]
        identity = evaluate_identity(
            t1_candidates,
            project.bids_dir,
            str(job["subject"]),
            paths["private"] / "t1_identity",
            fsl_dir=fsl_dir,
            threshold_pass=float(identity_cfg.get("pass_threshold", 1.12)),
            threshold_warn=float(identity_cfg.get("warn_threshold", 1.08)),
            timeout_seconds=int(identity_cfg.get("timeout_seconds", 300)),
            downsample_mm=float(identity_cfg.get("downsample_mm", 2.0)),
            target_session=str(job.get("session") or ""),
            registration_engine=str(identity_cfg.get("registration_engine", "flirt")),
            elastix_python=str(external.get("elastix_python", "")),
        )
        identity_registry = load_identity_registry(
            project.identity_dir / f"{job['subject']}.json"
        )
        stored_hash = identity_registry.get(str(job["subject"]))
        new_hashes = sorted(
            {
                str(entry.get("identity_hash", ""))
                for entry in converted
                if entry.get("identity_hash")
            }
        )
        identity = _apply_stored_identity_key_check(
            identity, stored_hash, new_hashes
        )
        atomic_write_json(paths["identity_json"], identity.to_dict(), mode=0o600)

        within_cfg = (
            config.get("ingest", {}).get("within_session_identity", {})
            if isinstance(config, dict)
            else {}
        )
        within_result = None
        if bool(within_cfg.get("enabled", True)):
            within_result = evaluate_within_session_similarity(
                converted,
                paths["private"] / "within_session_identity",
                fsl_dir=fsl_dir,
                timeout_seconds=int(within_cfg.get("timeout_seconds", 180)),
                downsample_mm=float(within_cfg.get("downsample_mm", 3.0)),
                max_pairs=int(within_cfg.get("max_pairs", 12)),
            )
            atomic_write_json(
                paths["job"] / "within_session_identity.json",
                within_result,
                mode=0o600,
            )

        payload = {
            "subject": job["subject"],
            "session": job["session"],
            "created_by": job.get("created_by", ""),
            "mapping_summary": {
                "counts": mapping.get("counts", {}),
                "missing": mapping.get("missing", {}),
                "extra": mapping.get("extra", {}),
                "expected_ok": mapping.get("expected_ok", False),
                "strict_expected": mapping.get("strict_expected", False),
                "phase_encoding_policy": mapping.get("phase_encoding_policy", "warn"),
            },
            "series": converted,
        }
        atomic_write_json(paths["series_json"], payload, mode=0o600)

        update_job(
            job_dir,
            expected_statuses={"created", "queued", "extracting", "mapping"},
            status="review_ready",
            heartbeat=time.time(),
            series_count=len(converted),
            t1_status=identity.status,
            t1_best_score=identity.best_score,
            within_session_status=(
                within_result.get("status") if within_result else "disabled"
            ),
            data_check_status=data_checks["status"],
            data_check_reason="; ".join(
                data_checks.get("failures", []) + data_checks.get("warnings", [])
            )[:1000],
            error="",
        )

        # Review is already available. Update the disposable metadata index in a
        # detached process so another full header pass cannot delay review_ready.
        try:
            with open(
                paths["logs"] / "metadata_index.log", "a", encoding="utf-8"
            ) as index_log:
                subprocess.Popen(
                    [sys.executable, "-m", "neuconn_app.metadata_index_worker", str(job_dir)],
                    cwd=str(REPO_ROOT),
                    stdout=index_log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    env=os.environ.copy(),
                )
        except Exception as exc:
            logger.warning(
                "Detached metadata indexing could not start; legacy fallback remains: %s",
                exc,
            )
        logger.info("Job ready for review: %d series; T1=%s", len(converted), identity.status)
        return load_job(job_dir)
    except Exception as exc:
        logger.error("Ingest worker failed: %s", exc)
        logger.error(traceback.format_exc())
        try:
            update_job(
                job_dir,
                expected_statuses={"created", "queued", "extracting", "mapping"},
                status="failed",
                heartbeat=time.time(),
                error=str(exc)[:4000],
            )
        except JobError:
            logger.warning("Job status changed during failure handling; not overwriting it")
        raise


def main(argv: Optional[List[str]] = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        print("Usage: python -m neuconn_app.ingest_worker <job_dir>", file=sys.stderr)
        return 2
    try:
        run_job(Path(argv[0]))
    except Exception:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
