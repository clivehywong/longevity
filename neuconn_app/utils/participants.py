"""Guarded CSV/TSV merge-import for a project's BIDS participants table."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .paths import PathSafetyError, file_lock, normalize_subject_id, sha256_file


PARTICIPANT_ALIASES = {"participant_id", "participant", "subject", "subject_id", "id"}
GROUP_ALIASES = {"group", "grouping", "group_name", "arm", "condition"}


def participant_session_coverage(
    bids_dir: Path,
    subject: str,
    expected_sessions: Tuple[str, ...] = ("ses-01", "ses-02"),
) -> Dict[str, str]:
    """Return per-participant committed BIDS session indicators."""

    present = {
        session: (Path(bids_dir) / subject / session).is_dir()
        for session in expected_sessions
    }
    coverage = {
        session: "✅" if present[session] else "—"
        for session in expected_sessions
    }
    label = "Both sessions" if len(expected_sessions) == 2 else "All sessions"
    coverage[label] = "✅" if present and all(present.values()) else "—"
    return coverage


def group_summary(
    rows: List[Dict[str, Any]],
    bids_dir: Path,
    expected_sessions: Tuple[str, ...] = ("ses-01", "ses-02"),
) -> List[Dict[str, Any]]:
    """Return group sizes and committed BIDS session coverage per subject."""

    grouped: Dict[str, List[str]] = {}
    for row in rows:
        group = str(row.get("group", "") or "").strip() or "Unassigned"
        grouped.setdefault(group, []).append(str(row.get("participant_id", "")))
    total = len(rows)
    result = []
    complete_label = "Both sessions" if len(expected_sessions) == 2 else "All sessions"
    for group, subjects in sorted(grouped.items()):
        summary = {
            "Group": group,
            "Subjects": len(subjects),
        }
        for session in expected_sessions:
            summary[session] = sum(
                (Path(bids_dir) / subject / session).is_dir()
                for subject in subjects
            )
        summary[complete_label] = sum(
            all(
                (Path(bids_dir) / subject / session).is_dir()
                for session in expected_sessions
            )
            for subject in subjects
        ) if expected_sessions else 0
        summary["Percent"] = round(100.0 * len(subjects) / total, 1) if total else 0.0
        result.append(summary)
    return result


def _read_table(path: Path) -> Tuple[List[str], List[List[str]]]:
    if not Path(path).exists():
        return ["participant_id", "group"], []
    with open(path, "r", encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle, delimiter="\t"))
    if not rows:
        return ["participant_id", "group"], []
    return rows[0], rows[1:]


def _atomic_write(path: Path, header: List[str], rows: List[List[str]]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
            writer.writerow(header)
            writer.writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o664)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def _decode_upload(data: bytes, filename: str) -> Tuple[List[str], List[List[str]]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("The file must be UTF-8 encoded CSV or TSV.") from exc
    if not text.strip():
        raise ValueError("The uploaded file is empty.")
    delimiter = "\t" if str(filename).lower().endswith((".tsv", ".txt")) else ","
    if not str(filename).lower().endswith((".tsv", ".txt")):
        try:
            delimiter = csv.Sniffer().sniff(text[:4096], delimiters=",\t;").delimiter
        except csv.Error:
            pass
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [row for row in reader if any(str(cell).strip() for cell in row)]
    if not rows:
        raise ValueError("The uploaded file has no rows.")
    return rows[0], rows[1:]


def _canonical_headers(
    input_header: List[str], existing_header: List[str]
) -> Tuple[List[str], Dict[str, str], List[str]]:
    existing_by_lower = {str(name).lower(): str(name) for name in existing_header}
    canonical_input = []
    errors = []
    seen = set()
    for index, raw_name in enumerate(input_header):
        name = str(raw_name).strip()
        lower = name.lower()
        if lower in PARTICIPANT_ALIASES:
            canonical = "participant_id"
        elif lower in GROUP_ALIASES:
            canonical = existing_by_lower.get("group", "group")
        elif lower in existing_by_lower:
            canonical = existing_by_lower[lower]
        else:
            canonical = name
        if not canonical:
            errors.append(f"Column {index + 1} has an empty header.")
            continue
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", canonical):
            errors.append(
                f"Invalid column name {canonical!r}; use letters, digits, and underscores."
            )
            continue
        if canonical.lower() in seen:
            errors.append(f"Duplicate column after normalization: {canonical}")
        seen.add(canonical.lower())
        canonical_input.append(canonical)
    return canonical_input, existing_by_lower, errors


def _normalize_group(value: Any, known_groups: Dict[str, str]) -> str:
    group = re.sub(r"\s+", " ", str(value or "").strip())
    return known_groups.get(group.lower(), group)


def _normalize_gender(value: Any, existing_header: List[str]) -> str:
    text = str(value or "").strip()
    aliases = {
        "m": "M", "male": "M", "f": "F", "female": "F",
    }
    normalized = aliases.get(text.lower(), text)
    if "Gender" in existing_header or "gender" in existing_header:
        return normalized
    return text


def plan_participant_import(
    project: Any, data: bytes, filename: str
) -> Dict[str, Any]:
    """Validate and preview a merge/update without writing participants.tsv."""

    path = Path(project.bids_dir) / "participants.tsv"
    existing_header, existing_rows = _read_table(path)
    if "participant_id" not in existing_header:
        raise ValueError("The current participants.tsv has no participant_id column.")
    input_header, input_rows = _decode_upload(data, filename)
    canonical_input, _, errors = _canonical_headers(input_header, existing_header)
    if "participant_id" not in canonical_input:
        errors.append("Missing required participant_id column (or subject/subject_id alias).")
    group_column = next(
        (name for name in canonical_input if name.lower() == "group"), ""
    )
    if not group_column:
        errors.append("Missing required group column (or grouping/arm/condition alias).")

    output_header = list(existing_header)
    if not any(name.lower() == "group" for name in output_header):
        output_header.append("group")
    for name in canonical_input:
        if name and name not in output_header:
            output_header.append(name)

    existing = {}
    for row in existing_rows:
        padded = row + [""] * (len(existing_header) - len(row))
        existing[padded[existing_header.index("participant_id")]] = padded[: len(existing_header)]

    group_index = existing_header.index("group") if "group" in existing_header else -1
    known_groups = {
        str(row[group_index]).strip().lower(): str(row[group_index]).strip()
        for row in existing.values()
        if group_index >= 0 and str(row[group_index]).strip()
    }
    warnings = []
    changes = []
    seen_ids = set()

    if errors:
        return {
            "path": str(path),
            "source_sha256": sha256_file(path) if path.exists() else "",
            "header": output_header,
            "rows": [],
            "changes": [],
            "errors": errors,
            "warnings": warnings,
        }

    id_input_index = canonical_input.index("participant_id")
    group_input_index = canonical_input.index(group_column)
    for row_number, row in enumerate(input_rows, 2):
        padded = row + [""] * (len(canonical_input) - len(row))
        raw_id = padded[id_input_index].strip()
        try:
            participant_id = normalize_subject_id(raw_id, project.bids_dir)
        except PathSafetyError as exc:
            errors.append(f"Row {row_number}: {exc}")
            continue
        if participant_id in seen_ids:
            errors.append(f"Row {row_number}: duplicate participant {participant_id}.")
            continue
        seen_ids.add(participant_id)
        group = _normalize_group(padded[group_input_index], known_groups)
        if not group:
            errors.append(f"Row {row_number}: group is required for {participant_id}.")
            continue
        if group.lower() not in known_groups:
            warnings.append(f"{participant_id}: new group label {group!r}.")
            known_groups[group.lower()] = group

        values = {name: "" for name in output_header}
        if participant_id in existing:
            values.update(dict(zip(existing_header, existing[participant_id])))
        values["participant_id"] = participant_id
        output_group_column = next(name for name in output_header if name.lower() == "group")
        values[output_group_column] = group

        for input_index, name in enumerate(canonical_input):
            if name in ("participant_id", group_column):
                continue
            value = str(padded[input_index]).strip()
            if not value:
                continue  # Blank optional cells preserve existing values.
            if any(char in value for char in ("\t", "\r", "\n")):
                errors.append(
                    f"Row {row_number}: {name} contains a tab or newline."
                )
                continue
            if name.lower() == "age":
                try:
                    age = float(value)
                    if not 0 <= age <= 120:
                        raise ValueError
                    value = (
                        str(int(age)) if age.is_integer()
                        else format(age, "g")
                    )
                except ValueError:
                    errors.append(f"Row {row_number}: invalid Age {value!r}.")
                    continue
            if name.lower() in ("gender", "sex"):
                value = _normalize_gender(value, output_header)
                if value not in ("M", "F", "Other", "other", "O", "o"):
                    errors.append(
                        f"Row {row_number}: Gender/Sex must be M, F, or Other; got {value!r}."
                    )
                    continue
            values[name] = value

        old_values = dict(zip(existing_header, existing.get(participant_id, [])))
        changed_fields = {}
        for name in output_header:
            old = str(old_values.get(name, ""))
            new = str(values.get(name, ""))
            if old != new:
                changed_fields[name] = {"old": old, "new": new}
        if changed_fields:
            changes.append(
                {
                    "participant_id": participant_id,
                    "action": "update" if participant_id in existing else "add",
                    "fields": changed_fields,
                }
            )
        if participant_id not in existing:
            warnings.append(f"{participant_id}: new participant will be added.")

    final = {
        participant_id: dict(zip(existing_header, row))
        for participant_id, row in existing.items()
    }
    for change in changes:
        participant_id = change["participant_id"]
        values = final.get(participant_id, {name: "" for name in output_header})
        for name, change_values in change["fields"].items():
            values[name] = change_values["new"]
        final[participant_id] = values

    order = list(existing) + [
        change["participant_id"] for change in changes if change["action"] == "add"
    ]
    output_rows = [
        [str(final[participant_id].get(name, "")) for name in output_header]
        for participant_id in order
    ]
    return {
        "path": str(path),
        "source_sha256": sha256_file(path) if path.exists() else "",
        "header": output_header,
        "rows": output_rows,
        "changes": changes,
        "errors": errors,
        "warnings": sorted(set(warnings)),
    }


def apply_participant_import(
    project: Any, plan: Dict[str, Any], actor: str
) -> Dict[str, Any]:
    """Apply a previously previewed plan with concurrency check and backup."""

    if plan.get("errors"):
        raise ValueError("Resolve all import errors before applying.")
    if not plan.get("changes"):
        return {"changed": False, "backup": "", "added": 0, "updated": 0}
    path = Path(project.bids_dir) / "participants.tsv"
    with file_lock(Path(project.ingest_dir) / "locks" / "participants_import.lock"):
        current_hash = sha256_file(path) if path.exists() else ""
        if current_hash != str(plan.get("source_sha256", "")):
            raise ValueError(
                "participants.tsv changed after the preview. Upload and preview again."
            )
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        backup_dir = Path(project.backup_dir) / timestamp
        backup = ""
        if path.exists():
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup_path = backup_dir / "participants.tsv"
            backup_path.write_bytes(path.read_bytes())
            backup = str(backup_path)
        _atomic_write(path, list(plan["header"]), list(plan["rows"]))
        added = sum(1 for change in plan["changes"] if change["action"] == "add")
        updated = sum(1 for change in plan["changes"] if change["action"] == "update")
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "actor": actor,
            "added": added,
            "updated": updated,
            "backup": backup,
        }
        audit_path = Path(project.audit_dir) / "participants_import.jsonl"
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with open(audit_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    return {"changed": True, "backup": backup, "added": added, "updated": updated}
