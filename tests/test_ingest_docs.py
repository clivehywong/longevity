"""Static validation for the illustrated DICOM ingest guide and the task guide.

These tests are deliberately static: they read both documents, the promoted PNG
assets and the capture manifest. No browser, no pixel comparison and no golden
images are involved, so the whole file runs in the ordinary unit lane.

What is checked
---------------
* every local link, image and ``#anchor`` in both documents resolves;
* every image has descriptive alt text and a caption that says the data is
  synthetic;
* no orphan image, no reference to ``docs/test-results``;
* the manifest is complete and exact: every capture file is declared, every
  declared file exists, hashes and sizes match, anchors and alt text match the
  document that uses the capture, provenance and review attestations are present
  and honest;
* every issue row is well formed, every actionable row points at a procedure
  that uses the five required headings and either names a capture or carries a
  rationale, and every reference/internal row carries a rationale;
* the task guide carries the task index, every required workflow and the
  headings every workflow must use;
* PNG budgets: readable, non-empty, broad dimensions, per-image and total size,
  no embedded PNG text metadata;
* no two captures are byte-identical unless the manifest justifies it;
* the assets are not gitignored.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import struct
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GUIDE = REPO_ROOT / "docs" / "user" / "workflows" / "dicom-ingest.md"
TASK_GUIDE = REPO_ROOT / "docs" / "user" / "workflows" / "dicom-ingest-workflows.md"
ASSETS = REPO_ROOT / "docs" / "user" / "workflows" / "assets" / "dicom-ingest"
MANIFEST = ASSETS / "capture-manifest.json"
HARNESS = REPO_ROOT / "tests" / "e2e" / "ingest_doc_capture.py"

MAX_BYTES_PER_IMAGE = 300_000
MAX_TOTAL_BYTES = 12_000_000
MIN_WIDTH = 200
MAX_WIDTH = 1600
TARGET_WIDTH = 900

REQUIRED_PROCEDURE_HEADINGS = (
    "When you see this",
    "What it means",
    "Steps",
    "Expected result",
    "If still blocked",
)

REQUIRED_WORKFLOW_HEADINGS = (
    "Use this when",
    "Starting state",
    "Steps",
    "Decision branches",
    "Expected final state",
    "What not to do",
)

WORKFLOW_COUNT = 12

#: Every workflow the task guide must carry. The numbering and the index are
#: derived from the document itself, so adding a workflow later only means
#: adding its slug here.
REQUIRED_WORKFLOW_SLUGS = (
    "1-register-a-new-participant-and-upload-ses-01",
    "2-add-ses-02-for-an-existing-participant",
    "3-replace-or-supplement-an-existing-session",
    "4-resolve-a-bids-filename-or-mapping-conflict",
    "5-resolve-a-participant-name-or-identity-conflict",
    "6-correct-a-pending-upload-assigned-to-the-wrong-subject-or-session",
    "7-correct-committed-data-assigned-to-the-wrong-subject-or-session",
    "8-handle-a-mixed-participant-upload",
    "9-handle-a-missing-acquisition-dropout-or-restoration",
    "10-resolve-protocol-conversion-or-worker-failures",
    "11-recover-historical-bids-or-investigate-integrity-discrepancies",
    "12-upload-many-sessions-or-import-an-already-staged-inbox-tree",
)

ACTIONABLE = {"documented", "shared", "not-screenshotable"}
DISPOSITIONS = ACTIONABLE | {"reference", "internal"}


def _slug(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s+", "-", text)


def _sections(text: str) -> dict[str, list[str]]:
    """Heading slug -> the body lines that follow it (until the next heading)."""

    out: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        match = re.match(r"^(#{2,6})\s+(.*)$", line)
        if match:
            current = _slug(match.group(2))
            out.setdefault(current, [])
        elif current is not None:
            out[current].append(line)
    return out


def _image_refs(text: str) -> list[tuple[str, str]]:
    """Every ``![alt](path)`` image reference, with or without list indentation."""

    return re.findall(r"^\s*!\[(.*?)\]\(([^)]+)\)\s*$", text, re.M)


@pytest.fixture(scope="module")
def guide_text() -> str:
    return GUIDE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def guide_lines(guide_text: str) -> list[str]:
    return guide_text.splitlines()


@pytest.fixture(scope="module")
def headings(guide_lines: list[str]) -> dict[str, list[str]]:
    """Heading slug -> the body lines that follow it (until the next heading)."""

    return _sections("\n".join(guide_lines))


@pytest.fixture(scope="module")
def task_text() -> str:
    return TASK_GUIDE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def task_lines(task_text: str) -> list[str]:
    return task_text.splitlines()


@pytest.fixture(scope="module")
def task_headings(task_text: str) -> dict[str, list[str]]:
    return _sections(task_text)


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def captures(manifest: dict) -> list[dict]:
    return manifest["captures"]


@pytest.fixture(scope="module")
def issue_rows(manifest: dict) -> list[dict]:
    return manifest["issue_coverage"]


# ---------------------------------------------------------------------------
# Guide structure
# ---------------------------------------------------------------------------


def test_guide_exists_and_is_substantial(guide_text: str) -> None:
    assert GUIDE.is_file()
    assert len(guide_text.splitlines()) > 700


def test_normal_path_is_numbered_and_complete(guide_lines: list[str]) -> None:
    steps = [line for line in guide_lines if re.match(r"^### \d+\. ", line)]
    assert len(steps) >= 10, steps
    numbers = [int(re.match(r"^### (\d+)\. ", line).group(1)) for line in steps]
    assert numbers == list(range(1, len(numbers) + 1)), numbers


def _issue_procedure_slugs(guide_text: str) -> list[str]:
    """Every ``###`` heading inside the "## Issue procedures" section."""

    body = guide_text.split("## Issue procedures", 1)[1].split("\n## ", 1)[0]
    return [
        _slug(match.group(1))
        for match in re.finditer(r"^###\s+(.*)$", body, re.M)
    ]


