"""Sequence-level protocol checks for pending jobs and committed BIDS sessions.

The checks use converted NIfTI headers and sidecars, never image pixel data or
full DICOM rescans. They produce review issues; they do not change commit gates.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import nibabel as nib
import numpy as np

from .bids_mapping import Ruleset


def _issue(
    code: str,
    severity: str,
    label: str,
    message: str,
    *,
    expected: Any = None,
    observed: Any = None,
    target: str = "",
) -> Dict[str, Any]:
    return {
        "code": code,
        "category": "protocol",
        "severity": severity,
        "sequence": label,
        "message": message,
        "expected": expected,
        "observed": observed,
        "target": target,
    }


def _nifti_info(path: Path) -> Dict[str, Any]:
    try:
        image = nib.load(str(path))
        shape = list(image.shape)
        zooms = list(image.header.get_zooms())
        return {
            "shape": shape,
            "zooms": zooms,
            "volumes": int(shape[3]) if len(shape) > 3 else 1,
        }
    except Exception:
        return {}


def _sidecar_path(nifti_path: Path) -> Path:
    name = nifti_path.name
    if name.endswith(".nii.gz"):
        name = name[: -len(".nii.gz")]
    elif name.endswith(".nii"):
        name = name[: -len(".nii")]
    return nifti_path.parent / f"{name}.json"


def _read_sidecar(path: Path) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _gradient_length(path: Path, vector: bool = False) -> Optional[int]:
    if not path.exists():
        return None
    try:
        values = np.loadtxt(str(path), ndmin=1)
        if values.size == 0:
            return 0
        if vector and values.ndim > 1:
            return int(values.shape[-1])
        return int(values.size)
    except Exception:
        return None


def _label_from_bids_path(path: Path) -> str:
    stem = path.name[: -len(".nii.gz")] if path.name.endswith(".nii.gz") else path.stem
    suffix = stem.rsplit("_", 1)[-1]
    task = re.search(r"(?:^|_)task-([A-Za-z0-9]+)(?:_|$)", stem)
    direction = re.search(r"(?:^|_)dir-([A-Za-z0-9]+)(?:_|$)", stem)
    if suffix == "bold":
        return f"task-{task.group(1) if task else 'rest'}_bold"
    if suffix == "epi":
        return f"dir-{direction.group(1) if direction else ''}_epi"
    return suffix


def _job_records(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    records = []
    for entry in payload.get("series", []):
        mapping = entry.get("mapping", {})
        if mapping.get("action") not in ("include", "flag_fail"):
            continue
        primary = mapping.get("primary_output") or entry.get("primary_output") or {}
        records.append(
            {
                "label": str(mapping.get("label", "") or ""),
                "info": primary.get("info") or {},
                "sidecar": primary.get("sidecar") or {},
                "nifti": str(primary.get("nifti", "") or ""),
                "bval": str(primary.get("bval", "") or ""),
                "bvec": str(primary.get("bvec", "") or ""),
                "target": str(mapping.get("target_path", "") or ""),
            }
        )
    return records


def _bids_records(bids_dir: Path, subject: str, session: str) -> List[Dict[str, Any]]:
    session_dir = Path(bids_dir) / subject / session
    records = []
    for path in sorted(session_dir.rglob("*.nii.gz")):
        if not path.is_file():
            continue
        sidecar = _sidecar_path(path)
        records.append(
            {
                "label": _label_from_bids_path(path),
                "info": _nifti_info(path),
                "sidecar": _read_sidecar(sidecar),
                "nifti": str(path),
                "bval": str(sidecar.with_suffix(".bval")),
                "bvec": str(sidecar.with_suffix(".bvec")),
                "target": str(path.relative_to(bids_dir)),
            }
        )
    return records


def _count_issues(
    counts: Dict[str, int], ruleset: Ruleset
) -> List[Dict[str, Any]]:
    issues = []
    for label, expected in sorted(ruleset.expected.items()):
        observed = int(counts.get(label, 0))
        if observed < expected:
            issues.append(
                _issue(
                    "protocol_series_missing",
                    "fail",
                    label,
                    f"{label}: expected {expected} series, found {observed}.",
                    expected=expected,
                    observed=observed,
                )
            )
        elif observed > expected:
            issues.append(
                _issue(
                    "protocol_series_extra",
                    "warn",
                    label,
                    f"{label}: expected {expected} series, found {observed}.",
                    expected=expected,
                    observed=observed,
                )
            )
    return issues


def _sequence_issues(
    record: Dict[str, Any], ruleset: Ruleset
) -> List[Dict[str, Any]]:
    label = str(record.get("label", "") or "")
    if not label:
        return []
    sequence_rules = (ruleset.protocol.get("sequences", {}) or {}).get(label, {}) or {}
    info = record.get("info") or {}
    sidecar = record.get("sidecar") or {}
    issues = []

    expected_volumes = sequence_rules.get("volumes")
    observed_volumes = info.get("volumes")
    if expected_volumes is not None and observed_volumes is not None:
        if int(observed_volumes) != int(expected_volumes):
            issues.append(
                _issue(
                    "sequence_volume_mismatch",
                    str(sequence_rules.get("severity", "fail")),
                    label,
                    f"{label}: expected {int(expected_volumes)} volumes, "
                    f"found {int(observed_volumes)}.",
                    expected=int(expected_volumes),
                    observed=int(observed_volumes),
                    target=str(record.get("target", "")),
                )
            )

    expected_shape = sequence_rules.get("shape")
    observed_shape = list(info.get("shape") or [])[:3]
    if expected_shape and observed_shape and list(expected_shape) != observed_shape:
        issues.append(
            _issue(
                "sequence_geometry_mismatch",
                "fail",
                label,
                f"{label}: expected matrix {list(expected_shape)}, found {observed_shape}.",
                expected=list(expected_shape),
                observed=observed_shape,
                target=str(record.get("target", "")),
            )
        )

    expected_zooms = sequence_rules.get("voxel_size")
    observed_zooms = list(info.get("zooms") or [])[:3]
    if expected_zooms and len(observed_zooms) == 3:
        tolerance = float(sequence_rules.get("voxel_size_tolerance", 0.05))
        if any(
            abs(float(a) - float(b)) > tolerance
            for a, b in zip(expected_zooms, observed_zooms)
        ):
            issues.append(
                _issue(
                    "sequence_voxel_size_mismatch",
                    "fail",
                    label,
                    f"{label}: voxel size differs from protocol.",
                    expected=list(expected_zooms),
                    observed=observed_zooms,
                    target=str(record.get("target", "")),
                )
            )

    expected_tr = sequence_rules.get("tr")
    observed_tr = sidecar.get("RepetitionTime")
    if expected_tr is not None and observed_tr is not None:
        tolerance = float(sequence_rules.get("tr_tolerance", 0.001))
        if abs(float(observed_tr) - float(expected_tr)) > tolerance:
            issues.append(
                _issue(
                    "sequence_tr_mismatch",
                    "fail",
                    label,
                    f"{label}: expected TR {expected_tr}, found {observed_tr}.",
                    expected=expected_tr,
                    observed=observed_tr,
                    target=str(record.get("target", "")),
                )
            )

    expected_pe = sequence_rules.get("phase_encoding")
    observed_pe = sidecar.get("PhaseEncodingDirection")
    if expected_pe and observed_pe and str(observed_pe) != str(expected_pe):
        issues.append(
            _issue(
                "sequence_phase_encoding_mismatch",
                "fail",
                label,
                f"{label}: expected phase encoding {expected_pe}, found {observed_pe}.",
                expected=expected_pe,
                observed=observed_pe,
                target=str(record.get("target", "")),
            )
        )

    dwi_rules = ruleset.protocol.get("dwi", {}) or {}
    if label == "dwi" and bool(dwi_rules.get("require_gradients", True)):
        volumes = info.get("volumes")
        for kind in ("bval", "bvec"):
            raw_path = str(record.get(kind, "") or "")
            path = Path(raw_path) if raw_path else Path("")
            length = _gradient_length(path, vector=(kind == "bvec")) if raw_path else None
            if length is None:
                issues.append(
                    _issue(
                        "dwi_gradient_missing",
                        "fail",
                        label,
                        f"DWI is missing a readable .{kind} gradient file.",
                        expected="gradient file",
                        observed="missing",
                        target=str(record.get("target", "")),
                    )
                )
            elif volumes is not None and length != int(volumes):
                issues.append(
                    _issue(
                        "dwi_gradient_count_mismatch",
                        "fail",
                        label,
                        f"DWI .{kind} count ({length}) does not match NIfTI volumes "
                        f"({int(volumes)}).",
                        expected=int(volumes),
                        observed=length,
                        target=str(record.get("target", "")),
                    )
                )
    return issues


def _rule_label(rule: Any) -> str:
    target = rule.target or {}
    suffix = str(target.get("suffix", "") or "")
    if suffix == "bold":
        return f"task-{target.get('task', 'rest')}_bold"
    if suffix == "epi":
        return f"dir-{target.get('dir', '')}_epi"
    return suffix


def protocol_summary_rows(ruleset: Ruleset) -> List[Dict[str, Any]]:
    """Return the human-readable protocol defined by a project's ruleset."""

    rules_by_label = {}
    for rule in ruleset.rules:
        if rule.action == "include" and rule.target:
            rules_by_label.setdefault(_rule_label(rule), rule)

    rows = []
    sequence_config = ruleset.protocol.get("sequences", {}) or {}
    for label, count in ruleset.expected.items():
        config = sequence_config.get(label, {}) or {}
        rule = rules_by_label.get(label)
        checks = []
        if config.get("volumes") is not None:
            checks.append(f"{int(config['volumes'])} volumes")
        if config.get("shape"):
            checks.append("matrix " + "×".join(str(v) for v in config["shape"]))
        if config.get("voxel_size"):
            checks.append(
                "voxel size " + "×".join(str(v) for v in config["voxel_size"]) + " mm"
            )
        if config.get("tr") is not None:
            checks.append(f"TR {config['tr']} s")
        if config.get("phase_encoding"):
            checks.append(f"phase encoding {config['phase_encoding']}")
        if label == "dwi" and bool(
            (ruleset.protocol.get("dwi", {}) or {}).get("require_gradients", True)
        ):
            checks.append(".bval/.bvec required; count must match volumes")
        suffix = label
        if label.endswith("_bold"):
            suffix = label.replace("task-", "task-…_").replace("_bold", "_bold")
        rows.append(
            {
                "Sequence": str(config.get("description", label)),
                "BIDS label": label,
                "Required runs": int(count),
                "Scanner SeriesDescription": str(
                    (rule.match.get("series_description", "") if rule else "") or ""
                ),
                "BIDS output": suffix,
                "Checks": "; ".join(checks),
                "Notes": str(config.get("notes", "") or ""),
            }
        )
    return rows


