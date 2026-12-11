"""Within-session image similarity computed before BIDS commit."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from .series_verification import prepare_verification_volume
from .t1_identity import compare_t1


def _imaging_entries(series: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    result = []
    for entry in series:
        mapping = entry.get("mapping", {})
        primary = mapping.get("primary_output") or entry.get("primary_output") or {}
        if (
            mapping.get("action") in ("include", "flag_fail")
            and mapping.get("suffix") in ("T1w", "T2w", "bold", "dwi")
            and primary.get("nifti")
        ):
            item = dict(entry)
            item["_primary"] = primary
            result.append(item)
    return result


def build_within_session_plan(series: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Build same-modality and representative cross-modality comparisons."""

    entries = _imaging_entries(series)
    t1 = [entry for entry in entries if entry["mapping"].get("suffix") == "T1w"]
    t2 = [entry for entry in entries if entry["mapping"].get("suffix") == "T2w"]
    bold = [entry for entry in entries if entry["mapping"].get("suffix") == "bold"]
    dwi = [entry for entry in entries if entry["mapping"].get("suffix") == "dwi"]
    plan = []

    def add(candidate, reference, kind, modality):
        if candidate is reference:
            return
        plan.append(
            {
                "candidate": candidate,
                "reference": reference,
                "kind": kind,
                "modality": modality,
            }
        )

    for group, modality in ((t1, "T1w"), (dwi, "b0")):
        for candidate in group[1:]:
            add(candidate, group[0], "same_modality", modality)
    bold_by_task: Dict[str, List[Dict[str, Any]]] = {}
    for entry in bold:
        task = str(entry["mapping"].get("task") or "rest")
        bold_by_task.setdefault(task, []).append(entry)
    for task, group in bold_by_task.items():
        for candidate in group[1:]:
            add(candidate, group[0], "same_modality", f"BOLD-{task}")

    if t1:
        reference = t1[0]
        for candidate in t2:
            add(candidate, reference, "cross_modality", "T2w-T1w")
        for task, group in bold_by_task.items():
            add(group[0], reference, "cross_modality", f"BOLD-{task}-T1w")
        if dwi:
            add(dwi[0], reference, "cross_modality", "b0-T1w")
    return plan


def series_from_bids_session(bids_dir: Path, subject: str, session: str) -> List[Dict[str, Any]]:
    """Build the same planning structure used by ingest from committed BIDS."""

    from .protocol_checks import _bids_records

    entries = []
    for record in _bids_records(Path(bids_dir), subject, session):
        label = str(record.get("label", "") or "")
        suffix = label
        task = ""
        if label.endswith("_bold"):
            suffix = "bold"
            task = label[len("task:"):] if label.startswith("task:") else label[5:-5]
        elif label not in ("T1w", "T2w", "dwi"):
            continue
        sidecar = record.get("sidecar") or {}
        entries.append(
            {
                "series_number": sidecar.get("SeriesNumber"),
                "description": sidecar.get("SeriesDescription") or label,
                "primary_output": {
                    "nifti": record.get("nifti"),
                    "info": record.get("info") or {},
                    "sidecar": sidecar,
                },
                "mapping": {
                    "action": "include",
                    "suffix": suffix,
                    "task": task,
                    "label": label,
                    "target_path": record.get("target", ""),
                },
            }
        )
    return entries


def interpret_similarity(
    score: Any,
    *,
    modality: str = "",
    kind: str = "",
    threshold_pass: float = 1.12,
    threshold_warn: float = 1.08,
) -> str:
    """Return an RA-facing interpretation without inventing uncalibrated bands."""

    if score is None:
        return "Not available"
    value = float(score)
    is_t1 = str(modality) in ("T1w", "T1w-T1w") or kind == "cross_session"
    if is_t1:
        if value >= 1.98:
            return "Near-identical — possible duplicate, investigate"
        if value >= threshold_pass:
            return f"Supports same participant (≥ {threshold_pass})"
        if value >= threshold_warn:
            return f"Borderline ({threshold_warn}–{threshold_pass}); inspect overlay"
        return f"Low (< {threshold_warn}); possible mismatch"
    if kind == "same_modality":
        return "Higher = more similar; same-modality band not yet calibrated"
    return "Cross-modality: visual supporting evidence only; no threshold"


def evaluate_within_session_similarity(
    series: List[Dict[str, Any]],
    work_dir: Path,
    fsl_dir: str,
    *,
    timeout_seconds: int = 180,
    downsample_mm: float = 3.0,
    max_pairs: int = 12,
    registration_engine: str = "flirt",
    elastix_python: str = "",
) -> Dict[str, Any]:
    """Register and score planned pairs without imposing uncalibrated thresholds."""

    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for index, item in enumerate(build_within_session_plan(series)[:max_pairs], 1):
        candidate = item["candidate"]
        reference = item["reference"]
        candidate_path = Path(candidate["_primary"]["nifti"])
        reference_path = Path(reference["_primary"]["nifti"])
        pair_work = work_dir / f"pair-{index:03d}"
        try:
            candidate_volume = prepare_verification_volume(
                candidate_path, pair_work / "candidate"
            )
            reference_volume = prepare_verification_volume(
                reference_path, pair_work / "reference"
            )
            pair = compare_t1(
                candidate_volume,
                reference_volume,
                pair_work / "registration",
                fsl_dir=fsl_dir,
                timeout_seconds=timeout_seconds,
                downsample_mm=downsample_mm,
                registration_engine=registration_engine,
                elastix_python=elastix_python,
            )
            result = pair.to_dict()
        except Exception as exc:
            result = {
                "score": None,
                "status": "unavailable",
                "error": str(exc),
                "overlay": "",
            }
        result.update(
            {
                "kind": item["kind"],
                "modality": item["modality"],
                "candidate_description": candidate.get("description", ""),
                "candidate_series": candidate.get("series_number"),
                "reference_description": reference.get("description", ""),
                "reference_series": reference.get("series_number"),
                "candidate_target": candidate["mapping"].get("target_path", ""),
                "reference_target": reference["mapping"].get("target_path", ""),
            }
        )
        results.append(result)
    computed = [item for item in results if item.get("score") is not None]
    return {
        "version": 1,
        "registration_engine": registration_engine,
        "registration_resolution": (
            "full"
            if float(downsample_mm or 0.0) == 0
            else f"{float(downsample_mm):g}mm"
        ),
        "status": "computed" if computed else ("unavailable" if results else "not_applicable"),
        "pairs": results,
        "computed_pairs": len(computed),
        "unavailable_pairs": len(results) - len(computed),
        "interpretation": (
            "Within-session NMI is supporting evidence. No hard-fail threshold is "
            "applied until modality-specific calibration is available."
        ),
    }