def test_issue_procedures_use_the_required_headings(
    guide_text: str, headings: dict[str, list[str]], issue_rows: list[dict]
) -> None:
    procedures = _issue_procedure_slugs(guide_text)
    assert len(procedures) >= 25, procedures
    for slug in procedures:
        text = "\n".join(headings.get(slug, []))
        for name in REQUIRED_PROCEDURE_HEADINGS:
            assert f"**{name}:**" in text, f"{slug} is missing '{name}'"
        assert "**Role:**" in text, f"{slug} does not state the role"
        assert "**Commit gate:**" in text, f"{slug} does not state the commit gate"
        assert "**Data, backup and audit:**" in text, f"{slug} does not state the data impact"
    for row in issue_rows:
        if row["disposition"] in ACTIONABLE:
            assert row["guide_anchor"].lstrip("#") in procedures, row["id"]


def test_all_local_links_resolve(guide_text: str) -> None:
    broken = []
    for target in re.findall(r"\]\(([^)#][^)]*)\)", guide_text):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        path = target.split("#", 1)[0]
        if not path:
            continue
        if not (GUIDE.parent / path).exists():
            broken.append(target)
    assert broken == [], broken


def test_all_anchor_links_resolve(guide_text: str, headings: dict[str, list[str]]) -> None:
    broken = sorted(
        {
            anchor
            for anchor in re.findall(r"\]\(#([^)]+)\)", guide_text)
            if anchor not in headings
        }
    )
    assert broken == [], broken


def test_quick_issue_index_exists(guide_text: str) -> None:
    assert "## Quick issue index" in guide_text
    index = guide_text.split("## Quick issue index", 1)[1].split("\n## ", 1)[0]
    rows = [line for line in index.splitlines() if line.startswith("|") and "](" in line]
    assert len(rows) >= 25, len(rows)


def test_loneliness_differences_are_identified(guide_text: str) -> None:
    assert "## Longevity and Loneliness differences" in guide_text
    assert "task-task_bold" in guide_text or "Task fMRI" in guide_text
    assert "no DWI sequence configured" in guide_text


def test_provenance_section_is_honest(guide_text: str) -> None:
    assert "## About the screenshots" in guide_text
    for phrase in (
        "staged, synthetic demonstrations",
        "tests/e2e/ingest_doc_capture.py",
        "never writes into `docs/`",
    ):
        assert phrase in guide_text, phrase
    assert "quarantined" in guide_text


def test_guide_does_not_reference_test_results(guide_text: str) -> None:
    assert "docs/test-results" not in guide_text


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n"), path
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def _png_text_chunks(data: bytes) -> list[str]:
    out = []
    offset = 8
    while offset + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[offset : offset + 8])
        payload = data[offset + 8 : offset + 8 + length]
        if ctype in (b"tEXt", b"iTXt", b"zTXt"):
            out.append(payload.decode("utf-8", errors="replace"))
        offset = offset + 8 + length + 4
        if ctype == b"IEND":
            break
    return out


