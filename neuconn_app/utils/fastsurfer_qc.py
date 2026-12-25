"""FastSurfer QC verdict for segmentation and surface evidence.

Stage 2a of the HPC-WORKFLOW lane.  Pure model plus two file-safe local
helpers; no HPC connection, no container, no subprocess.

Rules
-----
* a missing required file is a **fail**;
* a stats text that cannot be parsed, that carries ``nan`` / ``inf``, or whose
  measure carries **no unit at all**, is a **fail**;
* ``CortexVol`` outside 200-650 mL and ``MeanThickness`` outside 1.5-3.5 mm are
  **review** findings.  These two ranges are **project operational review
  ranges**, chosen to make a human look at an unusual value; they are not
  biological cut-offs and they never exclude a subject automatically;
* range and unit checks run **per stats file**, so an outlier in one file is
  never masked by a normal value for the same measure in another file; each
  finding's message and details label the source ``file`` (bare ``stats_values``
  are checked as one supplied mapping);
* ``act_hsvs_ready`` is true only when the surface stage is complete, the full
  default :data:`HSVS_FINAL_FILES` set is present and nothing failed.  A
  caller may add files to the required set but may never shrink it: a reduced
  set is refused.

Provenance of the default file sets
-----------------------------------
The names come from the FastSurfer **2.6.1** "Output Files" documentation
(segmentation module table and surface module table):
https://deep-mi.org/FastSurfer/stable/overview/OUTPUT_FILES.html

A local 2.6.1 subject directory was **not** available when these sets were
written, so they are a documented default contract derived from the published
documentation and were not cross-checked against a real output tree.  The
``# Measure`` line format was subsequently cross-checked against real FastSurfer
2.6.1 smoke output, which writes five fields (``name, short, DESCRIPTION, value,
unit``); ``parse_stats_measures`` accepts that form as well as the legacy
four-field form.  Parsed measures are looked up by the ``short`` field (for
example ``CortexVol`` and ``MeanThickness``); the first ``name`` field is kept
as an attribute.  Upstream numeric fields are expected to use ``%g`` / ``%f``
formatting without thousands separators.  A caller that has a real tree may
pass a **larger** ``required_files`` set.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .fastsurfer_refusals import WorkflowRefused, workflow_refuse as _refuse
from .fastsurfer_spec import FastSurferError, boundary

__all__ = [
    "QC_PASS",
    "QC_REVIEW",
    "QC_FAIL",
    "SEG_INTERMEDIATE_FILES",
    "HSVS_FINAL_FILES",
    "CORTEX_VOLUME_RANGE_ML",
    "MEAN_THICKNESS_RANGE_MM",
    "FINAL_STAGES",
    "QcFinding",
    "QcReport",
    "parse_stats_measures",
    "evaluate_fastsurfer_qc",
    "list_subject_files",
    "read_subject_stats",
]

QC_PASS = "pass"
QC_REVIEW = "review"
QC_FAIL = "fail"

#: Stages whose required set is the full final set.
FINAL_STAGES: Tuple[str, ...] = ("final", "surf")

#: Files the **segmentation** stage must have written before a surface stage
#: may be evaluated.  Source: FastSurfer 2.6.1 "Output Files", segmentation
#: module table.
SEG_INTERMEDIATE_FILES: Tuple[str, ...] = (
    "mri/aparc.DKTatlas+aseg.deep.mgz",
    "mri/aseg.auto_noCCseg.mgz",
    "mri/mask.mgz",
    "mri/orig.mgz",
    "mri/rawavg.mgz",
    "stats/aseg+DKT.stats",
)

#: Files a **final** (segmentation + surface) subject directory must contain
#: before it may be called ready for an ACT-HSVS five-tissue-type build.
#: Source: FastSurfer 2.6.1 "Output Files", surface module table.
HSVS_FINAL_FILES: Tuple[str, ...] = (
    "mri/aparc.DKTatlas+aseg.mapped.mgz",
    "mri/aseg.mgz",
    "mri/wmparc.DKTatlas.mapped.mgz",
    "surf/lh.white",
    "surf/rh.white",
    "surf/lh.pial",
    "surf/rh.pial",
    "surf/lh.thickness",
    "surf/rh.thickness",
    "label/lh.aparc.DKTatlas.mapped.annot",
    "label/rh.aparc.DKTatlas.mapped.annot",
    "stats/aseg.stats",
    "stats/lh.aparc.DKTatlas.mapped.stats",
    "stats/rh.aparc.DKTatlas.mapped.stats",
)

#: Project operational review range for cortical volume, in millilitres.
#: NOT a biological cut-off: a value outside it asks for a human look.
CORTEX_VOLUME_RANGE_ML: Tuple[float, float] = (200.0, 650.0)

#: Project operational review range for mean cortical thickness, in millimetres.
#: NOT a biological cut-off: a value outside it asks for a human look.
MEAN_THICKNESS_RANGE_MM: Tuple[float, float] = (1.5, 3.5)

_MEASURE_LINE_RE = re.compile(r"^#\s*Measure\s+(?P<body>.*)$")
_MEASURE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_NON_FINITE_TOKENS = ("nan", "inf", "-inf", "+inf", "infinity")


@dataclass(frozen=True)
class QcFinding:
    """One QC observation."""

    code: str
    severity: str
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.severity not in (QC_PASS, QC_REVIEW, QC_FAIL):
            raise FastSurferError(f"unknown QC severity {self.severity!r}.")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class QcReport:
    """The QC verdict for one stage's evidence."""

    stage: str
    status: str
    findings: Tuple[QcFinding, ...] = ()
    act_hsvs_ready: bool = False
    required_files: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "findings", tuple(self.findings))
        object.__setattr__(self, "required_files", tuple(self.required_files))

    @property
    def missing_files(self) -> Tuple[str, ...]:
        return tuple(
            str(finding.details.get("file", ""))
            for finding in self.findings
            if finding.code == "qc_missing_file"
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage": self.stage,
            "status": self.status,
            "findings": [finding.to_dict() for finding in self.findings],
            "act_hsvs_ready": self.act_hsvs_ready,
            "required_files": list(self.required_files),
        }


