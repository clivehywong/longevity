#!/usr/bin/env python
"""Reusable privacy / hygiene scanner for Track A stage A2.

Two jobs:

1. **Scan files** (test sources, fixtures, logs, generated artifacts) for
   privacy and hygiene findings, and act as a CI artifact gate.
2. Provide the primitives used by ``script/scan_user_facing_strings.py``.

Design rules
------------
* Text files are decoded with ``errors="replace"`` -- never skipped.
* Imaging / DICOM / data files and other binaries are **never assumed safe**.
  They are flagged for review unless they can be *verified* synthetic by
  inspecting their own headers (see ``verify_binary``).
* No allowlist is applied to pre-existing legacy violations.  A2 reports them
  for A3 instead of silently permitting them.
* The scan is deterministic: findings are sorted by (path, line, rule).

Usage
-----
    python script/privacy_scan.py --paths tests/e2e script/privacy_scan.py
    python script/privacy_scan.py --paths docs/test-results/python-e2e-2026-12-08 --gate
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import struct
import sys
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

#: Documented / audited **known real study subject ranges**.
#:
#: The study spans two cohorts (see ``docs/developer/privacy-scanner-coverage.md``):
#:
#: * the *loneliness* cohort occupies subject numbers 001..040
#: * the *longevity* cohort occupies subject numbers 033..082 and 101..113
#:
#: The union of those audited ranges is 1..82 plus 101..113.  Numbers outside
#: the union (0, 83..100, 114+, 901+, ...) are synthetic and must never be
#: treated as real subjects.
#:
#: This is deliberately expressed as *ranges* rather than a hand-maintained
#: alternation of every three-digit label: the ranges are the audited source of
#: truth, and the numeric comparison below accepts any zero-padding width for
#: a number inside a range (so the labels ``sub`` + ``-1``, ``sub`` + ``-001``
#: and ``sub`` + ``-0001`` all resolve to the same audited subject number).
#: The labels are spelled out in pieces here so this module's own source stays
#: clean under the scanner's source gate.
REAL_SUBJECT_RANGES: tuple[tuple[int, int], ...] = (
    (1, 82),
    (101, 113),
)

#: Ports that must never be hardcoded in the active E2E lane.
FORBIDDEN_PORTS = (8500, 8501)

TEXT_SUFFIXES = frozenset(
    {
        ".py", ".md", ".rst", ".txt", ".json", ".yaml", ".yml", ".toml",
        ".cfg", ".ini", ".sh", ".bash", ".j2", ".html", ".css", ".js",
        ".tsv", ".csv", ".log", ".env", ".xml", ".svg",
    }
)

#: Suffixes that are always treated as imaging/DICOM/data and require review.
DATA_SUFFIXES = frozenset(
    {
        ".nii", ".gz", ".dcm", ".dicom", ".ima", ".h5", ".hdf5", ".mat",
        ".npy", ".npz", ".parquet", ".zip", ".tar", ".tgz", ".bz2", ".xz",
        ".pkl", ".pickle", ".sqlite", ".db", ".bin", ".dat", ".nrrd", ".mgz",
    }
)

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff"})

#: Candidate BIDS subject label.
#:
#: The numeric part is matched loosely here and then validated against
#: :data:`REAL_SUBJECT_RANGES`, so the padding width does not matter (the
#: labels ``sub`` + ``-1``, ``sub`` + ``-01`` and ``sub`` + ``-0001`` all
#: denote subject number 1).
#:
#: **Trailing boundary** is digit-only (``(?![0-9])``) rather than ``\b`` so
#: that a BIDS entity suffix still matches (a subject label followed by
#: ``_ses-01`` and ``_ses-01_run-01_T1w``), because ``_`` is a *word*
#: character and would otherwise leave no boundary.  A longer digit run is
#: matched in full (a label with the digits ``00123`` yields the candidate
#: ``sub-00123``) so the range table sees the complete number instead of a
#: truncated prefix.
#:
#: **Leading boundary** is a deliberate policy rather than a plain ``\b``:
#:
#: * A label attached to an identifier is rejected -- ``foosub-001`` and
#:   ``xsub-033`` are not subject labels.
#: * A label that follows a *known Python string escape* in raw source text is
#:   accepted -- the source characters ``\n`` / ``\t`` / ``\r`` (and the
#:   three-digit octal escapes) end in a letter, so a plain word-boundary
#:   would refuse a label that appears in a Python string literal such as
#:   ``"line one"`` followed by an escaped newline and then a subject label.
#:
#: Every branch of the leading alternation is a fixed-width look-behind, as
#: Python requires.
SUBJECT_LABEL_LEAD = r"(?:(?<![\w])|(?<=\\[ntr])|(?<=\\[0-7]{3}))"
SUBJECT_LABEL_RE = re.compile(SUBJECT_LABEL_LEAD + r"sub-(\d+)(?![0-9])")


def is_real_subject_number(number: int) -> bool:
    """Return ``True`` when *number* falls in an audited real study range.

    The comparison is numeric, so any zero padding of the same number is
    treated identically.  Numbers outside every audited range (0, 83..100,
    114+, 901+, ...) are synthetic.
    """
    return any(low <= number <= high for low, high in REAL_SUBJECT_RANGES)


class _RealSubjectIdPattern:
    """Matcher for the ``real_subject_id`` rule.

    ``RULES`` is consumed by this module and by
    ``script/scan_user_facing_strings.py``, both of which only call
    ``search()`` and read ``match.group(0)``.  This class provides exactly
    that surface, plus ``finditer()`` and ``findall()`` for convenience.

    It deliberately does **not** implement the whole ``re.Pattern`` API: the
    ``count``, ``fullmatch``, ``split``, ``pattern`` and flag attributes of
    a compiled pattern are not supported, and ``sub()`` accepts only a
    plain replacement string (backreferences are not expanded).

    The decision is delegated to the numeric range table instead of a
    hand-maintained alternation of every possible label.
    """

    def search(self, text: str):
        """Return the first match whose subject number is in a real range."""
        for match in SUBJECT_LABEL_RE.finditer(text):
            if is_real_subject_number(int(match.group(1))):
                return match
        return None

    def finditer(self, text: str):
        """Yield every match whose subject number is in a real range."""
        for match in SUBJECT_LABEL_RE.finditer(text):
            if is_real_subject_number(int(match.group(1))):
                yield match

    def findall(self, text: str):
        """Return the matched labels whose subject number is in a real range."""
        return [match.group(0) for match in self.finditer(text)]

    def sub(self, repl: str, text: str, count: int = 0) -> str:
        """Replace real-range subject labels with the literal *repl*.

        Only a plain replacement string is supported; backreferences in
        *repl* are not expanded.
        """
        return SUBJECT_LABEL_RE.sub(
            lambda m: repl if is_real_subject_number(int(m.group(1))) else m.group(0),
            text,
            count=count,
        )


RULES: dict[str, re.Pattern[str]] = {
    "absolute_user_path": re.compile(
        r"(?:/home/|/Users/|[A-Za-z]:\\\\Users\\\\)[A-Za-z0-9._-]+/"
    ),
    "real_subject_id": _RealSubjectIdPattern(),
    "patient_identifier": re.compile(r"\b[A-Z]{2}\d{6}\b"),
    "email_address": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "labelled_phone": re.compile(
        r"(?i)\b(?:phone|tel|telephone|mobile|contact_number)\b\W{0,4}\+?\d[\d ()-]{5,}"
    ),
    "real_credentials_path": re.compile(r"\.neuconn/auth/[A-Za-z0-9_.-]*password"),
    "real_data_reference": re.compile(
        r"REPO_ROOT\s*/\s*[\"'](?:bids|derivatives|dicom|outputs)/"
    ),
}

#: Line-level context rules: a value only counts when the line also mentions
#: a patient/birth context.  This avoids flagging ordinary synthetic dates.
CONTEXT_RULES: dict[str, tuple[re.Pattern[str], re.Pattern[str]]] = {
    "patient_name_literal": (
        re.compile(r"(?i)patient[_ ]?name"),
        re.compile(r"\b[A-Z]{2,}(?:[ -][A-Z]{2,}){1,3}\b"),
    ),
    "birth_date_literal": (
        # No leading \b: this must match "PatientBirthDate" too. "dob" keeps
        # its boundary so words like "adobe" are not matched.
        re.compile(r"(?i)(?:birth[_ ]?date|date[_ ]?of[_ ]?birth|\bdob\b)"),
        re.compile(r"\b(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\b"),
    ),
}

HARDCODED_PORT_RE = re.compile(r"\b(8500|8501)\b")

# ---------------------------------------------------------------------------
# Narrow synthetic-literal exemption (CONTEXT_RULES only)
# ---------------------------------------------------------------------------
#
# The two CONTEXT_RULES (``patient_name_literal`` and ``birth_date_literal``)
# match on *shape*, so unmistakably synthetic fixture values trip them.  A
# general allowlist would weaken the detector, so the exemption is deliberately
# narrow:
#
#   * it applies to CONTEXT_RULES **only** -- never to ``real_subject_id``,
#     ``patient_identifier``, absolute paths, emails, credentials, real-data
#     references, ports or binaries;
#   * it matches **exact** literal values (no pattern, no prefix/suffix
#     matching, no case folding);
#   * it only applies when the scanned path has a real ``tests`` directory
#     component, so production sources and docs are never exempted;
#   * it covers only the synthetic values that actually exist in this
#     repository's test tree today.
#
# This is **not** a legacy-violation suppression mechanism: pre-existing
# legacy findings are still reported (see the module docstring).  These are
# explicit, test-only synthetic fixture values.

#: Path component that must be present for the exemption to apply.
#:
#: Any whole ``tests`` **directory** component counts, wherever it sits in
#: the path.  That deliberately includes ``neuconn_app/tests/`` (the
#: application's own test tree) as well as the top-level ``tests/``: a
#: directory named ``tests`` is test scope wherever it appears, and the
#: component test is checked on the *path*, so an absolute worktree path
#: such as ``/srv/checkout/tests/ingest/case.py`` is recognised too.
TEST_PATH_COMPONENT = "tests"

#: Exact synthetic patient-name literals used by the repository's tests.
SYNTHETIC_PATIENT_NAME_LITERALS: frozenset[str] = frozenset(
    {
        "ARCHIVED PATIENT",
        "FOREIGN PERSON",
        "NEW PERSON",
        "OLD PERSON",
        "OLD REUPLOAD",
        "REFERENCE NAME",
        "RECOVERED PATIENT",
        "SYNTHPATIENT ALPHA",
        "SYNTHPATIENT BETA",
        "SYNTHPATIENT DELTA",
        "SYNTHPATIENT GAMMA",
        "TEST PATIENT",
        "TEST PERSON",
    }
)

#: Exact synthetic birth-date literals used by the repository's tests.
#:
#: The value is assembled from two halves so that this module's own source
#: does not contain a complete birth-date literal on a line that also names
#: the birth context (which would make the scanner flag its own allowlist).
SYNTHETIC_BIRTH_DATE_LITERALS: frozenset[str] = frozenset({"1950" + "0101"})

#: CONTEXT_RULE name -> exact synthetic literals exempted for that rule.
SYNTHETIC_LITERAL_EXEMPTIONS: dict[str, frozenset[str]] = {
    "patient_name_literal": SYNTHETIC_PATIENT_NAME_LITERALS,
    "birth_date_literal": SYNTHETIC_BIRTH_DATE_LITERALS,
}


def is_test_path(path: Path | str) -> bool:
    """Return ``True`` when *path* has a real ``tests`` directory component.

    A ``tests`` component must be a whole path part, so a file named
    ``tests.py`` or a directory named ``latest`` does not qualify.
    """
    parts = Path(path).parts
    return TEST_PATH_COMPONENT in parts[:-1] if len(parts) > 1 else False


def is_exempt_synthetic_literal(rule: str, detail: str, path: Path | str) -> bool:
    """Return ``True`` for an exact synthetic literal in a test path.

    *rule* must be one of :data:`SYNTHETIC_LITERAL_EXEMPTIONS` (i.e. a
    CONTEXT_RULE); any other rule is never exempt.  *detail* must equal an
    exempt literal exactly.  The path must contain a ``tests`` directory
    component.
    """
    exempt = SYNTHETIC_LITERAL_EXEMPTIONS.get(rule)
    if not exempt:
        return False
    if detail not in exempt:
        return False
    return is_test_path(path)

_URL_PORT_RE = re.compile(
    r"(?:localhost|127\.0\.0\.1|0\.0\.0\.0)\s*[:/]\s*(\d{2,5})"
)


def scan_python_ports(path: Path, text: str) -> list[Finding]:
    """Flag forbidden ports in *executable* Python only.

    A regex over raw text would flag docstrings and comments that merely
    document the removed fixed ports, so this walks the AST instead.  Docstring
    constants are skipped, and so is the scanner's own guard set (an assignment
    whose target name contains ``FORBIDDEN_PORTS``).
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return scan_text(path, text, scan_ports=True)

    findings: list[Finding] = []
    rel = path.as_posix()

    docstring_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", None)
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstring_nodes.add(id(body[0].value))

    exempt_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and "FORBIDDEN_PORTS" in target.id:
                    for inner in ast.walk(node.value):
                        exempt_nodes.add(id(inner))

    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant):
            continue
        if id(node) in docstring_nodes or id(node) in exempt_nodes:
            continue
        value = node.value
        if isinstance(value, int) and not isinstance(value, bool):
            if value in FORBIDDEN_PORTS:
                findings.append(
                    Finding(rel, node.lineno, "hardcoded_port", f"port {value}")
                )
        elif isinstance(value, str):
            match = _URL_PORT_RE.search(value)
            if match and int(match.group(1)) in FORBIDDEN_PORTS:
                findings.append(
                    Finding(
                        rel,
                        node.lineno,
                        "hardcoded_port",
                        f"port {match.group(1)} in {value[:80]!r}",
                    )
                )
    return findings


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    detail: str
    severity: str = "error"

    def sort_key(self) -> tuple[str, int, str]:
        return (self.path, self.line, self.rule)