def test_images_exist_and_are_referenced(guide_text: str, task_text: str) -> None:
    referenced = {
        Path(p).name for _alt, p in _image_refs(guide_text) + _image_refs(task_text)
    }
    on_disk = {p.name for p in ASSETS.glob("*.png")}
    assert referenced == on_disk, sorted(referenced ^ on_disk)


def test_every_image_has_alt_text_and_synthetic_caption(guide_lines: list[str]) -> None:
    for index, line in enumerate(guide_lines):
        match = re.match(r"^!\[(.*?)\]\(([^)]+)\)\s*$", line)
        if not match:
            continue
        alt, path = match.group(1), match.group(2)
        assert len(alt.split()) >= 6, f"{path}: alt text is not descriptive"
        window = "\n".join(guide_lines[index + 1 : index + 4])
        assert "Synthetic demo data." in window, f"{path}: caption is missing"


def test_png_files_are_readable_within_budgets() -> None:
    files = sorted(ASSETS.glob("*.png"))
    assert files
    total = 0
    for path in files:
        data = path.read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n"), path
        assert len(data) > 0, path
        width, height = _png_size(path)
        assert MIN_WIDTH <= width <= MAX_WIDTH, (path.name, width)
        # Single-line control strips (a checkbox row, an expander header) are
        # intentional tight crops; anything below 20px is a rendering accident.
        assert height >= 20, (path.name, height)
        assert len(data) <= MAX_BYTES_PER_IMAGE, (path.name, len(data))
        assert _png_text_chunks(data) == [], f"{path.name} carries PNG text metadata"
        total += len(data)
    assert total <= MAX_TOTAL_BYTES, total


def _git_visible(rel: str) -> set[str]:
    """Names git considers tracked or untracked-but-not-ignored under *rel*.

    ``--cached --others --exclude-standard`` covers both states, so the probe
    keeps working after the assets are committed (where ``--others`` alone
    would report nothing).
    """

    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", rel],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr
    return {Path(line).name for line in result.stdout.splitlines() if line.strip()}


def test_assets_are_not_gitignored() -> None:
    """The promoted PNGs must survive ``*.png`` in .gitignore."""

    listed = _git_visible(str(ASSETS.relative_to(REPO_ROOT)))
    expected = {p.name for p in ASSETS.glob("*.png")} | {"capture-manifest.json"}
    assert expected <= listed, sorted(expected - listed)


def test_ignore_rules_do_not_cover_the_assets() -> None:
    """The rules themselves must not match, tracked or not.

    ``git check-ignore --no-index`` evaluates the ignore rules without
    consulting the index, so an asset cannot pass merely because it is already
    committed.
    """

    expected = sorted(ASSETS.glob("*.png")) + [MANIFEST]
    ignored = []
    for path in expected:
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", "-q", str(path.relative_to(REPO_ROOT))],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
        )
        assert result.returncode in (0, 1), result.stderr
        if result.returncode == 0:
            ignored.append(str(path.relative_to(REPO_ROOT)))
    assert ignored == [], ignored


def test_git_visibility_probe_also_reports_tracked_files() -> None:
    """Regression: the probe must not depend on the assets being untracked."""

    tracked = REPO_ROOT / "docs" / "user" / "workflows" / "README.md"
    assert tracked.is_file()
    assert tracked.name in _git_visible(str(tracked.relative_to(REPO_ROOT)))


# ---------------------------------------------------------------------------
# Manifest: captures
# ---------------------------------------------------------------------------


def test_manifest_records_the_current_harness(manifest: dict) -> None:
    digest = hashlib.sha256(HARNESS.read_bytes()).hexdigest()
    assert manifest["harness_sha256"] == digest


def test_manifest_shape(manifest: dict) -> None:
    assert manifest["schema_version"] == 1
    assert manifest["guide"] == "docs/user/workflows/dicom-ingest.md"
    assert manifest["generated_by"] == "tests/e2e/ingest_doc_capture.py"
    assert isinstance(manifest["captures"], list) and manifest["captures"]
    assert isinstance(manifest["issue_coverage"], list) and manifest["issue_coverage"]
    assert "budgets" in manifest and "coverage_rules" in manifest
    assert manifest["provenance_note"]