def parse_stats_measures(text: str) -> Dict[str, Dict[str, Any]]:
    """Parse ``# Measure`` lines in both legacy and real FastSurfer formats.

    Accepts both the legacy four-field form
    ``# Measure <name>, <short>, <value>, <unit>`` and the FastSurfer 2.6.1
    five-field form
    ``# Measure <name>, <short>, <description>, <value>, <unit>``.  Fields are
    taken from the right so a description may itself contain commas.

    The returned mapping is keyed by the ``short`` field (field 2), which is
    what real output uses for measures such as ``CortexVol`` and
    ``MeanThickness``; the first ``name`` field is preserved as the entry's
    ``name`` attribute.  Upstream numeric fields are expected to use ``%g`` /
    ``%f`` formatting without thousands separators.  An empty short name is
    refused.

    Raises:
        WorkflowRefused: when a ``# Measure`` line is malformed, its short name
            is empty, its value is not a finite number, or its unit is empty.
            A parse failure is a QC **fail**, never a silently skipped measure.
    """

    measures: Dict[str, Dict[str, Any]] = {}
    for line_number, raw in enumerate(str(text).splitlines(), start=1):
        line = raw.strip()
        if not line.startswith("#"):
            continue
        if not line.lstrip("#").strip().startswith("Measure"):
            continue
        match = _MEASURE_LINE_RE.match(line)
        parts = (
            [part.strip() for part in match.group("body").split(",")]
            if match is not None
            else []
        )
        if (
            match is None
            or len(parts) < 4
            or not _MEASURE_NAME_RE.match(parts[0])
            or not parts[1]
        ):
            raise _refuse(
                "qc_parse_failed",
                f"stats line {line_number} is not a parseable Measure line: "
                f"{raw!r}.",
                line=raw,
                line_number=line_number,
            )
        name = parts[0]
        short = parts[1]
        unit = parts[-1]
        value_text = parts[-2]
        if value_text.lower() in _NON_FINITE_TOKENS:
            raise _refuse(
                "qc_non_finite",
                f"measure {short!r} carries the non-finite value {value_text!r}.",
                measure=short,
                value=value_text,
            )
        try:
            value = float(value_text)
        except (TypeError, ValueError) as exc:
            raise _refuse(
                "qc_parse_failed",
                f"measure {short!r} has a non-numeric value {value_text!r}.",
                measure=short,
                value=value_text,
            ) from exc
        if value != value or value in (float("inf"), float("-inf")):
            raise _refuse(
                "qc_non_finite",
                f"measure {short!r} is not finite.",
                measure=short,
                value=value_text,
            )
        if not unit:
            raise _refuse(
                "qc_unit_missing",
                f"measure {short!r} declares no unit; a unitless measure cannot be "
                "compared with a review range.",
                measure=short,
                line=raw,
            )
        measures[short] = {
            "name": name,
            "short": short,
            "value": value,
            "unit": unit,
        }
    return measures


