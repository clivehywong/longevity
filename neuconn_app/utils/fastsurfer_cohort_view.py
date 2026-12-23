"""Read-only local cohort view for the adaptive FastSurfer workflow.

Stage 2b-i of the HPC-WORKFLOW lane.  **Read-only**: every function in this
module reads the local filesystem and the project metadata and never creates a
directory, never writes a file and never mutates any state.  The only imports
that could load a UI or a transport (``identity_cases`` / ``ingest_summary`` /
``ingest_jobs``, which transitively import ``streamlit``, ``subprocess`` and
``nibabel``) are performed **inside** :func:`_load_identity_cases`, so importing
this module never loads ``streamlit``, ``paramiko`` or ``subprocess``.

What this module owns
---------------------
* the per-session identity evidence hash that the FastSurfer approval ledger
  binds to (:func:`identity_evidence_for_session`);
* the ``identity_records`` list stage 2a's ``build_cohort_inventory`` consumes
  (:func:`build_identity_records`);
* the local exclusion list and the participants table
  (:func:`read_local_exclusions`, :func:`load_participant_rows`);
* the composed local inventory (:func:`build_local_inventory`).

Fail-closed rules
-----------------
* A broken ``identity_review.jsonl`` chain refuses every session; nothing is
  repaired and no session is silently approved.
* ``approved`` records never carry flags (stage 2a downgrades an approved record
  that still carries flags to ``review_required``); explanatory text goes into
  ``note``.
* An identity case whose status cannot be recognised is treated as blocking.
* Nothing here auto-approves anything: an explicit FastSurfer ledger approval is
  still required before a ``T1Input`` may be created.

Why the identity cases are not built by ``identity_cases.build_identity_cases``
directly
---------------------------------------------------------------------------
``build_identity_cases(project)`` with no summary calls ``build_ingest_summary``,
which writes the DICOM PatientName caches (``patient_name_cache.json`` /
``archive_patient_name_cache.json``) and the protocol-check caches.  A read-only
view may never write, so this module instead builds a **read-only** summary
(``identity_only=True`` with an explicitly supplied identity context, which
skips every cache write and every protocol check) and passes it to
``build_identity_cases(project, summary=...)``.
"""

from __future__ import annotations

import csv
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import identity_ledger
from .fastsurfer_approvals import (
    ServiceRefusal,
    canonical_json,
    hash_payload,
    refuse,
)
from .fastsurfer_spec import normalize_session_label, normalize_subject_label
from .fastsurfer_t1 import T1RunFile, enumerate_t1_runs, sha256_path
from .fastsurfer_workflow import CohortInventory, build_cohort_inventory

__all__ = [
    "identity_evidence_for_session",
    "build_identity_records",
    "read_local_exclusions",
    "bids_excluded_session_labels",
    "load_participant_rows",
    "build_local_inventory",
    "enumerate_session_t1",
]

_SUBJECT_LABEL_RE = re.compile(r"^sub-[A-Za-z0-9]+$")
_SESSION_LABEL_RE = re.compile(r"^ses-[A-Za-z0-9]+$")
_REF_RE = re.compile(r"\$\{(\w+)\}")