def test_manifest_declares_both_documents(manifest: dict) -> None:
    assert manifest["documents"] == [
        "docs/user/workflows/dicom-ingest.md",
        "docs/user/workflows/dicom-ingest-workflows.md",
    ]
    assert manifest["capture_document_rule"].strip()
    assert manifest["harness_note"].strip()


def _capture_documents(row: dict) -> list[tuple[Path, str]]:
    """The (document, anchor) pairs a capture row claims to be used by."""

    if row.get("documents"):
        return [
            (REPO_ROOT / entry["path"], entry["anchor"].lstrip("#"))
            for entry in row["documents"]
        ]
    assert row["guide_anchor"], row["filename"]
    return [(GUIDE, row["guide_anchor"].lstrip("#"))]


def test_capture_rows_are_complete_and_exact(
    captures: list[dict],
    guide_text: str,
    task_text: str,
    headings: dict[str, list[str]],
    task_headings: dict[str, list[str]],
) -> None:
    sections_by_doc = {GUIDE: headings, TASK_GUIDE: task_headings}
    alt_by_image: dict[str, set[str]] = {}
    for text in (guide_text, task_text):
        for alt, path in _image_refs(text):
            alt_by_image.setdefault(Path(path).name, set()).add(alt)

    seen = set()
    for row in captures:
        required = {
            "filename",
            "guide_anchor",
            "scenario_source",
            "focus",
            "alt_text",
            "provenance",
            "synthetic_identities",
            "sha256",
            "bytes",
            "width",
            "height",
            "review",
        }
        assert set(row) >= required, row["filename"]
        assert row["filename"] not in seen
        seen.add(row["filename"])
        path = ASSETS / row["filename"]
        assert path.is_file(), row["filename"]
        data = path.read_bytes()
        assert hashlib.sha256(data).hexdigest() == row["sha256"], row["filename"]
        assert len(data) == row["bytes"], row["filename"]
        width, height = _png_size(path)
        assert (width, height) == (row["width"], row["height"]), row["filename"]
        assert row["alt_text"] in alt_by_image.get(row["filename"], set()), row["filename"]
        for document, anchor in _capture_documents(row):
            assert anchor in sections_by_doc[document], (row["filename"], anchor)
        if row.get("documents"):
            assert row["guide_anchor"] is None, row["filename"]
        assert row["provenance"] in {"driven", "staged"}
        assert row["scenario_source"].startswith("tests/e2e/ingest_doc_capture.py::")
        assert row["focus"].strip()
        identities = row["synthetic_identities"]
        assert identities["subjects"] == ["sub-901", "sub-902", "sub-957"]
        assert identities["sessions"] == ["ses-01", "ses-02"]
        assert identities["birth_dates"] == []
        assert all(name.startswith("SYNTHETIC^") for name in identities["dicom_patient_names"])


def test_declared_capture_documents_actually_use_the_capture(
    captures: list[dict], guide_text: str, task_text: str
) -> None:
    """A row may only declare a document that really embeds the image."""

    text_by_doc = {GUIDE: guide_text, TASK_GUIDE: task_text}
    problems = []
    for row in captures:
        for document, anchor in _capture_documents(row):
            if row["filename"] not in text_by_doc[document]:
                problems.append((row["filename"], str(document)))
    assert problems == [], problems


def test_capture_review_attestations(captures: list[dict]) -> None:
    for row in captures:
        review = row["review"]
        assert review["reviewed_by"].strip()
        assert "implementer" in review["reviewed_by"].lower()
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", review["reviewed_on"])
        assert review["readable_at_final_width"] is True
        assert review["pixels_clear"] is True
        assert review["notes"].strip()


def test_wide_captures_declare_a_width_exception(captures: list[dict]) -> None:
    for row in captures:
        if row["width"] > TARGET_WIDTH:
            assert row["width_exception_reason"].strip(), row["filename"]


def test_no_duplicate_capture_bytes(captures: list[dict]) -> None:
    by_hash: dict[str, list[str]] = {}
    for row in captures:
        by_hash.setdefault(row["sha256"], []).append(row["filename"])
    duplicates = {digest: names for digest, names in by_hash.items() if len(names) > 1}
    assert duplicates == {}, duplicates


def test_capture_budget_totals(captures: list[dict]) -> None:
    total = sum(row["bytes"] for row in captures)
    assert total <= MAX_TOTAL_BYTES, total
    assert len(captures) >= 20


# ---------------------------------------------------------------------------
# Manifest: issue coverage
# ---------------------------------------------------------------------------