def _numeric(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    if text.lower() in _NON_FINITE_TOKENS:
        return float("nan")
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _required_set(stage: str, required_files: Optional[Sequence[str]]) -> Tuple[str, ...]:
    default = HSVS_FINAL_FILES if stage in FINAL_STAGES else SEG_INTERMEDIATE_FILES
    if required_files is None:
        return default
    supplied = tuple(str(item).strip() for item in required_files)
    if stage in FINAL_STAGES:
        missing = [name for name in HSVS_FINAL_FILES if name not in supplied]
        if missing:
            raise _refuse(
                "qc_required_files_reduced",
                "a caller may add required files but may never remove a default "
                f"final file; missing: {missing}.",
                stage=stage,
                missing=missing,
            )
    return supplied


#: Canonical unit of a measure supplied as a bare number in ``stats_values``.
#: A unit is **required** for ``CortexVol`` and ``MeanThickness``: a missing or
#: unexpected unit on either of them is a QC failure.  A measure this checker
#: does not evaluate (any other name) is recorded with an empty unit and is
#: simply not range-checked -- an unknown measure never produces a finding.
_DEFAULT_MEASURE_UNITS: Mapping[str, str] = {"CortexVol": "mm^3", "MeanThickness": "mm"}


def _file_details(
    details: Dict[str, Any], source_file: Optional[str]
) -> Dict[str, Any]:
    if source_file is None:
        return details
    return {"file": source_file, **details}


def _file_message(message: str, source_file: Optional[str]) -> str:
    return message if source_file is None else f"{source_file}: {message}"


def _collect_measures(
    stats_texts: Optional[Mapping[str, str]],
    stats_values: Optional[Mapping[str, Any]],
    findings: List[QcFinding],
) -> Dict[str, Dict[str, Any]]:
    measures: Dict[str, Dict[str, Any]] = {}
    for name, text in (stats_texts or {}).items():
        try:
            parsed = parse_stats_measures(text)
        except WorkflowRefused as exc:
            for refusal in exc.refusals:
                findings.append(
                    QcFinding(
                        code=refusal.code,
                        severity=QC_FAIL,
                        message=f"{name}: {refusal.message}",
                        details={"file": name, **dict(refusal.details)},
                    )
                )
            continue
        _check_cortex_volume(parsed, findings, source_file=name)
        _check_mean_thickness(parsed, findings, source_file=name)
        measures.update(parsed)
    supplied: Dict[str, Dict[str, Any]] = {}
    for name, raw in (stats_values or {}).items():
        measure_name = str(name)
        value = _numeric(raw)
        if value is None:
            findings.append(
                QcFinding(
                    code="qc_parse_failed",
                    severity=QC_FAIL,
                    message=f"stat {measure_name!r} is not a number.",
                    details={"measure": measure_name, "value": str(raw)},
                )
            )
            continue
        if value != value or value in (float("inf"), float("-inf")):
            findings.append(
                QcFinding(
                    code="qc_non_finite",
                    severity=QC_FAIL,
                    message=f"stat {measure_name!r} is not finite.",
                    details={"measure": measure_name, "value": str(raw)},
                )
            )
            continue
        supplied[measure_name] = {
            "name": measure_name,
            "value": value,
            "unit": _DEFAULT_MEASURE_UNITS.get(measure_name, ""),
            "short": measure_name,
        }
    _check_cortex_volume(supplied, findings)
    _check_mean_thickness(supplied, findings)
    measures.update(supplied)
    return measures


def _check_cortex_volume(
    measures: Mapping[str, Dict[str, Any]],
    findings: List[QcFinding],
    *,
    source_file: Optional[str] = None,
) -> None:
    cortex = measures.get("CortexVol")
    if cortex is None:
        return
    unit = str(cortex.get("unit", "")).strip()
    if not unit:
        findings.append(
            QcFinding(
                code="qc_unit_missing",
                severity=QC_FAIL,
                message=_file_message(
                    "CortexVol declares no unit; the review range is defined in "
                    "millilitres and an unknown unit is never silently converted.",
                    source_file,
                ),
                details=_file_details({"measure": "CortexVol"}, source_file),
            )
        )
        return
    if unit not in ("mm^3", "mm3"):
        findings.append(
            QcFinding(
                code="qc_unit_unexpected",
                severity=QC_FAIL,
                message=_file_message(
                    f"CortexVol is reported in {unit!r}; the review range is defined "
                    "in millilitres and an unknown unit is never silently converted.",
                    source_file,
                ),
                details=_file_details(
                    {"measure": "CortexVol", "unit": unit}, source_file
                ),
            )
        )
        return
    millilitres = float(cortex["value"]) / 1000.0
    if not (CORTEX_VOLUME_RANGE_ML[0] <= millilitres <= CORTEX_VOLUME_RANGE_ML[1]):
        findings.append(
            QcFinding(
                code="qc_cortex_volume_out_of_range",
                severity=QC_REVIEW,
                message=_file_message(
                    f"CortexVol {millilitres:.1f} mL is outside the project "
                    f"operational review range {CORTEX_VOLUME_RANGE_ML[0]}-"
                    f"{CORTEX_VOLUME_RANGE_ML[1]} mL; this is a review flag, not an "
                    "automatic exclusion and not a biological cut-off.",
                    source_file,
                ),
                details=_file_details(
                    {
                        "measure": "CortexVol",
                        "value_ml": millilitres,
                        "range_ml": list(CORTEX_VOLUME_RANGE_ML),
                    },
                    source_file,
                ),
            )
        )


def _check_mean_thickness(
    measures: Mapping[str, Dict[str, Any]],
    findings: List[QcFinding],
    *,
    source_file: Optional[str] = None,
) -> None:
    thickness = measures.get("MeanThickness")
    if thickness is None:
        return
    unit = str(thickness.get("unit", "")).strip()
    if not unit:
        findings.append(
            QcFinding(
                code="qc_unit_missing",
                severity=QC_FAIL,
                message=_file_message(
                    "MeanThickness declares no unit; the review range is defined "
                    "in millimetres.",
                    source_file,
                ),
                details=_file_details({"measure": "MeanThickness"}, source_file),
            )
        )
        return
    if unit != "mm":
        findings.append(
            QcFinding(
                code="qc_unit_unexpected",
                severity=QC_FAIL,
                message=_file_message(
                    f"MeanThickness is reported in {unit!r}; the review range is "
                    "defined in millimetres.",
                    source_file,
                ),
                details=_file_details(
                    {"measure": "MeanThickness", "unit": unit}, source_file
                ),
            )
        )
        return
    value = float(thickness["value"])
    if not (MEAN_THICKNESS_RANGE_MM[0] <= value <= MEAN_THICKNESS_RANGE_MM[1]):
        findings.append(
            QcFinding(
                code="qc_mean_thickness_out_of_range",
                severity=QC_REVIEW,
                message=_file_message(
                    f"MeanThickness {value:.2f} mm is outside the project operational "
                    f"review range {MEAN_THICKNESS_RANGE_MM[0]}-"
                    f"{MEAN_THICKNESS_RANGE_MM[1]} mm; this is a review flag, not an "
                    "automatic exclusion and not a biological cut-off.",
                    source_file,
                ),
                details=_file_details(
                    {
                        "measure": "MeanThickness",
                        "value_mm": value,
                        "range_mm": list(MEAN_THICKNESS_RANGE_MM),
                    },
                    source_file,
                ),
            )
        )


@boundary("spec_field_invalid", "evaluate_fastsurfer_qc")
def evaluate_fastsurfer_qc(
    *,
    stage: str,
    present_files: Sequence[str],
    stats_texts: Optional[Mapping[str, str]] = None,
    stats_values: Optional[Mapping[str, Any]] = None,
    required_files: Optional[Sequence[str]] = None,
    surf_complete: bool = False,
) -> QcReport:
    """Evaluate segmentation / surface QC evidence.

    Range and unit checks run per supplied stats file, with findings labelled by
    the source file; bare ``stats_values`` are checked as one supplied mapping.

    Raises:
        WorkflowRefused: when a caller tries to shrink the default final
            required file set (``qc_required_files_reduced``).
    """

    required = _required_set(stage, required_files)
    present = {str(item).strip() for item in present_files}
    findings: List[QcFinding] = []

    for name in required:
        if name not in present:
            findings.append(
                QcFinding(
                    code="qc_missing_file",
                    severity=QC_FAIL,
                    message=f"required file {name!r} is missing.",
                    details={"file": name},
                )
            )

    _collect_measures(stats_texts, stats_values, findings)

    status = QC_PASS
    if any(finding.severity == QC_FAIL for finding in findings):
        status = QC_FAIL
    elif any(finding.severity == QC_REVIEW for finding in findings):
        status = QC_REVIEW

    # act_hsvs_ready ALWAYS requires the full default final set, whatever the
    # caller passed, and never survives a failure.
    default_missing = [name for name in HSVS_FINAL_FILES if name not in present]
    act_hsvs_ready = bool(
        stage in FINAL_STAGES
        and surf_complete
        and status != QC_FAIL
        and not default_missing
    )

    return QcReport(
        stage=stage,
        status=status,
        findings=tuple(findings),
        act_hsvs_ready=act_hsvs_ready,
        required_files=required,
    )


def list_subject_files(subject_dir: Any) -> Tuple[str, ...]:
    """List the relative file names of a local FastSurfer subject directory."""

    root = Path(subject_dir)
    if not root.is_dir():
        raise _refuse(
            "qc_missing_file",
            f"subject directory {root} does not exist.",
            path=str(root),
        )
    return tuple(
        path.relative_to(root).as_posix()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    )


def read_subject_stats(
    subject_dir: Any, *, stats_files: Sequence[str] = ()
) -> Dict[str, str]:
    """Read the stats files of a local subject directory as text."""

    root = Path(subject_dir)
    wanted = tuple(stats_files) or tuple(
        name for name in HSVS_FINAL_FILES if name.startswith("stats/")
    )
    texts: Dict[str, str] = {}
    for name in wanted:
        path = root / name
        if not path.is_file():
            continue
        try:
            texts[name] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise _refuse(
                "qc_parse_failed",
                f"stats file {name!r} could not be read as text: {exc}.",
                file=name,
            ) from exc
    return texts
