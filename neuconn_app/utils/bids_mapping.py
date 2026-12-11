"""Rule-based mapping of converted DICOM series to BIDS filenames."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from .paths import PathSafetyError, ensure_within, validate_label


ENTITY_ORDER = [
    "task",
    "acq",
    "ce",
    "dir",
    "run",
    "echo",
    "rec",
    "space",
]


class MappingError(ValueError):
    """Raised when a mapping cannot be built safely."""


@dataclass
class MappingRule:
    id: str
    match: Dict[str, Any] = field(default_factory=dict)
    target: Dict[str, Any] = field(default_factory=dict)
    action: str = "include"
    reason: str = ""
    run_group: Optional[str] = None
    label: Optional[str] = None


@dataclass
class Ruleset:
    version: int
    default_task: str
    phase_encoding_policy: str
    strict_expected: bool
    expected: Dict[str, int]
    rules: List[MappingRule]
    protocol: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> "Ruleset":
        with open(path, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
        rules = [
            MappingRule(
                id=str(item.get("id", f"rule-{idx}")),
                match=dict(item.get("match", {})),
                target=dict(item.get("target", {})),
                action=str(item.get("action", "include")),
                reason=str(item.get("reason", "")),
                run_group=item.get("run_group"),
                label=item.get("label"),
            )
            for idx, item in enumerate(data.get("rules", []))
        ]
        return cls(
            version=int(data.get("version", 1)),
            default_task=str(data.get("default_task", "rest")),
            phase_encoding_policy=str(data.get("phase_encoding_policy", "warn")),
            strict_expected=bool(data.get("strict_expected", False)),
            expected={str(k): int(v) for k, v in (data.get("expected", {}) or {}).items()},
            rules=rules,
            protocol=dict(data.get("protocol", {}) or {}),
        )


def _match_value(pattern: str, value: str) -> bool:
    try:
        return re.search(pattern, value or "") is not None
    except re.error:
        return False


def _rule_matches(rule: MappingRule, series: Dict[str, Any]) -> bool:
    match = rule.match
    if not match:
        return False
    if "series_description" in match:
        pattern = str(match["series_description"])
        text = str(series.get("description", ""))
        try:
            matched = re.search(pattern, text or "")
        except re.error:
            return False
        if matched is None:
            return False
        series["_match_groupdict"] = matched.groupdict()
    if "protocol_name" in match and not _match_value(
        str(match["protocol_name"]), str(series.get("protocol", ""))
    ):
        return False
    if "modality" in match and str(match["modality"]).lower() != str(
        series.get("modality", "")
    ).lower():
        return False
    if "image_type_contains" in match:
        needle = str(match["image_type_contains"]).upper()
        values = [str(v).upper() for v in series.get("image_type", [])]
        if not any(needle in value for value in values):
            return False
    if "description_regex_group" in match:
        # reserved for future use
        return False
    return True


def _select_primary_output(series: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    outputs = series.get("outputs") or []
    if not outputs:
        return None
    if len(outputs) == 1:
        return outputs[0]

    def score(output: Dict[str, Any]) -> Tuple[int, int]:
        sidecar = output.get("sidecar") or {}
        image_type = [str(v).upper() for v in sidecar.get("ImageType", [])]
        is_phase = any("PHASE" in v for v in image_type)
        is_magnitude = any("MAGNITUDE" in v for v in image_type)
        # Prefer magnitude, then non-phase.
        return (0 if is_magnitude else 1, 1 if is_phase else 0)

    return sorted(outputs, key=score)[0]


def _format_run(value: str, series: Dict[str, Any], rule: MappingRule) -> str:
    value = str(value)
    if value == "auto":
        return "auto"
    if value == "shell":
        shell = series.get("_match_groupdict", {}).get("shell")
        if shell is None:
            raise MappingError(f"Rule {rule.id} expected a shell token but none matched")
        return f"{int(shell):02d}"
    return value


def build_bids_filename(entities: Dict[str, str], suffix: str) -> str:
    parts = [f"sub-{validate_label(entities['sub'], 'subject')}"]
    if entities.get("ses"):
        parts.append(f"ses-{validate_label(entities['ses'], 'session')}")
    for key in ENTITY_ORDER:
        value = entities.get(key)
        if value:
            parts.append(f"{key}-{validate_label(str(value), key)}")
    parts.append(validate_label(suffix, "suffix"))
    return "_".join(parts)


def _result_label(mapped: Dict[str, Any]) -> str:
    suffix = mapped.get("suffix", "")
    if suffix == "T1w":
        return "T1w"
    if suffix == "T2w":
        return "T2w"
    if suffix == "bold":
        return f"task-{mapped.get('task', 'rest')}_bold"
    if suffix == "epi":
        return f"dir-{mapped.get('direction', '')}_epi"
    if suffix == "dwi":
        return "dwi"
    return suffix


def _sidecar_path(nifti_path: str) -> Optional[Path]:
    if not nifti_path:
        return None
    path = Path(nifti_path)
    if path.name.endswith(".nii.gz"):
        return path.parent / (path.name[: -len(".nii.gz")] + ".json")
    if path.name.endswith(".nii"):
        return path.parent / (path.name[: -len(".nii")] + ".json")
    return None


def _phase_warning(
    series: Dict[str, Any], mapped: Dict[str, Any], policy: str
) -> Tuple[str, bool]:
    if mapped.get("suffix") != "epi":
        return "", False
    sidecar = (mapped.get("primary_output") or {}).get("sidecar") or {}
    pe = str(sidecar.get("PhaseEncodingDirection", "") or "")
    direction = str(mapped.get("direction", "") or "")
    if not pe:
        message = f"fmap {direction} has no PhaseEncodingDirection in its sidecar."
        return message, policy == "block"
    # The legacy longevity labels are not derivable from the PE axis; flag the
    # inconsistency without silently renaming existing conventions.
    message = (
        f"fmap dir-{direction} has PhaseEncodingDirection={pe!r}. "
        "Verify this against the project's historical convention."
    )
    return message, policy == "block"


def map_series(
    series_list: List[Dict[str, Any]],
    ruleset: Ruleset,
    subject: str,
    session: str,
    bids_dir: Path,
) -> Dict[str, Any]:
    """Map series to BIDS targets. Does not write anything."""

    subject = validate_label(subject[4:] if subject.startswith("sub-") else subject, "subject")
    session = validate_label(session[4:] if session.startswith("ses-") else session, "session")
    bids_dir = Path(bids_dir)
    results: List[Dict[str, Any]] = []

    for series in series_list:
        primary = _select_primary_output(series)
        result: Dict[str, Any] = {
            "series_uid": series.get("series_uid", ""),
            "series_number": series.get("series_number"),
            "description": series.get("description", ""),
            "protocol": series.get("protocol", ""),
            "modality": series.get("modality", ""),
            "image_type": list(series.get("image_type", [])),
            "dicom_count": series.get("dicom_count", 0),
            "primary_output": primary or {},
            "action": "review",
            "reason": "No mapping rule matched; review manually.",
            "confidence": "low",
            "target": "",
            "target_path": "",
            "suffix": "",
            "modality_dir": "",
            "warnings": [],
            "rule_id": "",
            "run_group": None,
            "entities": {},
            "label": "",
            "identity_hash": series.get("identity_hash", ""),
        }

        for rule in ruleset.rules:
            if not _rule_matches(rule, series):
                continue
            result["rule_id"] = rule.id
            result["run_group"] = rule.run_group
            if rule.action in ("exclude", "unsupported"):
                result["action"] = rule.action
                result["reason"] = rule.reason or rule.action
                result["confidence"] = "high"
                result["label"] = rule.label or rule.id
                break
            if rule.action == "review" or not rule.target:
                result["action"] = "review"
                result["reason"] = rule.reason or "Rule requires manual review."
                result["confidence"] = "low"
                result["label"] = rule.label or rule.id
                break

            target = dict(rule.target)
            entities: Dict[str, str] = {"sub": subject, "ses": session}
            task = target.get("task")
            if task == "${default_task}":
                task = ruleset.default_task
            if task:
                entities["task"] = str(task)
            for key in ("acq", "dir", "echo", "rec", "space"):
                if target.get(key):
                    entities[key] = str(target[key])
            run_value = target.get("run")
            if run_value is not None:
                entities["run"] = _format_run(str(run_value), series, rule)

            result.update(
                {
                    "action": "include",
                    "reason": "",
                    "confidence": "high",
                    "suffix": str(target.get("suffix", "")),
                    "modality_dir": str(target.get("modality_dir", "")),
                    "task": str(task) if task else "",
                    "direction": str(target.get("dir", "")),
                    "entities": entities,
                    "run_auto": bool(run_value == "auto"),
                    "label": _result_label(
                        {
                            "suffix": str(target.get("suffix", "")),
                            "task": task or "",
                            "direction": target.get("dir", ""),
                        }
                    ),
                }
            )
            break

        results.append(result)

    # Assign auto run numbers per run_group, sorted by series number.
    auto_groups: Dict[str, List[Dict[str, Any]]] = {}
    for result in results:
        if result.get("run_auto"):
            auto_groups.setdefault(str(result.get("run_group") or result["rule_id"]), []).append(result)
    for group in auto_groups.values():
        group.sort(key=lambda item: (item.get("series_number") is None, item.get("series_number") or 0))
        for index, result in enumerate(group, 1):
            result["entities"]["run"] = f"{index:02d}"

    # Build filenames and detect duplicates/target collisions.
    seen: Dict[str, Dict[str, Any]] = {}
    for result in results:
        if result["action"] != "include":
            continue
        entities = result.get("entities", {})
        suffix = result.get("suffix")
        if not suffix or not entities:
            result["action"] = "review"
            result["reason"] = "Mapping rule produced no suffix/entities."
            result["confidence"] = "low"
            continue
        try:
            filename = build_bids_filename(entities, suffix)
        except PathSafetyError as exc:
            result["action"] = "review"
            result["reason"] = str(exc)
            result["confidence"] = "low"
            continue
        rel = Path(f"sub-{subject}") / f"ses-{session}" / result["modality_dir"] / filename
        try:
            ensure_within(bids_dir, bids_dir / rel)
        except PathSafetyError as exc:
            result["action"] = "review"
            result["reason"] = str(exc)
            result["confidence"] = "low"
            continue
        result["target"] = filename
        result["target_path"] = str(rel)
        if str(rel) in seen:
            result["action"] = "review"
            result["reason"] = f"Duplicate BIDS target: {rel}"
            result["confidence"] = "low"
        seen[str(rel)] = result

        if (bids_dir / rel).exists():
            result["target_exists"] = True
            result["warnings"].append("Target already exists; commit will refuse to overwrite.")
        warning, block = _phase_warning(series, result, ruleset.phase_encoding_policy)
        if warning:
            result["warnings"].append(warning)
            if block:
                result["action"] = "review"
                result["reason"] = warning

    # Expected-protocol checklist.
    counts: Dict[str, int] = {}
    for result in results:
        if result["action"] == "include":
            label = result.get("label") or ""
            counts[label] = counts.get(label, 0) + 1
    missing = {
        key: expected - counts.get(key, 0)
        for key, expected in ruleset.expected.items()
        if counts.get(key, 0) < expected
    }
    extra = {
        key: counts[key] - expected
        for key, expected in ruleset.expected.items()
        if counts.get(key, 0) > expected
    }

    return {
        "subject": f"sub-{subject}",
        "session": f"ses-{session}",
        "rules_version": ruleset.version,
        "series": results,
        "counts": counts,
        "missing": missing,
        "extra": extra,
        "expected_ok": not missing and not extra,
        "strict_expected": ruleset.strict_expected,
        "phase_encoding_policy": ruleset.phase_encoding_policy,
    }


def apply_non_bids_exclusions(
    series_list: List[Dict[str, Any]],
    ruleset: Ruleset,
    include_decisions: bool = False,
) -> int:
    """Mark known non-BIDS series excluded in an existing pending job.

    By default only unresolved series are changed. If include_decisions is true,
    prior Include/Flag Fail decisions are also changed to Exclude.
    """

    changed = 0
    for series in series_list:
        mapping = series.get("mapping", {})
        if mapping.get("action") in ("exclude", "unsupported"):
            continue
        if mapping.get("action", "review") != "review" and not include_decisions:
            continue
        for rule in ruleset.rules:
            if rule.action not in ("exclude", "unsupported"):
                continue
            if not _rule_matches(rule, series):
                continue
            mapping["action"] = rule.action
            mapping["reason"] = rule.reason or rule.action
            mapping["rule_id"] = rule.id
            mapping["label"] = rule.label or rule.id
            mapping["confidence"] = "high"
            changed += 1
            break
    return changed


def prepare_sidecar(
    source_json: Path,
    target_json: Path,
    task: Optional[str] = None,
    intended_for: Optional[List[str]] = None,
) -> None:
    """Copy a dcm2niix sidecar and inject/normalize BIDS fields."""

    data: Dict[str, Any] = {}
    if source_json and Path(source_json).exists():
        try:
            with open(source_json, "r", encoding="utf-8") as handle:
                data = json.load(handle) or {}
        except Exception:
            data = {}

    # Never carry patient identifiers into BIDS.
    for key in list(data):
        if str(key).lower().startswith("patient"):
            data.pop(key, None)
    data.pop("BidsGuess", None)

    if task:
        data.setdefault("TaskName", task)
    if intended_for is not None:
        data["IntendedFor"] = intended_for

    target_json = Path(target_json)
    target_json.parent.mkdir(parents=True, exist_ok=True)
    with open(target_json, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
        handle.write("\n")


def sidecar_for_nifti(nifti_path: str) -> Optional[Path]:
    return _sidecar_path(nifti_path)