def test_issue_rows_are_well_formed(issue_rows: list[dict]) -> None:
    ids = [row["id"] for row in issue_rows]
    assert len(ids) == len(set(ids)), "issue ids must be unique"
    for row in issue_rows:
        assert set(row) >= {
            "id",
            "area",
            "source",
            "symptoms",
            "disposition",
            "role",
            "block_effect",
            "guide_anchor",
            "capture_ids",
            "rationale",
        }, row["id"]
        assert row["disposition"] in DISPOSITIONS, row["id"]
        assert row["symptoms"], row["id"]
        assert row["source"].strip()
        assert row["role"].strip()
        assert row["block_effect"].strip()
        assert row["guide_anchor"].startswith("#")


def test_issue_anchors_resolve(issue_rows: list[dict], headings: dict[str, list[str]]) -> None:
    missing = [
        row["id"] for row in issue_rows if row["guide_anchor"].lstrip("#") not in headings
    ]
    assert missing == [], missing


def test_actionable_rows_have_a_procedure(
    issue_rows: list[dict], headings: dict[str, list[str]], captures: list[dict]
) -> None:
    known = {row["filename"].replace(".png", "") for row in captures}
    for row in issue_rows:
        if row["disposition"] not in ACTIONABLE:
            continue
        body = "\n".join(headings[row["guide_anchor"].lstrip("#")])
        for name in REQUIRED_PROCEDURE_HEADINGS:
            assert f"**{name}:**" in body, (row["id"], name)
        assert row["capture_ids"] or row["rationale"].strip(), row["id"]
        for capture_id in row["capture_ids"]:
            assert capture_id in known, (row["id"], capture_id)


def test_cited_captures_appear_in_their_anchored_procedure(
    issue_rows: list[dict], headings: dict[str, list[str]]
) -> None:
    """A row may only cite evidence that the reader can actually see there."""

    problems = []
    for row in issue_rows:
        body = "\n".join(headings.get(row["guide_anchor"].lstrip("#"), []))
        for capture_id in row["capture_ids"]:
            if f"{capture_id}.png" not in body:
                problems.append((row["id"], row["guide_anchor"], capture_id))
    assert problems == [], problems


def test_non_actionable_rows_have_a_rationale(issue_rows: list[dict]) -> None:
    for row in issue_rows:
        if row["disposition"] in {"reference", "internal"}:
            assert row["rationale"].strip(), row["id"]


def test_not_screenshotable_rows_have_a_rationale(issue_rows: list[dict]) -> None:
    for row in issue_rows:
        if row["disposition"] == "not-screenshotable":
            assert row["rationale"].strip(), row["id"]
            assert row["capture_ids"] == [], row["id"]


def test_coverage_rules_are_declared(manifest: dict) -> None:
    rules = manifest["coverage_rules"]
    assert set(rules["dispositions"]) == DISPOSITIONS
    assert set(rules["actionable_dispositions"]) == ACTIONABLE
    assert "no mathematical" in rules["rule"]


def test_every_capture_is_used_by_at_least_one_issue_row_or_the_normal_path(
    captures: list[dict],
    issue_rows: list[dict],
    guide_text: str,
    task_text: str,
    headings: dict[str, list[str]],
) -> None:
    used = {cid for row in issue_rows for cid in row["capture_ids"]}
    normal_anchors = {"normal-ingest-path"} | {
        slug for slug in headings if re.match(r"^\d+-", slug)
    }
    for row in captures:
        name = row["filename"]
        assert name in guide_text or name in task_text, (
            f"{name} is not referenced by either document"
        )
        if row.get("documents"):
            # A task-guide capture is used by the workflow that declares it;
            # the embedding itself is checked by
            # test_declared_capture_documents_actually_use_the_capture.
            continue
        anchor = row["guide_anchor"].lstrip("#")
        assert name.replace(".png", "") in used or anchor in normal_anchors, (
            f"{name} is not used by any issue row or the normal path"
        )


def _harness_user_home_pattern() -> "re.Pattern[str]":
    """Compile USER_HOME_RE straight from the harness source.

    Importing the harness would pull Playwright and the whole application import
    graph into the ordinary unit lane, so the pattern is read from the module
    source instead.
    """

    tree = ast.parse(HARNESS.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == "USER_HOME_RE"
            for target in node.targets
        ):
            continue
        assert isinstance(node.value, ast.Call), "USER_HOME_RE must be re.compile(...)"
        return re.compile(ast.literal_eval(node.value.args[0]))
    raise AssertionError("USER_HOME_RE was not found in the harness source")