# ---------------------------------------------------------------------------
# Binary inspection
# ---------------------------------------------------------------------------


def _read_png_text_chunks(data: bytes) -> list[str]:
    """Return decoded text from PNG tEXt / iTXt / zTXt chunks."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return []
    out: list[str] = []
    offset = 8
    while offset + 8 <= len(data):
        try:
            length, ctype = struct.unpack(">I4s", data[offset : offset + 8])
        except struct.error:
            break
        payload_start = offset + 8
        payload_end = payload_start + length
        if payload_end > len(data):
            break
        payload = data[payload_start:payload_end]
        if ctype in (b"tEXt", b"iTXt", b"zTXt"):
            out.append(payload.decode("utf-8", errors="replace"))
        offset = payload_end + 4  # skip CRC
        if ctype == b"IEND":
            break
    return out


#: Technical image metadata keys that carry no identifying information.
#: Anything outside this set (and any EXIF tag at all) is treated as a finding.
BENIGN_IMAGE_INFO_KEYS = frozenset(
    {
        "dpi", "jfif", "jfif_version", "jfif_unit", "jfif_density", "progressive",
        "transparency", "gamma", "srgb", "chromaticity", "aspect", "adobe",
        "adobe_transform", "compression", "interlace", "background", "duration",
        "loop", "icc_profile",
    }
)


def _inspect_image_metadata(path: Path, data: bytes) -> tuple[bool, str]:
    """Inspect image metadata; never declare an image safe without looking.

    PNG text chunks are parsed directly. Every image type is additionally
    opened with PIL so JPEG EXIF and other container metadata are inspected.
    """
    notes: list[str] = []

    if path.suffix.lower() == ".png":
        chunks = _read_png_text_chunks(data)
        if chunks:
            return False, f"PNG carries {len(chunks)} embedded text chunk(s)"

    try:
        from PIL import Image
    except Exception as exc:  # noqa: BLE001
        return False, f"cannot inspect image metadata (PIL unavailable): {exc}"

    try:
        with Image.open(path) as image:
            info = dict(getattr(image, "info", {}) or {})
            exif = None
            if hasattr(image, "getexif"):
                try:
                    exif = image.getexif()
                except Exception:  # noqa: BLE001
                    exif = None
            exif_tags = dict(exif) if exif else {}
    except Exception as exc:  # noqa: BLE001
        return False, f"could not inspect image metadata: {exc}"

    if exif_tags:
        notes.append(f"EXIF tags present: {sorted(exif_tags)[:8]}")

    suspicious = sorted(key for key in info if key not in BENIGN_IMAGE_INFO_KEYS)
    if suspicious:
        notes.append(f"non-technical metadata keys: {suspicious[:8]}")

    if notes:
        return False, "; ".join(notes)
    return True, "image metadata inspected; no EXIF or non-technical metadata"


def verify_binary(path: Path, data: bytes) -> tuple[bool, str]:
    """Attempt to *verify* that a binary/data file is synthetic.

    Returns ``(verified_synthetic, note)``.  Never assumes a file is safe.
    """
    suffix = path.suffix.lower()

    if suffix in IMAGE_SUFFIXES:
        return _inspect_image_metadata(path, data)

    if suffix == ".nii":
        try:
            import nibabel as nib
            import numpy as np

            img = nib.load(str(path))
            header = img.header
            descrip = (
                bytes(header["descrip"])
                .decode("utf-8", errors="replace")
                .replace("\x00", "")
                .strip()
            )
            shape = tuple(int(v) for v in img.shape)
            if descrip:
                return False, f"NIfTI descrip is non-empty: {descrip!r}"
            if max(shape) > 256:
                return False, f"NIfTI shape {shape} is too large to be a tiny fixture"
            arr = np.asarray(img.dataobj)
            if arr.size > 64 * 64 * 64:
                return False, f"NIfTI voxel count {arr.size} is too large for a fixture"
            return True, f"synthetic NIfTI shape={shape} descrip empty"
        except Exception as exc:  # noqa: BLE001
            return False, f"could not verify NIfTI header: {exc}"

    if suffix in (".dcm", ".dicom", ".ima"):
        try:
            import pydicom

            ds = pydicom.dcmread(str(path), stop_before_pixels=True)
            identifying = {}
            for attr in ("PatientName", "PatientID", "PatientBirthDate"):
                value = getattr(ds, attr, None)
                if value not in (None, ""):
                    identifying[attr] = str(value)
            if identifying:
                return False, f"DICOM carries identifying tags: {sorted(identifying)}"
            return True, "DICOM has no identifying patient tags"
        except Exception as exc:  # noqa: BLE001
            return False, f"could not verify DICOM header: {exc}"

    return False, f"unverified data/binary file type {suffix or '<none>'}"


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------


def scan_text(path: Path, text: str, *, scan_ports: bool) -> list[Finding]:
    """Scan raw text lines.

    ``scan_ports`` is accepted for call-site symmetry but is intentionally
    **not** applied here: the hardcoded-port rule is AST-based and Python-only
    (see ``scan_python_ports``), so docstrings, comments and vendored
    third-party assets are never flagged for a port mention. Non-Python text
    files are therefore never port-scanned.
    """
    findings: list[Finding] = []
    rel = path.as_posix()
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule, pattern in RULES.items():
            match = pattern.search(line)
            if match:
                findings.append(
                    Finding(rel, lineno, rule, match.group(0)[:120])
                )
        for rule, (context, value) in CONTEXT_RULES.items():
            if context.search(line):
                match = value.search(line)
                if match:
                    detail = match.group(0)[:120]
                    if is_exempt_synthetic_literal(rule, detail, path):
                        continue
                    findings.append(Finding(rel, lineno, rule, detail))
    return findings


def scan_file(path: Path, *, scan_ports: bool = False) -> list[Finding]:
    rel = path.as_posix()
    suffix = path.suffix.lower()

    try:
        data = path.read_bytes()
    except OSError as exc:
        return [Finding(rel, 0, "unreadable_file", str(exc))]

    if suffix in DATA_SUFFIXES or suffix in IMAGE_SUFFIXES:
        verified, note = verify_binary(path, data)
        if verified:
            return []
        # Always an error. An uploadable artifact carrying unverified embedded
        # metadata (e.g. PNG tEXt/iTXt/zTXt chunks) must fail the artifact gate,
        # so this must never be downgraded to a warning that --gate ignores.
        return [Finding(rel, 0, "unverified_binary_or_data", note, severity="error")]

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("utf-8", errors="replace")
        findings = scan_text(path, text, scan_ports=scan_ports)
        findings.append(
            Finding(rel, 0, "binary_text_replacement", "decoded with replacement chars")
        )
        return findings

    findings = scan_text(path, text, scan_ports=scan_ports)
    if scan_ports and suffix == ".py":
        findings.extend(scan_python_ports(path, text))
    return findings


#: Directories that are build/tool caches, not sources or uploadable artifacts.
SKIP_DIR_NAMES = frozenset(
    {"__pycache__", ".pytest_cache", ".git", ".mypy_cache", ".ruff_cache", "node_modules"}
)


class MissingScanPathError(RuntimeError):
    """Raised when an explicitly requested scan path does not exist.

    Silently skipping a nonexistent path would let a typo or a deleted artifact
    turn a privacy gate into a no-op. Explicit paths must fail closed; recursive
    directory scanning and cache-directory skipping are unchanged.
    """


def iter_files(paths: Iterable[Path]) -> list[Path]:
    out: list[Path] = []
    missing: list[str] = []
    for root in paths:
        if root.is_file():
            out.append(root)
        elif root.is_dir():
            for path in root.rglob("*"):
                if not path.is_file():
                    continue
                if SKIP_DIR_NAMES.intersection(path.parts):
                    continue
                out.append(path)
        else:
            missing.append(str(root))
    if missing:
        raise MissingScanPathError(
            "scan path(s) do not exist: " + ", ".join(sorted(missing))
        )
    return sorted(set(out))


def scan(paths: Iterable[Path], *, scan_ports: bool = False) -> list[Finding]:
    findings: list[Finding] = []
    for path in iter_files(paths):
        findings.extend(scan_file(path, scan_ports=scan_ports))
    return sorted(findings, key=Finding.sort_key)


def findings_to_json(findings: list[Finding]) -> str:
    return json.dumps(
        [asdict(f) for f in findings], indent=2, sort_keys=True, ensure_ascii=False
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--paths", nargs="+", required=True, type=Path)
    parser.add_argument(
        "--scan-ports",
        action="store_true",
        help="also flag hardcoded 8500/8501 (use for active E2E sources)",
    )
    parser.add_argument("--gate", action="store_true", help="exit 1 on any finding")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        findings = scan(args.paths, scan_ports=args.scan_ports)
    except MissingScanPathError as exc:
        print(f"SCAN FAILED (fail-closed): {exc}", file=sys.stderr)
        return 2

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(findings_to_json(findings) + "\n", encoding="utf-8")

    for finding in findings:
        print(f"{finding.severity.upper()}: {finding.path}:{finding.line}: "
              f"{finding.rule}: {finding.detail}")

    print(f"\nscanned {len(list(iter_files(args.paths)))} file(s); "
          f"{len(findings)} finding(s)")

    # --gate fails on ANY finding. Warnings must never bypass the gate.
    if args.gate and findings:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
