"""DICOM metadata consistency checks shown before BIDS commit."""

from __future__ import annotations

from typing import Any, Dict, List


def _digits(value: str) -> str:
    return "".join(ch for ch in str(value) if ch.isdigit()).lstrip("0")


def evaluate_dicom_checks(
    series: List[Dict[str, Any]], subject: str
) -> Dict[str, Any]:
    """Check patient, study, and instance consistency across a job.

    The output intentionally contains hashes/booleans rather than raw patient
    names or birth dates.
    """

    active_series = [
        item for item in series
        if item.get("mapping", {}).get("action") not in ("exclude", "unsupported")
    ]
    identity_hashes = sorted(
        {str(item.get("identity_hash", "")) for item in active_series if item.get("identity_hash")}
    )
    patient_ids = sorted(
        {str(item.get("patient_id", "")).strip() for item in active_series if item.get("patient_id")}
    )
    study_uids = sorted(
        {str(item.get("study_uid", "")) for item in active_series if item.get("study_uid")}
    )

    failures: List[str] = []
    warnings: List[str] = []
    instance_gaps: List[Dict[str, Any]] = []

    if len(identity_hashes) > 1:
        failures.append(
            "DICOM files contain more than one patient identity. "
            "This job may mix two subjects."
        )
    elif not identity_hashes:
        warnings.append(
            "DICOM headers do not contain patient identifiers; image-based checks are the fallback."
        )

    subject_digits = _digits(subject)
    subject_id_match = None
    if patient_ids:
        numeric_ids = [pid for pid in patient_ids if _digits(pid)]
        if numeric_ids:
            subject_id_match = all(
                subject_digits and _digits(pid) == subject_digits for pid in numeric_ids
            )
            if not subject_id_match:
                failures.append(
                    "DICOM PatientID does not match the target subject ID."
                )
        else:
            warnings.append(
                "DICOM PatientID is non-numeric; verify it against the subject record."
            )

    if len(study_uids) > 1:
        warnings.append(
            f"DICOM files contain {len(study_uids)} different StudyInstanceUIDs."
        )

    for item in active_series:
        numbers = sorted({int(n) for n in item.get("instance_numbers", [])})
        if len(numbers) > 1:
            expected = numbers[-1] - numbers[0] + 1
            if expected != len(numbers):
                missing_numbers = [
                    n for n in range(numbers[0], numbers[-1] + 1) if n not in numbers
                ]
                instance_gaps.append(
                    {
                        "series_number": item.get("series_number"),
                        "description": item.get("description", ""),
                        "missing_instances": len(missing_numbers),
                        "missing_numbers": missing_numbers[:100],
                    }
                )
                warnings.append(
                    f"Series {item.get('series_number')} ({item.get('description', '')}) "
                    f"has {len(missing_numbers)} missing DICOM instance(s): "
                    f"{', '.join(str(n) for n in missing_numbers[:12])}"
                    + ("…" if len(missing_numbers) > 12 else "")
                )

    status = "fail" if failures else ("warn" if warnings else "pass")
    return {
        "status": status,
        "failures": failures,
        "warnings": warnings,
        "identity_hashes": identity_hashes,
        "patient_identity_count": len(identity_hashes),
        "subject_id_match": subject_id_match,
        "study_uid_count": len(study_uids),
        "instance_gaps": instance_gaps,
    }