def test_identifier_patterns_reject_windows_user_paths() -> None:
    """The user-home rule must match a normal single-backslash Windows path."""

    pattern = _harness_user_home_pattern()
    backslash = chr(92)
    windows_path = f"C:{backslash}Users{backslash}alice{backslash}project"
    assert pattern.search(windows_path), windows_path
    # Assembled from parts so this source file stays scanner-clean.
    posix_home = "/" + "home" + "/alice/proj"
    mac_home = "/" + "Users" + "/alice/proj"
    assert pattern.search(posix_home), posix_home
    assert pattern.search(mac_home), mac_home
    # The staging root must never be treated as a user-home path.
    assert pattern.search("/tmp/opencode/ingest-doc-capture") is None
    # The scanner must actually consult this rule.
    source = HARNESS.read_text(encoding="utf-8")
    assert '("user home path", USER_HOME_RE)' in source


def test_harness_is_opt_in_and_fail_closed() -> None:
    text = HARNESS.read_text(encoding="utf-8")
    assert "NEUCONN_INGEST_DOC_CAPTURE" in text
    assert "pytest.mark.skipif" in text
    assert "CaptureGuardError" in text
    assert "assert_controlled_environment" in text
    assert "scan_region_text" in text
    assert "test_negative_uncontrolled_environment_aborts_without_writing" in text
    assert "test_negative_unexpected_identifier_aborts_without_writing" in text
    # the harness must never write into docs/
    assert "docs/user/workflows" not in text.replace(
        "docs/user/workflows/assets/dicom-ingest/", ""
    )


# ---------------------------------------------------------------------------
# Task guide
# ---------------------------------------------------------------------------


def _workflow_headings(task_lines: list[str]) -> list[tuple[int, str, str]]:
    """``(number, title, slug)`` for every ``## N. Title`` workflow heading."""

    out = []
    for line in task_lines:
        match = re.match(r"^##\s+(\d+)\.\s+(.*)$", line)
        if match:
            number, title = int(match.group(1)), match.group(2)
            out.append((number, title, _slug(f"{number}. {title}")))
    return out


def test_task_guide_exists_and_points_at_the_detailed_reference(task_text: str) -> None:
    assert TASK_GUIDE.is_file()
    assert len(task_text.splitlines()) > 300
    assert "task-based entry point" in task_text
    assert "[`dicom-ingest.md`](dicom-ingest.md)" in task_text


def test_task_guide_has_the_required_workflows(task_lines: list[str]) -> None:
    workflows = _workflow_headings(task_lines)
    numbers = [number for number, _title, _slug in workflows]
    # Numbering must stay contiguous from 1; the count itself is derived.
    assert numbers == list(range(1, len(numbers) + 1)), numbers
    slugs = [slug for _number, _title, slug in workflows]
    assert len(slugs) == len(set(slugs)), "workflow anchors must be unique"
    missing = [slug for slug in REQUIRED_WORKFLOW_SLUGS if slug not in slugs]
    assert missing == [], missing
    assert len(workflows) >= WORKFLOW_COUNT, len(workflows)


def test_task_index_covers_every_workflow(task_text: str, task_lines: list[str]) -> None:
    assert "## What do you need to do?" in task_text
    index = task_text.split("## What do you need to do?", 1)[1].split("\n## ", 1)[0]
    rows = [line for line in index.splitlines() if line.startswith("|") and "](" in line]
    workflows = _workflow_headings(task_lines)
    assert len(rows) == len(workflows), (len(rows), len(workflows))
    header = [line for line in index.splitlines() if line.startswith("|")][0].lower()
    for column in ("goal", "role", "workflow"):
        assert column in header, column
    for _number, _title, slug in workflows:
        assert f"](#{slug})" in index, slug


def test_every_workflow_uses_the_required_headings(
    task_text: str, task_headings: dict[str, list[str]]
) -> None:
    for _number, _title, slug in _workflow_headings(task_text.splitlines()):
        body = "\n".join(task_headings.get(slug, []))
        assert body.strip(), slug
        for name in REQUIRED_WORKFLOW_HEADINGS:
            assert f"**{name}:**" in body, f"{slug} is missing '{name}'"
        assert "**Role and safety:**" in body, f"{slug} does not state role and safety"