#: Safe, PII-free reason codes an ``identity_records`` entry may carry.
_BLOCKING_CODES: Tuple[str, ...] = (
    "identity_review_open",
    "identity_review_escalated",
    "identity_set_aside",
    "identity_evidence_stale",
    "identity_status_unrecognised",
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _require_label(value: Any, *, label: str, prefix: str) -> str:
    normaliser = normalize_subject_label if prefix == "sub-" else normalize_session_label
    text = normaliser(value)
    pattern = _SUBJECT_LABEL_RE if prefix == "sub-" else _SESSION_LABEL_RE
    if not text or not pattern.match(text):
        raise refuse(
            "cohort_view_label_invalid",
            f"{label} {text!r} must match {pattern.pattern}.",
            label=label,
            value=text,
        )
    return text


def _project_paths(project: Any) -> Tuple[Path, Path]:
    bids_dir = getattr(project, "bids_dir", None)
    if not bids_dir:
        raise refuse(
            "cohort_view_project_invalid",
            "the project exposes no bids_dir, so no local cohort view can be built.",
        )
    root = getattr(project, "root", None)
    return Path(bids_dir), Path(root) if root else Path(bids_dir).parent


def _expand_local(value: Any, *, context: Mapping[str, Any], label: str) -> str:
    """Expand ``${ref}``, ``~`` and environment variables in a local path."""

    text = _text(value)
    if not text:
        raise refuse("cohort_view_path_invalid", f"{label} is required.", label=label)
    for _ in range(10):
        replaced = _REF_RE.sub(
            lambda match: str(context.get(match.group(1), match.group(0))), text
        )
        if replaced == text:
            break
        text = replaced
    text = os.path.expandvars(os.path.expanduser(text))
    if "${" in text:
        raise refuse(
            "cohort_view_path_unresolved",
            f"{label} still contains an unresolved reference ({text!r}).",
            label=label,
            value=text,
        )
    return text


def _path_context(project: Any, config: Any) -> Dict[str, Any]:
    context: Dict[str, Any] = {}
    if isinstance(config, Mapping):
        paths = config.get("paths")
        if isinstance(paths, Mapping):
            for key, value in paths.items():
                if isinstance(value, str):
                    context[str(key)] = value
        root_value = config.get("project_root")
        if isinstance(root_value, str) and root_value:
            context["project_root"] = root_value
    if "project_root" not in context:
        _bids, root = _project_paths(project)
        context["project_root"] = str(root)
    return context


# ---------------------------------------------------------------------------
# Identity evidence
# ---------------------------------------------------------------------------


def _load_identity_cases(project: Any) -> Tuple[Dict[str, Any], ...]:
    """Build the current identity cases **read-only**.

    The heavy identity modules are imported here, never at module import time,
    so importing this module never loads ``streamlit`` or ``subprocess``.
    """

    try:
        from . import identity_cases as _identity_cases
        from . import ingest_summary as _ingest_summary
    except Exception as exc:  # noqa: BLE001 - an unavailable identity stack fails closed
        raise refuse(
            "identity_evidence_unavailable",
            f"the identity case machinery could not be imported: {exc}.",
        ) from exc

    try:
        history_names = getattr(_ingest_summary, "_history_patient_names", None)
        reference: Dict[Any, Any] = (
            dict(history_names(project)) if callable(history_names) else {}
        )
        summary = _ingest_summary.build_ingest_summary(
            project, identity_only=True, identity_context=({}, reference)
        )
        cases = _identity_cases.build_identity_cases(project, summary=summary)
    except ServiceRefusal:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed, never approve on error
        raise refuse(
            "identity_evidence_unavailable",
            f"the identity cases could not be built read-only: "
            f"{type(exc).__name__}: {exc}.",
        ) from exc
    return tuple(case for case in cases if isinstance(case, Mapping))


def _ledger_events(project: Any) -> Tuple[Dict[str, Any], ...]:
    try:
        events = identity_ledger.read_ledger(project)
    except Exception as exc:  # noqa: BLE001 - an unreadable ledger fails closed
        raise refuse(
            "identity_ledger_unverified",
            f"the identity review ledger could not be read: {exc}.",
        ) from exc
    return tuple(event for event in events if isinstance(event, Mapping))


def _latest_decisions(events: Sequence[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    latest: Dict[str, Dict[str, Any]] = {}
    for event in events:
        case_id = _text(event.get("case_id"))
        if case_id:
            latest[case_id] = dict(event)
    return latest


def _event_matches(event: Mapping[str, Any], *, subject: str, session: str) -> bool:
    if normalize_subject_label(event.get("subject")) != subject:
        return False
    raw_session = _text(event.get("session"))
    if not raw_session:
        return True  # a subject-wide event applies to every session
    return normalize_session_label(raw_session) == session


def _case_matches(case: Mapping[str, Any], *, subject: str, session: str) -> bool:
    if normalize_subject_label(case.get("subject")) != subject:
        return False
    raw_session = _text(case.get("session"))
    if not raw_session:
        return True  # a subject-level case can never be bypassed by a session label
    return normalize_session_label(raw_session) == session


def _evidence_for(
    project: Any,
    cases: Sequence[Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]],
    *,
    subject: str,
    session: str,
) -> Dict[str, Any]:
    decisions = _latest_decisions(events)
    matched = [
        dict(case) for case in cases if _case_matches(case, subject=subject, session=session)
    ]
    matched_ids = {_text(case.get("case_id")) for case in matched if _text(case.get("case_id"))}

    blocking: List[str] = []
    reasons: List[str] = []
    strong_conflict = False
    items: List[Dict[str, Any]] = []

    for case in matched:
        case_id = _text(case.get("case_id"))
        status = _text(case.get("status"))
        case_evidence = _text(case.get("evidence_sha"))
        latest = decisions.get(case_id, {})
        latest_decision = _text(latest.get("decision"))
        latest_evidence = _text(latest.get("evidence_sha"))
        items.append(
            {
                "case_id": case_id,
                "status": status,
                "historical": bool(case.get("historical")),
                "strong_conflict": bool(case.get("strong_conflict")),
                "case_evidence_sha": case_evidence,
                "latest_event_hash": _text(latest.get("event_hash")),
                "latest_decision": latest_decision,
                "latest_evidence_sha": latest_evidence,
            }
        )
        if status in ("open", "escalated"):
            blocking.append(
                "identity_review_open" if status == "open" else "identity_review_escalated"
            )
            strong_conflict = strong_conflict or bool(case.get("strong_conflict"))
            reasons.append(f"identity case {case_id} is {status}")
        elif status == "resolved_set_aside":
            blocking.append("identity_set_aside")
            reasons.append(f"identity case {case_id} was set aside")
        elif status == "resolved_same":
            if latest_decision == "escalate":
                blocking.append("identity_review_escalated")
                reasons.append(f"identity case {case_id} carries an escalate decision")
            elif case_evidence and latest_evidence and case_evidence != latest_evidence:
                blocking.append("identity_evidence_stale")
                reasons.append(
                    f"identity case {case_id} was decided against different evidence"
                )
        else:
            blocking.append("identity_status_unrecognised")
            reasons.append(f"identity case {case_id} has the unrecognised status {status!r}")

    for event in events:
        if not _event_matches(event, subject=subject, session=session):
            continue
        case_id = _text(event.get("case_id"))
        if case_id and case_id in matched_ids:
            continue
        items.append(
            {
                "case_id": case_id,
                "status": "",
                "historical": False,
                "strong_conflict": False,
                "case_evidence_sha": "",
                "latest_event_hash": _text(event.get("event_hash")),
                "latest_decision": _text(event.get("decision")),
                "latest_evidence_sha": _text(event.get("evidence_sha")),
            }
        )

    codes = tuple(sorted(set(code for code in blocking if code in _BLOCKING_CODES)))
    status = "review_required" if codes else "approved"
    payload = {
        "verify_ledger": True,
        "subject": subject,
        "session": session,
        "status": status,
        "strong_conflict": bool(strong_conflict),
        "evidence_items": sorted(items, key=canonical_json),
    }
    return {
        "identity_evidence_sha256": hash_payload(payload),
        "status": status,
        "strong_conflict": bool(strong_conflict),
        "flags": codes,
        "reasons": list(reasons),
        "identity_ledger_ok": True,
    }


def identity_evidence_for_session(project: Any, subject: str, session: str) -> Dict[str, Any]:
    """Return the canonical identity evidence of one session.

    The returned ``identity_evidence_sha256`` changes whenever the relevant
    identity evidence or decision changes and is unaffected by a later ledger
    append that concerns another subject.
    """

    subject_label = _require_label(subject, label="subject", prefix="sub-")
    session_label = _require_label(session, label="session", prefix="ses-")
    if not identity_ledger.verify_ledger(project):
        raise refuse(
            "identity_ledger_unverified",
            "the identity review ledger could not be verified; no session is treated "
            "as approved and nothing is repaired automatically.",
            subject=subject_label,
            session=session_label,
        )
    cases = _load_identity_cases(project)
    events = _ledger_events(project)
    return _evidence_for(
        project, cases, events, subject=subject_label, session=session_label
    )


def build_identity_records(
    project: Any,
    subject_sessions: Sequence[Tuple[str, str]],
    *,
    approval_lookup: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    """Build one stage-2a ``identity_records`` entry per ``(subject, session)``.

    ``flags`` is always ``()`` for an ``approved`` record: stage 2a downgrades an
    approved record that still carries flags to ``review_required``.  Only safe
    reason codes ever appear in ``flags``; human text goes into ``note``.
    """

    if isinstance(subject_sessions, (str, bytes)) or not isinstance(
        subject_sessions, Sequence
    ):
        raise refuse(
            "cohort_view_input_invalid",
            "subject_sessions must be a sequence of (subject, session) pairs.",
        )
    pairs: List[Tuple[str, str]] = []
    seen = set()
    for item in subject_sessions:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise refuse(
                "cohort_view_input_invalid",
                "every subject_sessions entry must be a (subject, session) pair.",
            )
        key = (
            _require_label(item[0], label="subject", prefix="sub-"),
            _require_label(item[1], label="session", prefix="ses-"),
        )
        if key in seen:
            continue
        seen.add(key)
        pairs.append(key)
    if not pairs:
        return []

    if not identity_ledger.verify_ledger(project):
        raise refuse(
            "identity_ledger_unverified",
            "the identity review ledger could not be verified; no identity record is "
            "produced.",
        )
    cases = _load_identity_cases(project)
    events = _ledger_events(project)

    records: List[Dict[str, Any]] = []
    for subject_label, session_label in pairs:
        evidence = _evidence_for(
            project, cases, events, subject=subject_label, session=session_label
        )
        approval_id = ""
        if approval_lookup is not None:
            try:
                approval_id = _text(approval_lookup(subject_label, session_label))
            except ServiceRefusal:
                raise
            except Exception as exc:  # noqa: BLE001 - a lookup failure fails closed
                raise refuse(
                    "cohort_view_approval_lookup_failed",
                    f"the approval lookup failed for {subject_label}/{session_label}: "
                    f"{exc}.",
                    subject=subject_label,
                    session=session_label,
                ) from exc
        records.append(
            {
                "subject": subject_label,
                "session": session_label,
                "status": evidence["status"],
                "flags": () if evidence["status"] == "approved" else tuple(evidence["flags"]),
                "approval_id": approval_id,
                "note": "; ".join(evidence["reasons"]),
            }
        )
    return records


# ---------------------------------------------------------------------------
# Exclusions
# ---------------------------------------------------------------------------


def _resolve_excluded_dir(project: Any, config: Any) -> Optional[Path]:
    """The local ``bids_excluded`` directory, or ``None``; never created."""

    bids_dir, _root = _project_paths(project)
    context = _path_context(project, config)
    paths = config.get("paths") if isinstance(config, Mapping) else None
    configured = paths.get("excluded_dir") if isinstance(paths, Mapping) else None
    if isinstance(configured, str) and configured.strip():
        candidate = Path(_expand_local(configured, context=context, label="paths.excluded_dir"))
        if candidate.is_dir():
            return candidate
    fallback = bids_dir.parent / "bids_excluded"
    if fallback.is_dir():
        return fallback
    return None


def _manifest_t1_sessions(excluded_dir: Path, bids_dir: Path) -> Dict[str, str]:
    """Session ids whose T1w run was moved out while the session dir remains.

    ``utils.bids.move_to_excluded`` records one ``exclusion_manifest.json`` entry
    per moved file with the BIDS-relative path in ``entry["file"]``.  Only an
    ``anat`` entry naming a ``*_T1w.nii`` / ``*_T1w.nii.gz`` file counts: a
    fieldmap or functional exclusion must never exclude a T1 session.

    Excluding the whole session by default even when one of several runs was
    moved is deliberate: silently averaging only the remaining runs would drop
    an excluded run from provenance and could reclassify a two-run session as a
    single-run session. Proceeding with remaining runs requires an explicit
    pilot include and, if one run remains, a single-run exception.
    """

    try:
        from .bids import load_exclusion_manifest
    except Exception as exc:  # noqa: BLE001 - an unavailable helper fails closed
        raise refuse(
            "cohort_exclusion_manifest_invalid",
            f"the exclusion manifest reader could not be imported: {exc}.",
        ) from exc
    try:
        entries = load_exclusion_manifest(excluded_dir)
    except Exception as exc:  # noqa: BLE001 - a corrupt manifest is never ignored
        raise refuse(
            "cohort_exclusion_manifest_invalid",
            f"the exclusion manifest under {excluded_dir} could not be read: {exc}.",
            path=str(excluded_dir),
        ) from exc
    if not isinstance(entries, (list, tuple)):
        raise refuse(
            "cohort_exclusion_manifest_invalid",
            f"the exclusion manifest under {excluded_dir} is not a list of entries.",
            path=str(excluded_dir),
        )

    found: Dict[str, str] = {}
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            continue
        relative = str(entry.get("file", "") or "").strip()
        if not relative:
            continue
        parts = relative.split("/")
        if len(parts) != 4 or parts[2] != "anat":
            continue
        subject_label = normalize_subject_label(parts[0])
        session_label = normalize_session_label(parts[1])
        if not _SUBJECT_LABEL_RE.match(subject_label) or not _SESSION_LABEL_RE.match(
            session_label
        ):
            continue
        name = parts[3]
        if "_T1w" not in name or not name.endswith((".nii", ".nii.gz")):
            continue
        session_dir = bids_dir / subject_label / session_label
        if not session_dir.is_dir():
            continue  # the session is not present, so the dir rule already covers it
        if (bids_dir / relative).exists():
            continue  # the file is back in BIDS; nothing was excluded
        found[f"{subject_label}/{session_label}"] = "bids_excluded_t1_manifest"
    return found


def bids_excluded_session_labels(project: Any, config: Any) -> Dict[str, str]:
    """Map every locally excluded label to why it is excluded.

    Keys are ``sub-X/ses-Y`` where the session is determinable and the bare
    ``sub-X`` when a whole subject directory was moved out without any session
    directory inside it.  Values are ``"bids_excluded_subject_dir"``,
    ``"bids_excluded_session_dir"`` or ``"bids_excluded_t1_manifest"``.  This is
    read-only and exists so the UI can label a session *Excluded* even when
    ``CohortEntry`` only carries ``cohort_session_absent``.
    """

    bids_dir, _root = _project_paths(project)
    excluded_dir = _resolve_excluded_dir(project, config)
    if excluded_dir is None:
        return {}

    labels: Dict[str, str] = {}
    for subject_dir in sorted(excluded_dir.glob("sub-*")):
        if not subject_dir.is_dir():
            continue
        subject_label = normalize_subject_label(subject_dir.name)
        if not _SUBJECT_LABEL_RE.match(subject_label):
            continue
        bids_subject = bids_dir / subject_label
        session_dirs = [
            entry for entry in sorted(subject_dir.glob("ses-*")) if entry.is_dir()
        ]
        if not bids_subject.is_dir():
            emitted = False
            for session_dir in session_dirs:
                session_label = normalize_session_label(session_dir.name)
                if not _SESSION_LABEL_RE.match(session_label):
                    continue
                labels[f"{subject_label}/{session_label}"] = (
                    "bids_excluded_subject_dir"
                )
                emitted = True
            if not emitted:
                labels[subject_label] = "bids_excluded_subject_dir"
            continue
        for session_dir in session_dirs:
            session_label = normalize_session_label(session_dir.name)
            if not _SESSION_LABEL_RE.match(session_label):
                continue
            if not (bids_subject / session_label).is_dir():
                labels[f"{subject_label}/{session_label}"] = "bids_excluded_session_dir"

    for session_id, reason in _manifest_t1_sessions(excluded_dir, bids_dir).items():
        labels.setdefault(session_id, reason)
    return labels


def read_local_exclusions(project: Any, config: Any) -> Tuple[str, ...]:
    """Return the local ``sub-X`` / ``sub-X/ses-Y`` exclusion strings.

    The exclusion directory is read only; it is never created and never
    modified.  Three rules apply:

    * an ``bids_excluded/sub-X`` directory that is **not** in the BIDS tree emits
      the whole-subject ``sub-X``;
    * an ``bids_excluded/sub-X/ses-Y`` directory whose session is **not** in the
      BIDS tree emits ``sub-X/ses-Y``;
    * an ``exclusion_manifest.json`` entry naming an ``anat`` ``*_T1w`` file that
      is no longer in the BIDS tree while the session directory still is emits
      ``sub-X/ses-Y``, so a session whose T1w run was moved out is refused as
      ``cohort_subject_excluded`` instead of being included and failing later
      with ``t1_runs_absent``.

    A subject or session that is present in **both** directories is treated as
    present, so a stale ``bids_excluded`` entry left behind after data was moved
    back never silently drops live data.  A manifest entry for a non-``anat`` or
    non-``_T1w`` file (a fieldmap or a functional run) never excludes a T1
    session, and a single-file manifest entry never emits a whole-subject
    exclusion.
    """

    bids_dir, _root = _project_paths(project)
    excluded_dir = _resolve_excluded_dir(project, config)
    if excluded_dir is None:
        return ()

    emitted: set = set()
    for subject_dir in sorted(excluded_dir.glob("sub-*")):
        if not subject_dir.is_dir():
            continue
        subject_label = normalize_subject_label(subject_dir.name)
        if not _SUBJECT_LABEL_RE.match(subject_label):
            continue
        bids_subject = bids_dir / subject_label
        if not bids_subject.is_dir():
            emitted.add(subject_label)
        for session_dir in sorted(subject_dir.glob("ses-*")):
            if not session_dir.is_dir():
                continue
            session_label = normalize_session_label(session_dir.name)
            if not _SESSION_LABEL_RE.match(session_label):
                continue
            if not (bids_subject / session_label).is_dir():
                emitted.add(f"{subject_label}/{session_label}")
    emitted.update(_manifest_t1_sessions(excluded_dir, bids_dir))
    return tuple(sorted(emitted))


# ---------------------------------------------------------------------------
# Participants
# ---------------------------------------------------------------------------


def _participant_value(row: Mapping[str, Any], keys: Sequence[str]) -> str:
    for key in keys:
        if key in row:
            value = _text(row.get(key))
            if value:
                return value
    return ""


def load_participant_rows(
    bids_root: Any, *, participants_path: Optional[Any] = None
) -> List[Dict[str, Any]]:
    """Read the participants table of a local BIDS root, read-only.

    Only ``participant_id``, ``session`` and ``group`` are emitted: no other
    column of the participants table (age, sex, ...) ever leaves this function.
    """

    root = Path(bids_root)
    source: Optional[Path] = None
    if participants_path is not None:
        source = Path(participants_path)
        if not source.is_file():
            raise refuse(
                "cohort_participants_unreadable",
                f"the supplied participants table {source} does not exist.",
                path=str(source),
            )
    else:
        for name, _delimiter in (("participants.tsv", "\t"), ("participants.csv", ",")):
            candidate = root / name
            if candidate.is_file():
                source = candidate
                break

    rows: List[Dict[str, Any]] = []
    if source is not None:
        delimiter = "\t" if source.suffix.lower() == ".tsv" else ","
        try:
            with source.open("r", encoding="utf-8", newline="") as handle:
                reader = csv.DictReader(handle, delimiter=delimiter)
                parsed = [dict(item) for item in reader]
        except (OSError, UnicodeDecodeError, csv.Error) as exc:
            raise refuse(
                "cohort_participants_unreadable",
                f"the participants table at {source} could not be read: {exc}.",
                path=str(source),
            ) from exc
        for index, row in enumerate(parsed):
            raw_subject = _participant_value(row, ("participant_id", "subject", "sub"))
            if not raw_subject:
                continue
            subject_label = normalize_subject_label(raw_subject)
            if not _SUBJECT_LABEL_RE.match(subject_label):
                raise refuse(
                    "cohort_row_invalid",
                    f"participants row {index} names the unsafe participant id "
                    f"{raw_subject!r}; only { _SUBJECT_LABEL_RE.pattern } is accepted.",
                    index=index,
                    value=raw_subject,
                )
            raw_session = _participant_value(row, ("session", "session_id", "ses"))
            session_label = ""
            if raw_session:
                session_label = normalize_session_label(raw_session)
                if not _SESSION_LABEL_RE.match(session_label):
                    raise refuse(
                        "cohort_row_invalid",
                        f"participants row {index} names the unsafe session "
                        f"{raw_session!r}; only { _SESSION_LABEL_RE.pattern } is accepted.",
                        index=index,
                        value=raw_session,
                    )
            group = _participant_value(row, ("group", "Group", "intervention", "arm"))
            rows.append(
                {
                    "participant_id": subject_label,
                    "session": session_label,
                    "group": group or "unspecified",
                }
            )
        return rows

    if not root.is_dir():
        raise refuse(
            "cohort_participants_unreadable",
            f"the BIDS root {root} does not exist, so no participants table and no "
            "subject directory can be read.",
            path=str(root),
        )
    for subject_dir in sorted(root.glob("sub-*")):
        if not subject_dir.is_dir():
            continue
        subject_label = normalize_subject_label(subject_dir.name)
        if not _SUBJECT_LABEL_RE.match(subject_label):
            continue
        rows.append(
            {"participant_id": subject_label, "session": "", "group": "unspecified"}
        )
    return rows


# ---------------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------------


def _session_pairs(bids_root: Path, rows: Sequence[Mapping[str, Any]]) -> List[Tuple[str, str]]:
    pairs: List[Tuple[str, str]] = []
    seen = set()
    for row in rows:
        subject_label = _text(row.get("participant_id"))
        session_label = _text(row.get("session"))
        if session_label:
            candidates = [session_label]
        else:
            subject_dir = bids_root / subject_label
            candidates = (
                sorted(entry.name for entry in subject_dir.glob("ses-*") if entry.is_dir())
                if subject_dir.is_dir()
                else []
            )
        for candidate in candidates:
            key = (subject_label, candidate)
            if key in seen:
                continue
            seen.add(key)
            pairs.append(key)
    return pairs


def build_local_inventory(
    project: Any,
    config: Any,
    *,
    pilot_includes: Sequence[Mapping[str, Any]] = (),
    require_two_sessions: bool = True,
    participants_path: Optional[Any] = None,
) -> CohortInventory:
    """Build the local cohort inventory from the real project state."""

    if not isinstance(config, Mapping):
        raise refuse(
            "cohort_view_input_invalid", "a configuration mapping is required."
        )
    bids_dir, _root = _project_paths(project)
    rows = load_participant_rows(bids_dir, participants_path=participants_path)
    pairs = _session_pairs(bids_dir, rows)
    records = build_identity_records(project, pairs)
    exclusions = read_local_exclusions(project, config)
    return build_cohort_inventory(
        bids_root=bids_dir,
        participants=rows,
        exclusions=exclusions,
        identity_records=records,
        pilot_includes=tuple(pilot_includes),
        subject_column="participant_id",
        session_column="session",
        group_column="group",
        require_two_sessions=require_two_sessions,
    )


def enumerate_session_t1(
    project: Any,
    subject: str,
    session: str,
    *,
    hash_file: Optional[Callable[[Path], str]] = sha256_path,
) -> Tuple[T1RunFile, ...]:
    """Enumerate and hash the T1w runs of one local session (read-only)."""

    bids_dir, _root = _project_paths(project)
    return enumerate_t1_runs(
        bids_root=bids_dir,
        subject=_require_label(subject, label="subject", prefix="sub-"),
        session=_require_label(session, label="session", prefix="ses-"),
        hash_file=hash_file,
    )
