"""Focused unit/static tests for the A2 privacy scanner.

These tests deliberately embed *detector-evading* fixtures: the bad values are
assembled from parts so that this file does not itself trip the source privacy
gate that it exercises.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCANNER_PATH = REPO_ROOT / "script" / "privacy_scan.py"
GROUP_SUBMIT_WRAPPER = REPO_ROOT / "script" / "hpc_submit_group_level.py"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "playwright.yml"

# Assembled from parts on purpose (see module docstring).
REAL_SUBJECT_ID = "sub-" + "0" + "33"
ABS_HOME = "/" + "home" + "/" + "someuser" + "/"
HOSPITAL_ID = "HS" + "134105"
LEGACY_DEFAULT_CONSTANTS = (
    "DEFAULT_" + "PROJECT_DIR",
    "DEFAULT_" + "REMOTE_PROJECT_DIR",
)

#: A realistic patient name that is deliberately **not** in the scanner's
#: narrow synthetic-literal exemption list, so the positive detector tests
#: keep testing the detector rather than the exemption.
REALISTIC_PATIENT_NAME = "MARIA" + " GARCIA"
#: A realistic birth date that is not the exempt test literal.
REALISTIC_BIRTH_DATE = "1957" + "0203"
#: A birth date next to the exempt test literal (near miss).
NEAR_MISS_BIRTH_DATE = "1950" + "0102"
#: An e-mail address, assembled from parts.
SOME_EMAIL = "someone" + "@example.org"
#: An absolute user path, assembled from parts.
ABS_HOME_SHORT = "/" + "home" + "/" + "x" + "/"
#: A credential path fragment, assembled from parts.
CREDENTIALS_PATH = ".neuconn/auth/" + "admin_password"
#: A real-data reference, assembled from parts.
REAL_DATA_REF = 'REPO_ROOT / "' + "bids" + '/'


def _sub(number: int, width: int = 3) -> str:
    """Build a BIDS subject label from parts.

    The label is assembled at runtime so this file does not contain a
    complete ``sub-<digits>`` literal that the scanner would flag in its own
    source (see the module docstring).
    """
    return "sub" + "-" + str(number).zfill(width)


def _load_scanner():
    spec = importlib.util.spec_from_file_location("privacy_scan", SCANNER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["privacy_scan"] = module
    spec.loader.exec_module(module)
    return module


def _load_group_submit_wrapper():
    """Import script/hpc_submit_group_level.py without installing a package."""
    spec = importlib.util.spec_from_file_location(
        "hpc_submit_group_level_privacy", GROUP_SUBMIT_WRAPPER
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["hpc_submit_group_level_privacy"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def scanner():
    return _load_scanner()


def _rules(findings):
    return sorted({finding.rule for finding in findings})


# ---------------------------------------------------------------------------
# Text rules
# ---------------------------------------------------------------------------


def test_flags_real_subject_id(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text(f'ID = "{REAL_SUBJECT_ID}"\n', encoding="utf-8")
    assert "real_subject_id" in _rules(scanner.scan_file(target))


def test_allows_synthetic_subject_ids(scanner, tmp_path: Path) -> None:
    """Synthetic IDs must stay outside every audited real range.

    901+ is the established synthetic range; 083..100 and 114+ are outside
    the audited ranges and must therefore not be flagged either.
    """
    target = tmp_path / "a.py"
    target.write_text(
        'IDS = ["sub-901", "sub-902", "sub-989", "sub-083", "sub-100", "sub-114"]\n',
        encoding="utf-8",
    )
    assert scanner.scan_file(target) == []


def test_real_subject_range_boundaries(scanner) -> None:
    """The audited ranges are 1..82 and 101..113 (union of both cohorts).

    The loneliness cohort is 001..040 and the longevity cohort is 033..082
    plus 101..113, so the union is 1..82 plus 101..113.
    """
    pattern = scanner.RULES["real_subject_id"]
    for inside in (
        _sub(1),     # loneliness cohort start
        _sub(40),    # loneliness cohort end
        _sub(33),    # longevity cohort start
        _sub(50),
        _sub(82),    # longevity cohort end
        _sub(101),   # longevity extension start
        _sub(113),   # longevity extension end
    ):
        assert pattern.search(inside), inside
    for outside in (
        _sub(0),     # zero is never a subject
        _sub(83),    # gap between the two audited ranges
        _sub(100),   # gap between the two audited ranges
        _sub(114),   # just past the longevity extension
        _sub(901),   # synthetic 9xx range
        _sub(999),
    ):
        assert not pattern.search(outside), outside


def test_real_subject_id_accepts_any_zero_padding(scanner) -> None:
    """The same audited subject number matches at any padding width.

    Subject number 1 matches with one, two, three and four digits of zero
    padding, and so does subject number 101.
    """
    pattern = scanner.RULES["real_subject_id"]
    for inside in (
        _sub(1, 1), _sub(1, 2), _sub(1, 3), _sub(1, 4),
        _sub(101, 3), _sub(101, 4),
    ):
        assert pattern.search(inside), inside
    for outside in (_sub(0, 1), _sub(0, 2), _sub(901, 3), _sub(901, 4)):
        assert not pattern.search(outside), outside


def test_real_subject_number_table_is_range_driven(scanner) -> None:
    """The range table is the single source of truth for the rule."""
    assert scanner.REAL_SUBJECT_RANGES == ((1, 82), (101, 113))
    for number in (1, 40, 82, 101, 113):
        assert scanner.is_real_subject_number(number), number
    for number in (0, 83, 100, 114, 901):
        assert not scanner.is_real_subject_number(number), number


# ---------------------------------------------------------------------------
# Boundary policy: BIDS filenames, raw escaped source, attached prefixes
# ---------------------------------------------------------------------------


def test_real_subject_id_matches_bids_filename_forms(scanner) -> None:
    """A BIDS entity suffix must not hide the subject label.

    ``_`` is a word character, so a plain ``\\b`` boundary would refuse a
    label followed by ``_ses-01``. The trailing boundary is digit-only, so
    the label is found and the range table still decides.
    """
    pattern = scanner.RULES["real_subject_id"]
    for text in (
        _sub(33) + "_ses-01",
        _sub(33) + "_ses-01_run-01_T1w",
        _sub(33) + "_ses-01_run-01_T1w.nii.gz",
        "derivatives/connectivity/fc/" + _sub(50) + "/ses-02/seed",
        _sub(1) + "/ses-01/anat/" + _sub(1) + "_ses-01_run-01_T1w",
    ):
        assert pattern.search(text), text


def test_real_subject_id_matches_raw_escaped_string_source(scanner) -> None:
    """A label after a known Python string escape must be found.

    In raw source text the characters ``\\n`` / ``\\t`` / ``\\r`` end in a
    letter, so a plain word-boundary would refuse a label that follows
    them inside a Python string literal.
    """
    pattern = scanner.RULES["real_subject_id"]
    for text in (
        "\\n" + _sub(1),
        "\\t" + _sub(1),
        "\\r" + _sub(1),
        "\\n" + _sub(33) + "_ses-01",
        "line one\\n" + _sub(1) + "\\nline two",
        "\\101" + _sub(1),
    ):
        assert pattern.search(text), text


def test_real_subject_id_matches_after_an_actual_newline(scanner) -> None:
    """A label on the next physical line must be found."""
    pattern = scanner.RULES["real_subject_id"]
    for text in (
        "\n" + _sub(1),
        "\t" + _sub(1),
        "a\n" + _sub(33) + "_ses-01",
        "\r\n" + _sub(1),
    ):
        assert pattern.search(text), repr(text)


def test_real_subject_id_rejects_attached_identifier_prefixes(scanner) -> None:
    """A label glued to an identifier is not a subject label."""
    pattern = scanner.RULES["real_subject_id"]
    for text in (
        "foo" + _sub(1),
        "x" + _sub(33),
        "9" + _sub(33),
        "_" + _sub(33),
        "my" + _sub(33) + "_ses-01",
        "sub_001",
    ):
        assert not pattern.search(text), text


def test_real_subject_id_rejects_longer_digit_ids(scanner) -> None:
    """A longer digit run is matched in full, so the range table sees it.

    A label with the digits ``00123`` is the candidate subject number 123,
    which is outside every audited range, so it must not be reported as a
    real subject.
    """
    pattern = scanner.RULES["real_subject_id"]
    for text in (
        _sub(123),
        _sub(123, 6),
        _sub(8300),
        _sub(99, 9),
    ):
        assert not pattern.search(text), text
    # A longer digit run whose number *is* in range is still a real subject.
    for text in (_sub(12, 4), _sub(12, 6), _sub(1, 10)):
        assert pattern.search(text), text


def test_real_subject_id_boundary_invariants_over_the_whole_range(scanner) -> None:
    """Every number in the audited ranges matches at every padding width.

    Numbers outside the ranges never match, at any padding width, and the
    BIDS-suffixed form of a real subject always matches.
    """
    pattern = scanner.RULES["real_subject_id"]
    for number in range(1, 83):
        for width in (1, 2, 3, 4, 5):
            label = _sub(number, width)
            assert pattern.search(label), label
            assert pattern.search(label + "_ses-01"), label + "_ses-01"
    for number in range(101, 114):
        for width in (3, 4, 5):
            label = _sub(number, width)
            assert pattern.search(label), label
            assert pattern.search(label + "_ses-01"), label + "_ses-01"
    for number in (0, 83, 84, 99, 100, 114, 115, 200, 900, 901, 999, 1234):
        for width in (1, 3, 4, 5):
            label = _sub(number, width)
            assert not pattern.search(label), label
            assert not pattern.search(label + "_ses-01"), label + "_ses-01"


def test_real_subject_id_pattern_supports_only_the_documented_surface(scanner) -> None:
    """The rule object supports the surface it documents.

    ``search()``, ``finditer()`` and ``findall()`` are supported; the full
    ``re.Pattern`` API is deliberately not claimed.
    """
    pattern = scanner.RULES["real_subject_id"]
    text = "first " + _sub(1) + " then " + _sub(901) + " then " + _sub(101)

    assert pattern.search(text).group(0) == _sub(1)
    assert [m.group(0) for m in pattern.finditer(text)] == [_sub(1), _sub(101)]
    assert pattern.findall(text) == [_sub(1), _sub(101)]
    assert pattern.sub("X", text) == "first X then " + _sub(901) + " then X"


def test_flags_absolute_user_path(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text(f'P = "{ABS_HOME}proj"\n', encoding="utf-8")
    assert "absolute_user_path" in _rules(scanner.scan_file(target))


def test_flags_email_and_hospital_id(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text(
        f'MAIL = "{SOME_EMAIL}"\nPID = "{HOSPITAL_ID}"\n', encoding="utf-8"
    )
    rules = _rules(scanner.scan_file(target))
    assert "email_address" in rules
    assert "patient_identifier" in rules


def test_flags_patient_name_only_in_patient_context(scanner, tmp_path: Path) -> None:
    """A realistic, non-allowlisted name in a patient context is flagged.

    The name below is deliberately **not** one of the synthetic literals in
    the scanner's narrow test-only exemption list, so this test keeps
    verifying the detector rather than the exemption.
    """
    named = tmp_path / "named.py"
    named.write_text(f'X = {{"patient_name": "{REALISTIC_PATIENT_NAME}"}}\n', encoding="utf-8")
    assert "patient_name_literal" in _rules(scanner.scan_file(named))

    benign = tmp_path / "benign.py"
    benign.write_text(f'X = {{"title": "{REALISTIC_PATIENT_NAME}"}}\n', encoding="utf-8")
    assert scanner.scan_file(benign) == []


def test_flags_birth_date_in_birth_context(scanner, tmp_path: Path) -> None:
    """A birth date that is not the exact exempt literal is still flagged."""
    target = tmp_path / "a.py"
    target.write_text(f'ds.PatientBirthDate = "{REALISTIC_BIRTH_DATE}"\n', encoding="utf-8")
    assert "birth_date_literal" in _rules(scanner.scan_file(target))


# ---------------------------------------------------------------------------
# Narrow synthetic-literal exemption (CONTEXT_RULES only, test paths only)
# ---------------------------------------------------------------------------


def _write(tmp_path: Path, relative: str, text: str) -> Path:
    target = tmp_path / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def test_synthetic_literal_is_exempt_in_a_tests_path(scanner, tmp_path: Path) -> None:
    """An exact synthetic literal under a ``tests`` directory is exempt."""
    target = _write(
        tmp_path,
        "tests/ingest/case.py",
        'X = {"patient_name": "RECOVERED PATIENT"}\n',
    )
    assert scanner.scan_file(target) == []

    birth = _write(
        tmp_path,
        "tests/ingest/case.py",
        'ds.PatientBirthDate = "19500101"\n',
    )
    assert scanner.scan_file(birth) == []


def test_synthetic_literal_is_not_exempt_outside_a_tests_path(scanner, tmp_path: Path) -> None:
    """The same literal outside a ``tests`` directory is still flagged."""
    target = _write(
        tmp_path,
        "src/case.py",
        'X = {"patient_name": "RECOVERED PATIENT"}\n',
    )
    assert "patient_name_literal" in _rules(scanner.scan_file(target))

    birth = _write(
        tmp_path,
        "src/case.py",
        'ds.PatientBirthDate = "19500101"\n',
    )
    assert "birth_date_literal" in _rules(scanner.scan_file(birth))


def test_tests_component_must_be_a_whole_path_part(scanner, tmp_path: Path) -> None:
    """``latest/`` or a file named ``tests.py`` must not count as ``tests``."""
    for relative in ("latest/case.py", "tests.py", "mytests/case.py"):
        target = _write(
            tmp_path,
            relative,
            'X = {"patient_name": "RECOVERED PATIENT"}\n',
        )
        assert "patient_name_literal" in _rules(scanner.scan_file(target)), relative


def test_exemption_requires_an_exact_literal(scanner, tmp_path: Path) -> None:
    """Near misses of an allowlisted literal are still flagged."""
    for literal in (
        "RECOVERED PATIENT ONE",     # extra token
        "OLD RECOVERED PATIENT",     # extra leading token
        "RECOVERED PATIENTS",        # pluralised
        "RECOVERED-PATIENT",         # different separator
    ):
        target = _write(
            tmp_path,
            "tests/ingest/case.py",
            f'X = {{"patient_name": "{literal}"}}\n',
        )
        assert "patient_name_literal" in _rules(scanner.scan_file(target)), literal


def test_exemption_does_not_cover_unlisted_names(scanner, tmp_path: Path) -> None:
    """A realistic name in a test path is still flagged."""
    target = _write(
        tmp_path,
        "tests/ingest/case.py",
        f'X = {{"patient_name": "{REALISTIC_PATIENT_NAME}"}}\n',
    )
    assert "patient_name_literal" in _rules(scanner.scan_file(target))


def test_exemption_does_not_cover_other_birth_dates(scanner, tmp_path: Path) -> None:
    """A birth date other than the exact exempt literal is still flagged."""
    target = _write(
        tmp_path,
        "tests/ingest/case.py",
        f'ds.PatientBirthDate = "{NEAR_MISS_BIRTH_DATE}"\n',
    )
    assert "birth_date_literal" in _rules(scanner.scan_file(target))


def test_exemption_does_not_cover_other_rules(scanner, tmp_path: Path) -> None:
    """The exemption is scoped to CONTEXT_RULES only.

    ``real_subject_id``, ``patient_identifier``, absolute paths, emails,
    credentials and real-data references must never be exempted, not even in
    a ``tests`` path.
    """
    target = _write(
        tmp_path,
        "tests/ingest/case.py",
        f'ID = "{REAL_SUBJECT_ID}"\nPID = "{HOSPITAL_ID}"\n'
        f'P = "{ABS_HOME}proj"\nMAIL = "{SOME_EMAIL}"\n',
    )
    rules = _rules(scanner.scan_file(target))
    assert "real_subject_id" in rules
    assert "patient_identifier" in rules
    assert "absolute_user_path" in rules
    assert "email_address" in rules


def test_exemption_scope_is_declared_narrowly(scanner) -> None:
    """The exemption tables contain only CONTEXT_RULES and exact literals."""
    assert set(scanner.SYNTHETIC_LITERAL_EXEMPTIONS) <= set(scanner.CONTEXT_RULES)
    for rule, literals in scanner.SYNTHETIC_LITERAL_EXEMPTIONS.items():
        assert literals, rule
        for literal in literals:
            assert isinstance(literal, str) and literal, rule
    assert "19500101" in scanner.SYNTHETIC_BIRTH_DATE_LITERALS
    assert "RECOVERED PATIENT" in scanner.SYNTHETIC_PATIENT_NAME_LITERALS

    # The rule names themselves are not exemptable.
    assert scanner.is_exempt_synthetic_literal(
        "real_subject_id", _sub(1), "tests/x.py"
    ) is False
    assert scanner.is_exempt_synthetic_literal(
        "patient_identifier", HOSPITAL_ID, "tests/x.py"
    ) is False
    assert scanner.is_exempt_synthetic_literal(
        "absolute_user_path", ABS_HOME_SHORT, "tests/x.py"
    ) is False


#: The exact, closed set of synthetic patient-name literals that may be
#: exempted.  This is an **exact-equality** assertion: adding, removing or
#: renaming a literal fails this test and therefore fails review.
EXPECTED_SYNTHETIC_PATIENT_NAME_LITERALS = frozenset(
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

#: The exact, closed set of synthetic birth-date literals that may be
#: exempted.  The value is assembled from parts so this file does not embed
#: a complete birth-date literal in a birth context.
EXPECTED_SYNTHETIC_BIRTH_DATE_LITERALS = frozenset({"1950" + "0101"})


def test_synthetic_literal_allowlist_is_an_exact_closed_set(scanner) -> None:
    """The exemption allowlist must not grow without an explicit review.

    Any addition, removal or rename of a synthetic literal changes the
    exemption surface and must fail this test, so it has to come back for
    review rather than slipping in unnoticed.
    """
    assert scanner.SYNTHETIC_PATIENT_NAME_LITERALS == EXPECTED_SYNTHETIC_PATIENT_NAME_LITERALS
    assert scanner.SYNTHETIC_BIRTH_DATE_LITERALS == EXPECTED_SYNTHETIC_BIRTH_DATE_LITERALS
    assert scanner.SYNTHETIC_LITERAL_EXEMPTIONS == {
        "patient_name_literal": EXPECTED_SYNTHETIC_PATIENT_NAME_LITERALS,
        "birth_date_literal": EXPECTED_SYNTHETIC_BIRTH_DATE_LITERALS,
    }
    # 13 patient names + 1 birth date.
    assert len(scanner.SYNTHETIC_PATIENT_NAME_LITERALS) == 13
    assert len(scanner.SYNTHETIC_BIRTH_DATE_LITERALS) == 1


def test_every_allowlisted_literal_is_exempt_and_nothing_else_is(scanner, tmp_path: Path) -> None:
    """Each allowlisted literal is exempt, and nothing outside it is."""
    for literal in sorted(EXPECTED_SYNTHETIC_PATIENT_NAME_LITERALS):
        target = _write(
            tmp_path,
            "tests/ingest/case.py",
            f'X = {{"patient_name": "{literal}"}}\n',
        )
        assert scanner.scan_file(target) == [], literal
        assert scanner.is_exempt_synthetic_literal(
            "patient_name_literal", literal, "tests/ingest/case.py"
        ) is True, literal

    for literal in sorted(EXPECTED_SYNTHETIC_BIRTH_DATE_LITERALS):
        target = _write(
            tmp_path,
            "tests/ingest/case.py",
            f'ds.PatientBirthDate = "{literal}"\n',
        )
        assert scanner.scan_file(target) == [], literal
        assert scanner.is_exempt_synthetic_literal(
            "birth_date_literal", literal, "tests/ingest/case.py"
        ) is True, literal

    # An allowlisted value for the *other* rule is not exempt.
    assert scanner.is_exempt_synthetic_literal(
        "birth_date_literal", "RECOVERED PATIENT", "tests/x.py"
    ) is False
    assert scanner.is_exempt_synthetic_literal(
        "patient_name_literal", "1950" + "0101", "tests/x.py"
    ) is False


def test_is_test_path_requires_a_directory_component(scanner) -> None:
    assert scanner.is_test_path("tests/ingest/case.py") is True
    assert scanner.is_test_path("/abs/repo/tests/case.py") is True
    assert scanner.is_test_path("tests") is False
    assert scanner.is_test_path("tests.py") is False
    assert scanner.is_test_path("latest/case.py") is False
    assert scanner.is_test_path("src/case.py") is False


def test_is_test_path_covers_any_whole_tests_directory_component(scanner) -> None:
    """Any whole ``tests`` directory component is test scope.

    The application's own test tree (``neuconn_app/tests/``) is deliberately
    included, and the component test works on absolute worktree paths too.
    """
    assert scanner.is_test_path("neuconn_app/tests/test_x.py") is True
    assert scanner.is_test_path("neuconn_app/tests/unit/case.py") is True
    assert scanner.is_test_path("/srv/worktree/neuconn_app/tests/case.py") is True
    assert scanner.is_test_path("/srv/worktree/tests/ingest/case.py") is True
    assert scanner.is_test_path("a/tests/b/c/d.py") is True
    # Not a whole component -> not test scope.
    assert scanner.is_test_path("neuconn_app/tests_extra/case.py") is False
    assert scanner.is_test_path("mytests/case.py") is False
    assert scanner.is_test_path("neuconn_app/test/case.py") is False


def test_flags_real_credentials_path(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text(
        'P = ".neuconn/auth/" + "admin" + "_password.txt"\n', encoding="utf-8"
    )
    # Built at runtime by the scanner pattern, so assert against a literal file.
    literal = tmp_path / "b.py"
    literal.write_text(
        f'P = "{CREDENTIALS_PATH}.txt"\n', encoding="utf-8"
    )
    assert "real_credentials_path" in _rules(scanner.scan_file(literal))


def test_flags_real_data_reference(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text(f'P = {REAL_DATA_REF}{_sub(1)}"\n', encoding="utf-8")
    assert "real_data_reference" in _rules(scanner.scan_file(target))


# ---------------------------------------------------------------------------
# Port rule is AST based
# ---------------------------------------------------------------------------


def test_port_rule_flags_executable_constants(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text(
        'PORT = 8500\nURL = "http://localhost:8501/app"\n', encoding="utf-8"
    )
    findings = scanner.scan_file(target, scan_ports=True)
    ports = [f for f in findings if f.rule == "hardcoded_port"]
    assert len(ports) == 2


def test_port_rule_ignores_docstrings_and_comments(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text(
        '"""Docstring mentioning 8500 and 8501 must not be flagged."""\n'
        "# A comment about port 8500 must not be flagged either.\n"
        'VALUE = 1\n',
        encoding="utf-8",
    )
    findings = scanner.scan_file(target, scan_ports=True)
    assert [f for f in findings if f.rule == "hardcoded_port"] == []


def test_port_rule_exempts_scanner_guard(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text(
        "FORBIDDEN_PORTS = frozenset({8500, 8501})\n", encoding="utf-8"
    )
    findings = scanner.scan_file(target, scan_ports=True)
    assert [f for f in findings if f.rule == "hardcoded_port"] == []


# ---------------------------------------------------------------------------
# Binary / data handling: never assume safe
# ---------------------------------------------------------------------------


def test_unverified_binary_is_flagged(scanner, tmp_path: Path) -> None:
    target = tmp_path / "blob.dat"
    target.write_bytes(b"\x00\x01\x02\x03")
    findings = scanner.scan_file(target)
    assert findings and findings[0].rule == "unverified_binary_or_data"


def test_png_with_text_chunk_is_flagged(scanner, tmp_path: Path) -> None:
    import struct
    import zlib

    def chunk(ctype: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + ctype
            + payload
            + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
        + chunk(b"tEXt", b"Comment\x00" + REAL_SUBJECT_ID.encode())
        + chunk(b"IEND", b"")
    )
    target = tmp_path / "shot.png"
    target.write_bytes(png)
    findings = scanner.scan_file(target)
    assert findings and findings[0].rule == "unverified_binary_or_data"
    assert "text chunk" in findings[0].detail


def test_png_with_text_chunk_fails_the_artifact_gate(scanner, tmp_path: Path) -> None:
    """Regression: image-metadata findings must NOT bypass ``--gate``.

    A3 previously emitted these as severity="warning", and ``--gate`` only
    failed on errors, so an uploadable PNG carrying embedded text exited 0.
    """
    import contextlib
    import io
    import struct
    import zlib

    def chunk(ctype: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + ctype
            + payload
            + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
        + chunk(b"tEXt", b"Comment\x00" + REAL_SUBJECT_ID.encode())
        + chunk(b"IEND", b"")
    )
    target = tmp_path / "shot.png"
    target.write_bytes(png)

    findings = scanner.scan([target])
    assert findings, "embedded PNG text must be reported"
    assert all(finding.severity == "error" for finding in findings), findings

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        exit_code = scanner.main(["--paths", str(target), "--gate"])
    assert exit_code == 1, "artifact gate must fail on image metadata findings"


def test_gate_fails_on_any_finding_not_only_errors(scanner, tmp_path: Path) -> None:
    """``--gate`` must not let a warning-severity finding slip through."""
    import contextlib
    import io

    target = tmp_path / "blob.dat"
    target.write_bytes(b"\x00\x01\x02\x03")

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        exit_code = scanner.main(["--paths", str(target), "--gate"])
    assert exit_code == 1


def test_non_python_text_is_not_port_scanned(scanner, tmp_path: Path) -> None:
    """Explicit behaviour: the port rule is Python-only.

    Documentation and vendored third-party assets may mention a port without
    being a hardcoded test target, so non-Python text is never port-scanned.
    """
    target = tmp_path / "notes.md"
    target.write_text(
        "The legacy lane used port 8500 and port 8501.\n", encoding="utf-8"
    )
    findings = scanner.scan_file(target, scan_ports=True)
    assert [f for f in findings if f.rule == "hardcoded_port"] == []


def test_python_executable_ports_are_still_scanned(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text('PORT = 8501\n', encoding="utf-8")
    findings = scanner.scan_file(target, scan_ports=True)
    assert [f.rule for f in findings] == ["hardcoded_port"]


def test_clean_png_is_verified(scanner, tmp_path: Path) -> None:
    import struct
    import zlib

    def chunk(ctype: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + ctype
            + payload
            + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
        + chunk(b"IEND", b"")
    )
    target = tmp_path / "clean.png"
    target.write_bytes(png)
    assert scanner.scan_file(target) == []


def test_synthetic_nifti_fixture_is_verified(scanner) -> None:
    fixture = REPO_ROOT / "tests" / "e2e" / "fixtures" / "test_brain.nii"
    assert fixture.is_file()
    assert scanner.scan_file(fixture) == []


def test_binary_text_is_decoded_with_replacement(scanner, tmp_path: Path) -> None:
    target = tmp_path / "weird.txt"
    target.write_bytes(b"ok \xff\xfe bytes")
    findings = scanner.scan_file(target)
    assert any(f.rule == "binary_text_replacement" for f in findings)


# ---------------------------------------------------------------------------
# Collection behaviour
# ---------------------------------------------------------------------------


def test_missing_explicit_path_fails_closed(scanner, tmp_path: Path) -> None:
    """A nonexistent explicit path must fail the gate, not be skipped."""
    missing = tmp_path / "definitely-absent"
    with pytest.raises(scanner.MissingScanPathError):
        scanner.iter_files([missing])

    exit_code = scanner.main(["--paths", str(missing), "--gate"])
    assert exit_code != 0, "missing path must not exit 0"


def test_existing_paths_still_scan(scanner, tmp_path: Path) -> None:
    target = tmp_path / "ok.py"
    target.write_text("VALUE = 1\n", encoding="utf-8")
    assert scanner.iter_files([target]) == [target]
    assert scanner.main(["--paths", str(target), "--gate"]) == 0


def test_caches_are_not_scanned(scanner, tmp_path: Path) -> None:
    cache = tmp_path / "__pycache__"
    cache.mkdir()
    (cache / "x.py").write_text(f'ID = "{REAL_SUBJECT_ID}"\n', encoding="utf-8")
    assert scanner.scan([tmp_path]) == []


def test_scan_is_deterministic(scanner, tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(f'ID = "{REAL_SUBJECT_ID}"\n', encoding="utf-8")
    (tmp_path / "b.py").write_text(f'P = "{ABS_HOME}x"\n', encoding="utf-8")
    first = scanner.scan([tmp_path])
    second = scanner.scan([tmp_path])
    assert [f.sort_key() for f in first] == [f.sort_key() for f in second]
    assert first == second


def test_active_e2e_lane_is_clean(scanner) -> None:
    """The A2 source gate must pass with zero findings."""
    paths = [
        REPO_ROOT / "tests" / "e2e" / "conftest.py",
        REPO_ROOT / "tests" / "e2e" / "__init__.py",
        REPO_ROOT / "tests" / "e2e" / "test_ingest_e2e.py",
        REPO_ROOT / "tests" / "e2e" / "test_papaya_browser.py",
        REPO_ROOT / "tests" / "e2e" / "papaya_test_page.py",
        REPO_ROOT / "tests" / "e2e" / "fixtures",
        REPO_ROOT / "tests" / "ui_inventory",
        SCANNER_PATH,
        REPO_ROOT / "script" / "scan_user_facing_strings.py",
        REPO_ROOT / "tests" / "e2e" / "ingest_doc_capture.py",
        REPO_ROOT / "tests" / "test_ingest_docs.py",
        REPO_ROOT / "docs" / "user" / "workflows" / "dicom-ingest.md",
        REPO_ROOT / "docs" / "user" / "workflows" / "dicom-ingest-workflows.md",
        REPO_ROOT / "docs" / "user" / "workflows" / "README.md",
        REPO_ROOT / "docs" / "user" / "workflows" / "assets" / "dicom-ingest",
        REPO_ROOT / "docs" / "developer" / "dicom-ingest-architecture.md",
        REPO_ROOT / "script" / "build_ingest_guide_html.py",
        REPO_ROOT / "neuconn_app" / "templates" / "ingest_guide.html.j2",
        REPO_ROOT / "neuconn_app" / "static" / "ingest_guide.xml",
        REPO_ROOT / "neuconn_app" / "pages_ingest" / "08_ingest_guide.py",
        REPO_ROOT / "tests" / "test_ingest_guide_html.py",
        REPO_ROOT / "tests" / "e2e" / "test_ingest_guide.py",
        REPO_ROOT / "neuconn_app" / "utils" / "auth.py",
        REPO_ROOT / "neuconn_app" / "utils" / "protocol_exceptions.py",
        REPO_ROOT / "neuconn_app" / "utils" / "identity_cases.py",
        REPO_ROOT / "neuconn_app" / "utils" / "uncommit.py",
        REPO_ROOT / "neuconn_app" / "app.py",
        REPO_ROOT / "script" / "neuconn_users.py",
        REPO_ROOT / "tests" / "ingest" / "test_analyst_role.py",
        REPO_ROOT / "tests" / "ingest" / "test_protocol_exceptions.py",
        REPO_ROOT / "tests" / "e2e" / "test_analyst_access.py",
        REPO_ROOT / "tests" / "test_analyst_guide.py",
        REPO_ROOT / "tests" / "test_app_role_guards.py",
        REPO_ROOT / "docs" / "user" / "workflows" / "analyst-data-analysis.md",
        REPO_ROOT / "neuconn_app" / "utils" / "group_model_spec.py",
        REPO_ROOT / "neuconn_app" / "utils" / "group_voxel_model_engine.py",
        REPO_ROOT / "neuconn_app" / "utils" / "group_voxel_run.py",
        REPO_ROOT / "neuconn_app" / "utils" / "group_ptfce_adapter.py",
        REPO_ROOT / "neuconn_app" / "utils" / "group_voxel_fdr.py",
        REPO_ROOT / "neuconn_app" / "utils" / "group_voxel_pipeline.py",
        REPO_ROOT / "neuconn_app" / "utils" / "group_voxel_builder_ui.py",
        REPO_ROOT / "neuconn_app" / "utils" / "group_custom_hpc.py",
        REPO_ROOT / "neuconn_app" / "utils" / "group_custom_run_results.py",
        REPO_ROOT / "script" / "group_custom_voxel_stats.py",
        REPO_ROOT / "script" / "run_ptfce_map.R",
        REPO_ROOT / "tests" / "test_group_model_spec.py",
        REPO_ROOT / "tests" / "test_group_voxel_model_engine.py",
        REPO_ROOT / "tests" / "test_group_voxel_run.py",
        REPO_ROOT / "tests" / "test_group_ptfce_adapter.py",
        REPO_ROOT / "tests" / "test_group_ptfce_local_config.py",
        REPO_ROOT / "tests" / "test_group_voxel_fdr.py",
        REPO_ROOT / "tests" / "test_group_voxel_pipeline.py",
        REPO_ROOT / "tests" / "test_group_voxel_builder_ui.py",
        REPO_ROOT / "tests" / "test_group_custom_voxel_cli.py",
        REPO_ROOT / "tests" / "test_group_custom_hpc.py",
        REPO_ROOT / "tests" / "test_group_custom_run_results.py",
        REPO_ROOT / "docs" / "developer" / "group-model-builder.md",
        REPO_ROOT / "docs" / "developer" / "group-voxel-model-engine.md",
        REPO_ROOT / "docs" / "developer" / "group-custom-voxel-stage3.md",
        REPO_ROOT / "docs" / "developer" / "task-guide-architecture.md",
        REPO_ROOT / "docs" / "user" / "workflows" / "connectivity-analysis.md",
        REPO_ROOT / "docs" / "user" / "workflows" / "neuconn-app.md",
        REPO_ROOT / "docs" / "user" / "workflows" / "fmriprep-hpc-workflow.md",
        REPO_ROOT / "tests" / "test_functional_docs_truth.py",
        REPO_ROOT / "tests" / "e2e" / "functional_doc_capture.py",
        REPO_ROOT / "tests" / "test_functional_guide_docs.py",
        REPO_ROOT / "docs" / "user" / "workflows" / "functional-preprocessing.md",
        REPO_ROOT / "docs" / "user" / "workflows" / "functional-preprocessing-workflows.md",
        REPO_ROOT / "docs" / "user" / "workflows" / "functional-analysis.md",
        REPO_ROOT / "docs" / "user" / "workflows" / "functional-analysis-workflows.md",
        REPO_ROOT / "docs" / "user" / "workflows" / "assets" / "functional-preprocessing",
        REPO_ROOT / "docs" / "user" / "workflows" / "assets" / "functional-analysis",
        REPO_ROOT / "neuconn_app" / "static" / "functional_preprocessing_guide.xml",
        REPO_ROOT / "neuconn_app" / "static" / "functional_analysis_guide.xml",
        REPO_ROOT / "neuconn_app" / "utils" / "guide_launcher.py",
        REPO_ROOT / "neuconn_app" / "pages_fmri" / "preprocessing" / "08_preprocessing_guide.py",
        REPO_ROOT / "neuconn_app" / "pages_connectivity" / "00_Functional_Analysis_Guide.py",
        REPO_ROOT / "tests" / "test_functional_guide_launcher.py",
        REPO_ROOT / "tests" / "test_functional_doc_capture_safety.py",
        REPO_ROOT / "tests" / "e2e" / "test_functional_guides.py",
        REPO_ROOT / "tests" / "seed_catalog_fixtures.py",
        REPO_ROOT / "tests" / "test_seed_catalog.py",
        REPO_ROOT / "tests" / "test_seed_catalog_real_data_integration.py",
        REPO_ROOT / "docs" / "developer" / "seed-catalog-test-fixtures.md",
        GROUP_SUBMIT_WRAPPER,
    ]
    findings = scanner.scan(paths, scan_ports=True)
    errors = [f for f in findings if f.severity == "error"]
    assert errors == [], [f"{f.path}:{f.line}:{f.rule}:{f.detail}" for f in errors]


def test_ingest_lane_is_clean(scanner) -> None:
    """``tests/ingest`` is gated by the source privacy gate in CI."""
    findings = scanner.scan([REPO_ROOT / "tests" / "ingest"], scan_ports=True)
    errors = [f for f in findings if f.severity == "error"]
    assert errors == [], [f"{f.path}:{f.line}:{f.rule}:{f.detail}" for f in errors]


def test_workflow_source_gate_path_list_is_clean(scanner) -> None:
    """The exact CI source-gate path list must scan zero findings.

    The list is read from ``.github/workflows/playwright.yml`` so the test
    cannot silently drift away from what CI actually runs.
    """
    import re

    workflow = (REPO_ROOT / ".github" / "workflows" / "playwright.yml").read_text(
        encoding="utf-8"
    )
    block = workflow.split("Source privacy gate", 1)[1]
    block = block.split("- name:", 1)[0]
    listed = re.findall(r"^\s{10}(\S+)\s*\\?\s*$", block, flags=re.MULTILINE)
    assert listed, "could not parse the source privacy gate path list"

    paths = [REPO_ROOT / rel for rel in listed]
    missing = [rel for rel, path in zip(listed, paths) if not path.exists()]
    assert not missing, missing

    findings = scanner.scan(paths, scan_ports=True)
    errors = [f for f in findings if f.severity == "error"]
    assert errors == [], [f"{f.path}:{f.line}:{f.rule}:{f.detail}" for f in errors]


# ---------------------------------------------------------------------------
# Legacy group-submit project roots (no hardcoded project / user defaults)
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Legacy group-submit project roots (no hardcoded project / user defaults)
# ---------------------------------------------------------------------------


def test_group_submit_wrapper_is_covered_by_the_ci_privacy_gate() -> None:
    """The wrapper must be listed in the workflow's ``--gate --paths`` block.

    It used to be excluded as a named, reviewed exception because it carried
    absolute-user-path project defaults.  Those defaults are gone, so the file
    is now scanned by CI like every other active source.
    """
    workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
    gate_block = workflow.split("Source privacy gate", 1)[1].split("A3 registry check", 1)[0]
    assert "script/hpc_submit_group_level.py" in gate_block
    # And it must also be covered by this module's own gate test above.
    assert GROUP_SUBMIT_WRAPPER.is_file()


def test_seed_catalog_fixture_is_covered_by_the_ci_privacy_gate(scanner) -> None:
    """The synthetic seed-catalog fixture and its tests must be scanned by CI.

    The fixture writes a synthetic XCP-D tree with real atlas label
    vocabularies, so it has to stay inside the source privacy gate: a real
    subject label or an absolute user path must never creep into it.
    """
    workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
    gate_block = workflow.split("Source privacy gate", 1)[1].split("A3 registry check", 1)[0]
    listed = [
        "tests/seed_catalog_fixtures.py",
        "tests/test_seed_catalog.py",
        "tests/test_seed_catalog_real_data_integration.py",
        "docs/developer/seed-catalog-test-fixtures.md",
    ]
    for relative in listed:
        assert relative in gate_block, relative
        path = REPO_ROOT / relative
        assert path.is_file(), path
        findings = scanner.scan([path], scan_ports=True)
        errors = [f for f in findings if f.severity == "error"]
        assert errors == [], [f"{f.path}:{f.line}:{f.rule}:{f.detail}" for f in errors]


def test_group_submit_wrapper_has_no_hardcoded_project_or_user_path(scanner) -> None:
    """No default project / remote-project constant and no absolute user path."""
    source = GROUP_SUBMIT_WRAPPER.read_text(encoding="utf-8")

    for name in LEGACY_DEFAULT_CONSTANTS:
        assert name not in source, f"{name} must not exist any more"

    assert ABS_HOME not in source, "no absolute user home path may remain"
    assert not re.search(r'=\s*"' + re.escape("/" + "home" + "/"), source)

    findings = scanner.scan_file(GROUP_SUBMIT_WRAPPER, scan_ports=True)
    assert findings == [], [
        f"{f.path}:{f.line}:{f.rule}:{f.detail}" for f in findings
    ]


def test_group_submit_wrapper_refuses_missing_roots_before_any_write(
    tmp_path: Path, capsys
) -> None:
    """Both roots are mandatory; a missing one fails before anything is written."""
    wrapper = _load_group_submit_wrapper()
    log_dir = tmp_path / "logs"

    result = wrapper.submit_group_level_jobs(
        subject_job_id="12345",
        dry_run=True,
        log_dir=str(log_dir),
    )

    assert result is None
    assert "project_dir" in capsys.readouterr().err
    # No logger, no log directory, no SLURM script, no submission record.
    assert not log_dir.exists()
    assert list(tmp_path.iterdir()) == []


def test_group_submit_wrapper_refuses_missing_remote_root_before_any_write(
    tmp_path: Path, capsys
) -> None:
    """A valid local root does not license a missing remote root."""
    wrapper = _load_group_submit_wrapper()
    log_dir = tmp_path / "logs"

    result = wrapper.submit_group_level_jobs(
        subject_job_id="12345",
        dry_run=True,
        log_dir=str(log_dir),
        project_dir=str(tmp_path),
    )

    assert result is None
    assert "remote_project_dir" in capsys.readouterr().err
    assert not log_dir.exists()


@pytest.mark.parametrize(
    "bad_remote",
    [
        "",
        "   ",
        "relative/project",
        "${base}/project",
        "/" + "path" + "/to/project",
        "<project>",
        "/remote/../escape",
        # This project's own documented example root (AGENTS.md section 3 and
        # neuconn_app/config/default_config.yaml) is a placeholder, not a real
        # location, and must never reach a connection.
        "/" + "home" + "/" + "username" + "/" + "project",
        "/" + "Home" + "/" + "Username" + "/" + "Project",
        "/" + "HOME" + "/" + "USERNAME" + "/" + "PROJECT",
        "/" + "home" + "/" + "username" + "/" + "project" + "/",
        "/" + "/" + "home" + "/" + "/" + "username" + "/" + "/" + "project",
        "/" + "home" + "/" + "username" + "/" + "." + "/" + "project",
        "/" + "home" + "/" + "user" + "/" + "project",
        "/srv/" + "username" + "/data",
        "/srv/your-name/data",
        "/srv/placeholder/data",
        "/srv/replace_me/data",
        "/srv/CHANGE_ME/data",
    ],
)
def test_group_submit_wrapper_refuses_placeholder_and_unsafe_remote_roots(
    tmp_path: Path, capsys, bad_remote: str
) -> None:
    wrapper = _load_group_submit_wrapper()
    log_dir = tmp_path / "logs"

    result = wrapper.submit_group_level_jobs(
        subject_job_id="12345",
        dry_run=True,
        log_dir=str(log_dir),
        project_dir=str(tmp_path),
        remote_project_dir=bad_remote,
    )

    assert result is None
    assert "remote_project_dir" in capsys.readouterr().err
    assert not log_dir.exists()


@pytest.mark.parametrize(
    "good_remote",
    [
        "/srv/studies/longevity",
        "/srv/projects/walking-intervention",
        "/opt/projects/long",
        "/data/proj/user_study",
        # A bare ``user`` / ``project`` segment is a legitimate component and
        # must NOT be mistaken for a placeholder.
        "/srv/user/project",
        "/srv/project/user",
    ],
)
def test_group_submit_wrapper_accepts_valid_explicit_remote_roots(
    tmp_path: Path, good_remote: str
) -> None:
    """Placeholder detection must not refuse legitimate explicit roots."""
    wrapper = _load_group_submit_wrapper()

    assert (
        wrapper.validate_project_root(
            good_remote, flag="remote_project_dir", remote=True
        )
        == good_remote
    )


def test_group_submit_wrapper_normalizes_before_matching_placeholders() -> None:
    """Normalization collapses separators and ``.`` but never resolves ``..``."""
    wrapper = _load_group_submit_wrapper()

    assert wrapper.normalize_project_root("/a//b/./c/") == "/a/b/c"
    assert wrapper.normalize_project_root("a//b") == "a/b"
    # ``..`` is preserved so the traversal refusal can see it.
    assert wrapper.normalize_project_root("/a/../b") == "/a/../b"


def test_group_submit_wrapper_refuses_traversal_in_the_remote_root_only() -> None:
    wrapper = _load_group_submit_wrapper()

    with pytest.raises(ValueError, match=r"'\.\.' segment"):
        wrapper.validate_project_root(
            "/remote/../escape", flag="remote_project_dir", remote=True
        )