def test_every_workflow_has_steps_branches_and_a_final_state(
    task_text: str, task_headings: dict[str, list[str]]
) -> None:
    for _number, _title, slug in _workflow_headings(task_text.splitlines()):
        body = task_headings.get(slug, [])
        text = "\n".join(body)

        steps = text.split("**Steps:**", 1)[1].split("**Decision branches:**", 1)[0]
        numbered = [line for line in steps.splitlines() if re.match(r"^\s*\d+\. ", line)]
        assert len(numbered) >= 3, (slug, len(numbered))

        branches = text.split("**Decision branches:**", 1)[1].split(
            "**Expected final state:**", 1
        )[0]
        bullets = [line for line in branches.splitlines() if line.strip().startswith("- ")]
        assert len(bullets) >= 2, (slug, len(bullets))

        final = text.split("**Expected final state:**", 1)[1].split(
            "**What not to do:**", 1
        )[0]
        assert len(final.split()) >= 15, slug

        forbidden = text.split("**What not to do:**", 1)[1]
        assert len(forbidden.split()) >= 15, slug


def test_every_workflow_links_to_the_detailed_reference(
    task_text: str, task_headings: dict[str, list[str]]
) -> None:
    for _number, _title, slug in _workflow_headings(task_text.splitlines()):
        body = "\n".join(task_headings.get(slug, []))
        assert "dicom-ingest.md#" in body, f"{slug} does not link the detailed reference"


def test_task_guide_local_links_resolve(task_text: str) -> None:
    broken = []
    for target in re.findall(r"\]\(([^)#][^)]*)\)", task_text):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        path = target.split("#", 1)[0]
        if not path:
            continue
        if not (TASK_GUIDE.parent / path).exists():
            broken.append(target)
    assert broken == [], broken


def test_task_guide_anchor_links_resolve(
    task_text: str, task_headings: dict[str, list[str]]
) -> None:
    broken = []
    for target in re.findall(r"\]\(([^)]+)\)", task_text):
        if target.startswith(("http://", "https://", "mailto:")) or "#" not in target:
            continue
        path, anchor = target.split("#", 1)
        if path:
            document = TASK_GUIDE.parent / path
            if not document.is_file():
                continue
            sections = _sections(document.read_text(encoding="utf-8"))
        else:
            sections = task_headings
        if anchor not in sections:
            broken.append(target)
    assert broken == [], broken


def test_task_guide_images_have_alt_text_and_synthetic_captions(
    task_lines: list[str], captures: list[dict]
) -> None:
    declared = {row["filename"]: row["alt_text"] for row in captures}
    count = 0
    for index, line in enumerate(task_lines):
        match = re.match(r"^\s*!\[(.*?)\]\(([^)]+)\)\s*$", line)
        if not match:
            continue
        count += 1
        alt, path = match.group(1), match.group(2)
        assert len(alt.split()) >= 6, f"{path}: alt text is not descriptive"
        assert declared[Path(path).name] == alt, f"{path}: alt text differs from the manifest"
        window = "\n".join(task_lines[index + 1 : index + 4])
        assert "Synthetic demo data." in window, f"{path}: caption is missing"
    assert count >= 20, count


def test_task_guide_separates_the_kinds_of_problem(task_text: str) -> None:
    """The three distinctions a reader must not confuse are stated explicitly."""

    flat = " ".join(task_text.split())
    assert "A *filename or mapping* conflict" in flat
    assert "An *identity* conflict" in flat
    assert "A pending job can be reassigned, swapped or discarded freely" in flat
    assert "Committed data needs uncommit or migration" in flat
    assert "**administrator-only**" in flat
    assert "Never write PatientName, PatientID or a birth date" in flat


def test_task_guide_does_not_reference_test_results(task_text: str) -> None:
    assert "docs/test-results" not in task_text


