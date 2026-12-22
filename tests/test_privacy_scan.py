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
    target = tmp_path / "a.py"
    target.write_text(
        'IDS = ["sub-001", "sub-002", "sub-901", "sub-902", "sub-089"]\n',
        encoding="utf-8",
    )
    assert scanner.scan_file(target) == []


def test_real_subject_range_boundaries(scanner) -> None:
    pattern = scanner.RULES["real_subject_id"]
    for inside in ("sub-033", "sub-050", "sub-082"):
        assert pattern.search(inside), inside
    for outside in ("sub-032", "sub-083", "sub-001", "sub-901", "sub-902"):
        assert not pattern.search(outside), outside


def test_flags_absolute_user_path(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text(f'P = "{ABS_HOME}proj"\n', encoding="utf-8")
    assert "absolute_user_path" in _rules(scanner.scan_file(target))


def test_flags_email_and_hospital_id(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text(
        f'MAIL = "someone@example.org"\nPID = "{HOSPITAL_ID}"\n', encoding="utf-8"
    )
    rules = _rules(scanner.scan_file(target))
    assert "email_address" in rules
    assert "patient_identifier" in rules


def test_flags_patient_name_only_in_patient_context(scanner, tmp_path: Path) -> None:
    named = tmp_path / "named.py"
    named.write_text('X = {"patient_name": "SYNTHETIC PATIENT ONE"}\n', encoding="utf-8")
    assert "patient_name_literal" in _rules(scanner.scan_file(named))

    benign = tmp_path / "benign.py"
    benign.write_text('X = {"title": "SYNTHETIC PATIENT ONE"}\n', encoding="utf-8")
    assert scanner.scan_file(benign) == []


def test_flags_birth_date_in_birth_context(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text('ds.PatientBirthDate = "19500101"\n', encoding="utf-8")
    assert "birth_date_literal" in _rules(scanner.scan_file(target))


def test_flags_real_credentials_path(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text(
        'P = ".neuconn/auth/" + "admin" + "_password.txt"\n', encoding="utf-8"
    )
    # Built at runtime by the scanner pattern, so assert against a literal file.
    literal = tmp_path / "b.py"
    literal.write_text(
        'P = ".neuconn/auth/admin_password.txt"\n', encoding="utf-8"
    )
    assert "real_credentials_path" in _rules(scanner.scan_file(literal))


def test_flags_real_data_reference(scanner, tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text('P = REPO_ROOT / "bids/sub-001"\n', encoding="utf-8")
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
        GROUP_SUBMIT_WRAPPER,
    ]
    findings = scanner.scan(paths, scan_ports=True)
    errors = [f for f in findings if f.severity == "error"]
    assert errors == [], [f"{f.path}:{f.line}:{f.rule}:{f.detail}" for f in errors]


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
