"""Historical cross-session T1w identity comparisons."""

from __future__ import annotations

from itertools import combinations
from pathlib import Path
from typing import Any, Dict, List

from .t1_identity import compare_t1


def evaluate_cross_session_t1(
    bids_dir: Path,
    subject: str,
    work_dir: Path,
    fsl_dir: str,
    *,
    threshold_pass: float = 1.12,
    threshold_warn: float = 1.08,
    timeout_seconds: int = 300,
    downsample_mm: float = 2.0,
    registration_engine: str = "flirt",
    elastix_python: str = "",
) -> Dict[str, Any]:
    """Compare all T1w run combinations for every pair of sessions."""

    subject_dir = Path(bids_dir) / subject
    session_map: Dict[str, List[Path]] = {}
    for session_dir in sorted(subject_dir.glob("ses-*")):
        files = sorted(session_dir.glob("anat/*_T1w.nii.gz"))
        if files:
            session_map[session_dir.name] = files[:2]
    results = []
    for first_session, second_session in combinations(session_map, 2):
        pair_results = []
        for first in session_map[first_session]:
            for second in session_map[second_session]:
                work = (
                    Path(work_dir)
                    / f"{first_session}_vs_{second_session}"
                    / f"{first.stem}_vs_{second.stem}"
                )
                pair = compare_t1(
                    second,
                    first,
                    work,
                    fsl_dir=fsl_dir,
                    timeout_seconds=timeout_seconds,
                    downsample_mm=downsample_mm,
                    registration_engine=registration_engine,
                    elastix_python=elastix_python,
                )
                result = pair.to_dict()
                result.update(
                    {
                        "reference_session": first_session,
                        "candidate_session": second_session,
                        "reference_t1": str(first),
                        "candidate_t1": str(second),
                    }
                )
                pair_results.append(result)
        valid = [item for item in pair_results if item.get("score") is not None]
        best = max(valid, key=lambda item: item["score"]) if valid else None
        if best is None:
            status = "unavailable"
        elif best["score"] >= 1.98:
            status = "fail"
        elif best["score"] >= threshold_pass:
            status = "pass"
        elif best["score"] >= threshold_warn:
            status = "warn"
        else:
            status = "fail"
        results.append(
            {
                "reference_session": first_session,
                "candidate_session": second_session,
                "status": status,
                "best_score": best.get("score") if best else None,
                "duplicate_suspected": bool(best and best["score"] >= 1.98),
                "pairs": pair_results,
            }
        )
    status = "not_applicable"
    if results:
        if any(item["status"] == "fail" for item in results):
            status = "fail"
        elif any(item["status"] == "warn" for item in results):
            status = "warn"
        elif any(item["status"] == "unavailable" for item in results):
            status = "unavailable"
        else:
            status = "pass"
    return {
        "version": 1,
        "subject": subject,
        "status": status,
        "session_pairs": results,
        "threshold_pass": threshold_pass,
        "threshold_warn": threshold_warn,
        "registration_engine": registration_engine,
        "registration_resolution": (
            "full"
            if float(downsample_mm or 0.0) == 0
            else f"{float(downsample_mm):g}mm"
        ),
        "interpretation": (
            f"Committed session pairs were compared with rigid {registration_engine} + NMI. "
            "Results require review; no files or commit states are changed."
        ),
    }