def _python_string_constants(rel_path: str) -> set[str]:
    """Return every literal string constant parsed from *rel_path*."""

    tree = ast.parse((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def test_guides_reflect_post_pr21_ra_review_and_identity_workflow(
    guide_text: str,
    task_text: str,
    headings: dict[str, list[str]],
    task_headings: dict[str, list[str]],
    issue_rows: list[dict],
) -> None:
    """Guard post-PR #21 RA workflow order, UI labels, threshold, and boundaries."""

    from neuconn_app.utils.t1_identity import DEFAULT_DUPLICATE_THRESHOLD

    threshold_str = f"{DEFAULT_DUPLICATE_THRESHOLD:.2f}"
    review_strs = _python_string_constants(
        "neuconn_app/pages_ingest/02_review_commit.py"
    )
    verify_strs = _python_string_constants(
        "neuconn_app/pages_ingest/06_verify_identity.py"
    )
    cases_strs = _python_string_constants("neuconn_app/utils/identity_cases.py")

    ui_labels = (
        "Allow replacing existing BIDS files (backed up first)",
        "Checking identity review status…",
        "Update identity key",
        "I confirm these DICOM identifiers belong to this participant",
        "I inspected the registered T1 overlay",
        "🔑 Identity reviewer: update the stored identity key",
        "Identity reviewer override: import despite T1 identity failure",
        "Identity reviewer override: T1 identity check unavailable",
        "Identity reviewer override: import despite DICOM data-check failure",
        "Administrator override: commit despite unresolved identity cases",
        "Commit to BIDS",
    )
    for ui_label in ui_labels:
        assert ui_label in review_strs, f"{ui_label!r} missing in 02_review_commit.py"

    for label, text in (
        ("dicom-ingest-workflows.md", task_text),
        ("dicom-ingest.md", guide_text),
    ):
        flat = " ".join(text.split())
        for ui_label in ui_labels:
            assert ui_label in flat, f"{label}: missing {ui_label!r}"
        assert "identity_duplicate_session" in flat, label
        assert threshold_str in flat, label
        assert "identity_t1_low" in flat, label
        assert "identity_t1_warn" in flat, label
        assert "data_checks" in flat, label
        assert "set_aside" in flat, label
        assert "escalate" in flat and "confirmed_same" in flat, label
        assert "Best NMI" in flat, label
        assert "not shown for anyone" in flat, label
        assert "T1-unavailable override" in flat, label
        assert "identity_confirm" in flat, label
        assert "without `identity_confirm`" in flat, label
        assert "commit_overrides.jsonl" in flat, label
        assert (
            "an administrator updates the stored key once per subject" not in flat
        ), label
        assert (
            "A strong identity conflict requires an administrator decision."
            not in flat
        ), label
        assert (
            "non-admin RAs (even with `identity_confirm`) **cannot** update the stored identity key"
            not in flat
        ), label

    # Key-update-before-Verify-Identity-before-Commit ordering (Major M1).
    wf5_flat = " ".join(
        task_headings["5-resolve-a-participant-name-or-identity-conflict"]
    )
    wf5_steps = wf5_flat.split("**Steps:**", 1)[1].split(
        "**Decision branches:**", 1
    )[0]
    assert (
        wf5_steps.index("Update identity key")
        < wf5_steps.index("Save decision")
        < wf5_steps.index("Commit to BIDS")
    )
    wf5_branches = wf5_flat.split("**Decision branches:**", 1)[1].split(
        "**Expected final state:**", 1
    )[0]
    spelling_branch = wf5_branches.split("PatientName spelling only", 1)[1].split(
        "- **Name not readable", 1
    )[0]
    assert spelling_branch.index("stored key") < spelling_branch.index(
        "Verify Identity"
    )

    mismatch_flat = " ".join(headings["identity-metadata-mismatch"])
    mismatch_steps = mismatch_flat.split("**Steps:**", 1)[1].split(
        "**Expected result:**", 1
    )[0]
    assert (
        mismatch_steps.index("Update identity key")
        < mismatch_steps.index("Save decision")
        < mismatch_steps.index("Commit to BIDS")
    )

    stored_key_flat = " ".join(headings["stored-identity-key"])
    assert (
        stored_key_flat.index("Update identity key")
        < stored_key_flat.index("Verify Identity")
        < stored_key_flat.index("Commit to BIDS")
    )

    # Updated manifest symptom strings match production code constants (m4).
    by_id = {row["id"]: row for row in issue_rows}
    id3_guard_symptoms = [
        s for s in by_id["ID-003"]["symptoms"] if "stored identity key" in s
    ]
    assert len(id3_guard_symptoms) == 4, id3_guard_symptoms
    for symptom in id3_guard_symptoms:
        assert symptom in review_strs, f"ID-003 symptom missing in code: {symptom!r}"

    all_identity_strs = review_strs | verify_strs | cases_strs
    id5_conflict_symptoms = [
        s for s in by_id["ID-005"]["symptoms"] if "strong identity conflict" in s
    ]
    assert len(id5_conflict_symptoms) == 2, id5_conflict_symptoms
    for symptom in id5_conflict_symptoms:
        assert (
            symptom in all_identity_strs
        ), f"ID-005 symptom missing in code: {symptom!r}"