def _result(issues: List[Dict[str, Any]]) -> Dict[str, Any]:
    status = "pass"
    if any(issue["severity"] == "fail" for issue in issues):
        status = "fail"
    elif issues:
        status = "warn"
    return {"status": status, "issues": issues}


def evaluate_job_protocol(payload: Dict[str, Any], ruleset: Ruleset) -> Dict[str, Any]:
    """Check a converted job before commit."""

    issues = []
    summary = payload.get("mapping_summary", {}) or {}
    for label, count in sorted((summary.get("missing") or {}).items()):
        expected = int(ruleset.expected.get(label, int(count)))
        observed = max(0, expected - int(count))
        issues.append(
            _issue(
                "protocol_series_missing",
                "fail",
                label,
                f"{label}: {int(count)} expected series missing.",
                expected=expected,
                observed=observed,
            )
        )
    for label, count in sorted((summary.get("extra") or {}).items()):
        expected = int(ruleset.expected.get(label, 0))
        issues.append(
            _issue(
                "protocol_series_extra",
                "warn",
                label,
                f"{label}: expected {expected} series, found {expected + int(count)}.",
                expected=expected,
                observed=expected + int(count),
            )
        )
    for record in _job_records(payload):
        issues.extend(_sequence_issues(record, ruleset))
    return _result(issues)


def evaluate_bids_protocol(
    bids_dir: Path, subject: str, session: str, ruleset: Ruleset
) -> Dict[str, Any]:
    """Check one committed session using BIDS headers and sidecars only."""

    records = _bids_records(Path(bids_dir), subject, session)
    counts: Dict[str, int] = {}
    for record in records:
        label = str(record.get("label", "") or "")
        counts[label] = counts.get(label, 0) + 1
    issues = _count_issues(counts, ruleset)
    for record in records:
        issues.extend(_sequence_issues(record, ruleset))
    return _result(issues)
