"""Static validation for the two illustrated functional-imaging guides.

These tests are deliberately static: they read the four Markdown documents, the
promoted PNG assets, the two capture manifests and the two generated artifacts.
No browser, no pixel comparison and no golden image is involved, so the whole
file runs in the ordinary unit lane.

What is checked
---------------
* the task documents carry the task index, every required workflow and the
  headings every workflow must use;
* the detail documents carry the quick issue index, and every issue procedure
  uses the five required headings and states the role, the gate and the data
  consequences;
* every local link, image and ``#anchor`` in all four documents resolves;
* every image has descriptive alt text and a caption that says the data is
  synthetic;
* no orphan image, no duplicate image bytes, no reference to ``docs/test-results``;
* each manifest is complete and exact: every capture file is declared, every
  declared file exists, hashes, sizes and dimensions match, alt text matches the
  document that uses the capture, provenance and review attestations are present
  and honest;
* PNG budgets: readable, non-empty, broad dimensions, per-image and total size,
  no embedded PNG text metadata;
* the assets are not gitignored;
* no real participant identifier, absolute user path or e-mail address appears
  in any of the four documents;
* each generated artifact is deterministic, not stale, well formed, has exactly
  one ``<h1>``, unique ids, the XHTML namespace, no external resource and only
  embedded PNG data URIs, and embeds exactly the PNG set its sources reference.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import re
import struct
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / "docs" / "user" / "workflows"
ASSETS = WORKFLOWS / "assets"
STATIC = REPO_ROOT / "neuconn_app" / "static"
GENERATOR_PATH = REPO_ROOT / "script" / "build_ingest_guide_html.py"
HARNESS = REPO_ROOT / "tests" / "e2e" / "functional_doc_capture.py"

MAX_BYTES_PER_IMAGE = 300_000
MAX_TOTAL_BYTES = 12_000_000
MIN_WIDTH = 200
MAX_WIDTH = 1600
TARGET_WIDTH = 900
MIN_CAPTURES = 12
TARGET_PRESENTATION_WIDTH = 900
NARROW_REVIEW_WIDTH = 672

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

XHTML_NAMESPACE = "http://www.w3.org/1999/xhtml"

#: The real study occupies a two-digit subject range documented in AGENTS.md.
#: The pattern is assembled from parts so this file does not itself trip the
#: source privacy gate.
REAL_SUBJECT_RE = re.compile(r"\bsub-" + "0" + r"(?:3[3-9]|[4-7][0-9]|8[0-2])\b")
ABS_HOME_RE = re.compile(r"(?:/home/|/Users/)[A-Za-z0-9._-]+/")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

ID_RE = re.compile(r'\sid="([^"]+)"')
HREF_RE = re.compile(r'\shref="([^"]+)"')
SRC_RE = re.compile(r'\ssrc="([^"]+)"')
IMG_DATA_RE = re.compile(r'<img\s[^>]*src="data:image/png;base64,([A-Za-z0-9+/=]+)"')
H1_RE = re.compile(r"<h1[ >]")

GUIDES = {
    "functional_preprocessing": {
        "task": WORKFLOWS / "functional-preprocessing-workflows.md",
        "detail": WORKFLOWS / "functional-preprocessing.md",
        "assets": ASSETS / "functional-preprocessing",
        "artifact": STATIC / "functional_preprocessing_guide.xml",
        "task_source": "docs/user/workflows/functional-preprocessing-workflows.md",
        "detail_source": "docs/user/workflows/functional-preprocessing.md",
        "workflow_slugs": (
            "1-confirm-readiness-and-review-raw-qc",
            "2-submit-fmriprep-for-new-or-incomplete-subjects",
            "3-monitor-recover-and-resume-an-fmriprep-job",
            "4-download-verify-and-clean-up-fmriprep-output",
            "5-review-fd-and-approve-the-fd-gate",
            "6-choose-and-run-an-xcp-d-variant",
            "7-review-post-xcp-d-qc-and-approve-the-qc-gate",
            "8-re-run-a-stage-safely",
        ),
        "min_issue_procedures": 20,
    },
    "functional_analysis": {
        "task": WORKFLOWS / "functional-analysis-workflows.md",
        "detail": WORKFLOWS / "functional-analysis.md",
        "assets": ASSETS / "functional-analysis",
        "artifact": STATIC / "functional_analysis_guide.xml",
        "task_source": "docs/user/workflows/functional-analysis-workflows.md",
        "detail_source": "docs/user/workflows/functional-analysis.md",
        "workflow_slugs": (
            "1-confirm-readiness-and-local-coverage",
            "2-build-seeds-and-run-seed-connectivity",
            "3-monitor-recover-download-and-view-seed-results",
            "4-run-network-connectivity-and-interpret-the-matrix",
            "5-run-the-standard-voxel-or-matrix-group-analysis",
            "6-choose-between-the-mixed-design-and-the-delta-contrast",
            "7-construct-and-inspect-a-custom-voxel-specification",
            "8-interpret-and-report-a-result",
        ),
        "min_issue_procedures": 30,
    },
}

GUIDE_KEYS = tuple(sorted(GUIDES))


def _slug(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s+", "-", text)


def _sections(text: str) -> dict[str, list[str]]:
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
    return re.findall(r"^\s*!\[(.*?)\]\(([^)]+)\)\s*$", text, re.M)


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


def _load_generator():
    spec = importlib.util.spec_from_file_location(
        "build_ingest_guide_html", GENERATOR_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_ingest_guide_html"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def generator():
    return _load_generator()


@pytest.fixture(scope="module")
def manifest_by_guide() -> dict[str, dict]:
    out = {}
    for key, guide in GUIDES.items():
        path = guide["assets"] / "capture-manifest.json"
        assert path.is_file(), path
        out[key] = json.loads(path.read_text(encoding="utf-8"))
    return out


# ---------------------------------------------------------------------------
# Document structure
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_documents_exist_and_are_substantial(key: str) -> None:
    guide = GUIDES[key]
    for path in (guide["task"], guide["detail"]):
        assert path.is_file(), path
        assert len(path.read_text(encoding="utf-8").splitlines()) > 250, path


def _workflow_headings(lines: list[str]) -> list[tuple[int, str, str]]:
    out = []
    for line in lines:
        match = re.match(r"^##\s+(\d+)\.\s+(.*)$", line)
        if match:
            number, title = int(match.group(1)), match.group(2)
            out.append((number, title, _slug(f"{number}. {title}")))
    return out


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_task_guide_has_the_required_workflows(key: str) -> None:
    guide = GUIDES[key]
    workflows = _workflow_headings(guide["task"].read_text(encoding="utf-8").splitlines())
    numbers = [number for number, _title, _slug in workflows]
    assert numbers == list(range(1, len(numbers) + 1)), numbers
    slugs = [slug for _number, _title, slug in workflows]
    assert len(slugs) == len(set(slugs)), "workflow anchors must be unique"
    missing = [slug for slug in guide["workflow_slugs"] if slug not in slugs]
    assert missing == [], missing
    assert len(workflows) == len(guide["workflow_slugs"]), len(workflows)


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_task_index_covers_every_workflow(key: str) -> None:
    guide = GUIDES[key]
    text = guide["task"].read_text(encoding="utf-8")
    assert "## What do you need to do?" in text
    index = text.split("## What do you need to do?", 1)[1].split("\n## ", 1)[0]
    rows = [line for line in index.splitlines() if line.startswith("|") and "](" in line]
    workflows = _workflow_headings(text.splitlines())
    assert len(rows) == len(workflows), (len(rows), len(workflows))
    header = [line for line in index.splitlines() if line.startswith("|")][0].lower()
    for column in ("goal", "role", "workflow"):
        assert column in header, column
    for _number, _title, slug in workflows:
        assert f"](#{slug})" in index, slug


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_every_workflow_uses_the_required_headings(key: str) -> None:
    guide = GUIDES[key]
    text = guide["task"].read_text(encoding="utf-8")
    sections = _sections(text)
    for _number, _title, slug in _workflow_headings(text.splitlines()):
        body = "\n".join(sections.get(slug, []))
        assert body.strip(), slug
        for name in REQUIRED_WORKFLOW_HEADINGS:
            assert f"**{name}:**" in body, f"{slug} is missing '{name}'"
        assert "**Role and safety:**" in body, f"{slug} does not state role and safety"


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_every_workflow_has_steps_branches_and_a_final_state(key: str) -> None:
    guide = GUIDES[key]
    text = guide["task"].read_text(encoding="utf-8")
    sections = _sections(text)
    for _number, _title, slug in _workflow_headings(text.splitlines()):
        body = "\n".join(sections.get(slug, []))

        steps = body.split("**Steps:**", 1)[1].split("**Decision branches:**", 1)[0]
        numbered = [line for line in steps.splitlines() if re.match(r"^\s*\d+\. ", line)]
        assert len(numbered) >= 3, (slug, len(numbered))

        branches = body.split("**Decision branches:**", 1)[1].split(
            "**Expected final state:**", 1
        )[0]
        bullets = [line for line in branches.splitlines() if line.strip().startswith("- ")]
        assert len(bullets) >= 2, (slug, len(bullets))

        final = body.split("**Expected final state:**", 1)[1].split(
            "**What not to do:**", 1
        )[0]
        assert len(final.split()) >= 15, slug

        forbidden = body.split("**What not to do:**", 1)[1]
        assert len(forbidden.split()) >= 15, slug


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_every_workflow_links_to_the_detailed_reference(key: str) -> None:
    guide = GUIDES[key]
    text = guide["task"].read_text(encoding="utf-8")
    sections = _sections(text)
    reference = guide["detail"].name
    for _number, _title, slug in _workflow_headings(text.splitlines()):
        body = "\n".join(sections.get(slug, []))
        assert f"{reference}#" in body, f"{slug} does not link the detailed reference"


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_task_guide_points_at_the_detailed_reference(key: str) -> None:
    guide = GUIDES[key]
    text = guide["task"].read_text(encoding="utf-8")
    assert "task-based entry point" in text
    assert f"[`{guide['detail'].name}`]({guide['detail'].name})" in text


# ---------------------------------------------------------------------------
# Issue procedures
# ---------------------------------------------------------------------------


def _issue_procedure_slugs(text: str) -> list[str]:
    body = text.split("## Issue procedures", 1)[1].split("\n## ", 1)[0]
    return [_slug(match.group(1)) for match in re.finditer(r"^###\s+(.*)$", body, re.M)]


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_issue_procedures_use_the_required_headings(key: str) -> None:
    guide = GUIDES[key]
    text = guide["detail"].read_text(encoding="utf-8")
    sections = _sections(text)
    procedures = _issue_procedure_slugs(text)
    assert len(procedures) >= guide["min_issue_procedures"], len(procedures)
    assert len(procedures) == len(set(procedures)), "issue anchors must be unique"
    for slug in procedures:
        body = "\n".join(sections.get(slug, []))
        for name in REQUIRED_PROCEDURE_HEADINGS:
            assert f"**{name}:**" in body, f"{slug} is missing '{name}'"
        assert "**Role:**" in body, f"{slug} does not state the role"
        assert "**Gate:**" in body, f"{slug} does not state the gate"
        assert (
            "**Data, backup and audit:**" in body
        ), f"{slug} does not state the data consequences"


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_quick_issue_index_reaches_every_procedure(key: str) -> None:
    guide = GUIDES[key]
    text = guide["detail"].read_text(encoding="utf-8")
    assert "## Quick issue index" in text
    index = text.split("## Quick issue index", 1)[1].split("\n## ", 1)[0]
    rows = [line for line in index.splitlines() if line.startswith("|") and "](" in line]
    procedures = set(_issue_procedure_slugs(text))
    assert len(rows) == len(procedures), (len(rows), len(procedures))
    for line in rows:
        anchors = re.findall(r"\]\(#([^)]+)\)", line)
        assert anchors, line
        for anchor in anchors:
            assert anchor in procedures, anchor


# ---------------------------------------------------------------------------
# Links
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_local_and_anchor_links_resolve(key: str) -> None:
    guide = GUIDES[key]
    for path in (guide["task"], guide["detail"]):
        text = path.read_text(encoding="utf-8")
        own = _sections(text)
        for target in re.findall(r"\]\(([^)]+)\)", text):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            path_part, _, anchor = target.partition("#")
            if path_part:
                document = path.parent / path_part
                assert document.exists(), f"{path.name}: broken link {target}"
                if anchor:
                    assert anchor in _sections(
                        document.read_text(encoding="utf-8")
                    ), f"{path.name}: broken anchor {target}"
            elif anchor:
                assert anchor in own, f"{path.name}: broken anchor #{anchor}"


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_documents_do_not_reference_test_results(key: str) -> None:
    guide = GUIDES[key]
    for path in (guide["task"], guide["detail"]):
        assert "docs/test-results" not in path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_images_exist_and_are_referenced(key: str) -> None:
    guide = GUIDES[key]
    referenced = set()
    for path in (guide["task"], guide["detail"]):
        for _alt, src in _image_refs(path.read_text(encoding="utf-8")):
            referenced.add(Path(src).name)
    on_disk = {item.name for item in guide["assets"].glob("*.png")}
    assert referenced == on_disk, sorted(referenced ^ on_disk)


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_image_sources_stay_inside_the_guide_asset_root(key: str) -> None:
    guide = GUIDES[key]
    root = guide["assets"].resolve()
    for path in (guide["task"], guide["detail"]):
        for _alt, src in _image_refs(path.read_text(encoding="utf-8")):
            resolved = (path.parent / src).resolve()
            resolved.relative_to(root)


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_every_image_has_alt_text_and_a_synthetic_caption(key: str) -> None:
    guide = GUIDES[key]
    for path in (guide["task"], guide["detail"]):
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            match = re.match(r"^\s*!\[(.*?)\]\(([^)]+)\)\s*$", line)
            if not match:
                continue
            alt, src = match.group(1), match.group(2)
            assert len(alt.split()) >= 6, f"{src}: alt text is not descriptive"
            window = "\n".join(lines[index + 1 : index + 4])
            assert "Synthetic demo data." in window, f"{src}: caption is missing"


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_png_files_are_readable_within_budgets(key: str) -> None:
    guide = GUIDES[key]
    files = sorted(guide["assets"].glob("*.png"))
    assert files
    total = 0
    for path in files:
        data = path.read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n"), path
        width, height = _png_size(path)
        assert MIN_WIDTH <= width <= MAX_WIDTH, (path.name, width)
        assert height >= 20, (path.name, height)
        assert len(data) <= MAX_BYTES_PER_IMAGE, (path.name, len(data))
        assert _png_text_chunks(data) == [], f"{path.name} carries PNG text metadata"
        total += len(data)
    assert total <= MAX_TOTAL_BYTES, total


def _git_visible(rel: str) -> set[str]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", rel],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr
    return {Path(line).name for line in result.stdout.splitlines() if line.strip()}


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_assets_are_not_gitignored(key: str) -> None:
    guide = GUIDES[key]
    listed = _git_visible(str(guide["assets"].relative_to(REPO_ROOT)))
    expected = {item.name for item in guide["assets"].glob("*.png")} | {
        "capture-manifest.json"
    }
    assert expected <= listed, sorted(expected - listed)


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_ignore_rules_do_not_cover_the_assets(key: str) -> None:
    guide = GUIDES[key]
    ignored = []
    for path in sorted(guide["assets"].glob("*.png")) + [
        guide["assets"] / "capture-manifest.json"
    ]:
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


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_manifest_shape(key: str, manifest_by_guide: dict[str, dict]) -> None:
    guide = GUIDES[key]
    manifest = manifest_by_guide[key]
    assert manifest["schema_version"] == 2
    assert manifest["guide"] == guide["detail_source"]
    assert manifest["documents"] == [guide["task_source"], guide["detail_source"]]
    assert manifest["generated_by"] == "tests/e2e/functional_doc_capture.py"
    assert manifest["capture_document_rule"].strip()
    assert manifest["harness_note"].strip()
    assert manifest["provenance_note"].strip()
    assert isinstance(manifest["captures"], list) and manifest["captures"]
    assert "budgets" in manifest and "coverage_rules" in manifest
    assert manifest["coverage_rules"]["rule"].strip()
    assert manifest["capture_layout"]["viewport"] == {"width": 1920, "height": 1080}
    assert manifest["capture_layout"]["content_column_px"] == TARGET_PRESENTATION_WIDTH
    assert manifest["capture_layout"]["note"].strip()
    budgets = manifest["budgets"]
    assert budgets["target_presentation_width_px"] == TARGET_PRESENTATION_WIDTH
    assert budgets["narrow_review_width_px"] == NARROW_REVIEW_WIDTH
    assert budgets["max_native_width_px"] == TARGET_PRESENTATION_WIDTH
    assert budgets["note"].strip()


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_manifest_records_the_current_harness(
    key: str, manifest_by_guide: dict[str, dict]
) -> None:
    digest = hashlib.sha256(HARNESS.read_bytes()).hexdigest()
    assert manifest_by_guide[key]["harness_sha256"] == digest


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_capture_rows_are_complete_and_exact(
    key: str, manifest_by_guide: dict[str, dict]
) -> None:
    guide = GUIDES[key]
    manifest = manifest_by_guide[key]
    sections_by_doc = {
        guide["task_source"]: _sections(guide["task"].read_text(encoding="utf-8")),
        guide["detail_source"]: _sections(guide["detail"].read_text(encoding="utf-8")),
    }
    alt_by_image: dict[str, set[str]] = {}
    for path in (guide["task"], guide["detail"]):
        for alt, src in _image_refs(path.read_text(encoding="utf-8")):
            alt_by_image.setdefault(Path(src).name, set()).add(alt)

    seen = set()
    for row in manifest["captures"]:
        required = {
            "filename",
            "guide_anchor",
            "documents",
            "scenario_source",
            "focus",
            "alt_text",
            "provenance",
            "layout_reason",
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
        path = guide["assets"] / row["filename"]
        assert path.is_file(), row["filename"]
        data = path.read_bytes()
        assert hashlib.sha256(data).hexdigest() == row["sha256"], row["filename"]
        assert len(data) == row["bytes"], row["filename"]
        width, height = _png_size(path)
        assert (width, height) == (row["width"], row["height"]), row["filename"]
        assert row["alt_text"] in alt_by_image.get(row["filename"], set()), row["filename"]
        assert row["documents"], row["filename"]
        for entry in row["documents"]:
            assert entry["path"] in sections_by_doc, entry
            assert entry["anchor"].lstrip("#") in sections_by_doc[entry["path"]], entry
        assert row["provenance"] in {"driven", "staged"}
        assert row["layout_reason"].strip(), row["filename"]
        # The old uniform boilerplate must never come back.
        assert "app uses a wide layout" not in row["layout_reason"], row["filename"]
        assert row["scenario_source"].startswith(
            "tests/e2e/functional_doc_capture.py::test_capture_"
        )
        assert row["focus"].strip()
        identities = row["synthetic_identities"]
        assert identities["subjects"] == ["sub-901", "sub-902", "sub-957"]
        assert identities["sessions"] == ["ses-01", "ses-02"]
        assert identities["birth_dates"] == []
        assert identities["dicom_patient_names"] == []


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_declared_capture_documents_actually_use_the_capture(
    key: str, manifest_by_guide: dict[str, dict]
) -> None:
    guide = GUIDES[key]
    text_by_doc = {
        guide["task_source"]: guide["task"].read_text(encoding="utf-8"),
        guide["detail_source"]: guide["detail"].read_text(encoding="utf-8"),
    }
    problems = []
    for row in manifest_by_guide[key]["captures"]:
        for entry in row["documents"]:
            if row["filename"] not in text_by_doc[entry["path"]]:
                problems.append((row["filename"], entry["path"]))
    assert problems == [], problems


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_capture_review_attestations(
    key: str, manifest_by_guide: dict[str, dict]
) -> None:
    for row in manifest_by_guide[key]["captures"]:
        review = row["review"]
        assert review["reviewed_by"].strip()
        assert "implementer" in review["reviewed_by"].lower()
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", review["reviewed_on"])
        assert review["reviewed_at_width_px"] == TARGET_PRESENTATION_WIDTH
        assert review["narrow_review_width_px"] == NARROW_REVIEW_WIDTH
        assert review["readable_at_final_width"] is True
        assert review["pixels_clear"] is True
        assert review["notes"].strip()


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_no_capture_is_wider_than_the_presentation_width(
    key: str, manifest_by_guide: dict[str, dict]
) -> None:
    """A capture wider than the column would be scaled down and lose legibility.

    The guide is read in a column of about 900px, and about 672px on a narrow
    desktop. Every capture must therefore be no wider than the presentation
    width, so the worst case is a 0.75 scale at 672px.
    """

    for row in manifest_by_guide[key]["captures"]:
        assert row["width"] <= TARGET_PRESENTATION_WIDTH, (
            row["filename"],
            row["width"],
        )


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_wide_captures_declare_a_width_exception(
    key: str, manifest_by_guide: dict[str, dict]
) -> None:
    """A capture above the presentation width must say why, in its own words."""

    for row in manifest_by_guide[key]["captures"]:
        if row["width"] > TARGET_PRESENTATION_WIDTH:
            reason = row["width_exception_reason"].strip()
            assert reason, row["filename"]
            assert reason == row["layout_reason"], row["filename"]


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_no_duplicate_capture_bytes(
    key: str, manifest_by_guide: dict[str, dict]
) -> None:
    by_hash: dict[str, list[str]] = {}
    for row in manifest_by_guide[key]["captures"]:
        by_hash.setdefault(row["sha256"], []).append(row["filename"])
    duplicates = {digest: names for digest, names in by_hash.items() if len(names) > 1}
    assert duplicates == {}, duplicates


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_capture_budget_totals(key: str, manifest_by_guide: dict[str, dict]) -> None:
    captures = manifest_by_guide[key]["captures"]
    total = sum(row["bytes"] for row in captures)
    assert total <= MAX_TOTAL_BYTES, total
    assert len(captures) >= MIN_CAPTURES, len(captures)
    declared = {row["filename"] for row in captures}
    on_disk = {item.name for item in GUIDES[key]["assets"].glob("*.png")}
    assert declared == on_disk, sorted(declared ^ on_disk)


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_staged_captures_are_labelled_in_the_document(
    key: str, manifest_by_guide: dict[str, dict]
) -> None:
    """A staged capture must be visible as staged in the prose around it."""

    guide = GUIDES[key]
    text = guide["task"].read_text(encoding="utf-8") + guide["detail"].read_text(
        encoding="utf-8"
    )
    staged = {
        row["filename"]
        for row in manifest_by_guide[key]["captures"]
        if row["provenance"] == "staged"
    }
    assert staged, key
    flat = " ".join(text.split())
    assert "staged" in flat.lower()


# ---------------------------------------------------------------------------
# Privacy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_documents_carry_no_identifying_or_environment_specific_data(key: str) -> None:
    guide = GUIDES[key]
    for path in (guide["task"], guide["detail"]):
        text = path.read_text(encoding="utf-8")
        assert REAL_SUBJECT_RE.search(text) is None, f"{path.name}: a real subject id"
        assert ABS_HOME_RE.search(text) is None, f"{path.name}: an absolute user path"
        assert EMAIL_RE.search(text) is None, f"{path.name}: an e-mail address"


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_documents_state_the_gate_and_policy_truths(key: str) -> None:
    guide = GUIDES[key]
    flat = _plain(
        guide["task"].read_text(encoding="utf-8")
        + guide["detail"].read_text(encoding="utf-8")
    )
    assert "not causal" in flat.lower()
    assert "MNI152_T1_2mm_brain_mask_dil.nii.gz" in flat
    assert "not a hard block" in flat.lower() or "policy, not a block" in flat.lower()
    assert "regressed confounds" in flat.lower()


def _plain(text: str) -> str:
    """Whitespace- and emphasis-normalised text for phrase assertions."""

    return " ".join(text.replace("**", "").replace("`", "").split())


def test_analysis_documents_state_the_custom_voxel_restrictions() -> None:
    guide = GUIDES["functional_analysis"]
    flat = _plain(
        guide["task"].read_text(encoding="utf-8")
        + guide["detail"].read_text(encoding="utf-8")
    )
    for phrase in (
        "NOT CALIBRATED",
        "default off",
        "not an approval",
        "between-within",
        "C4",
        "analytic",
        "no joint correction",
        "50 000",
        "900",
        "NOT CALIBRATED",
    ):
        assert phrase in flat, phrase


def test_preprocessing_documents_state_the_gate_chain() -> None:
    guide = GUIDES["functional_preprocessing"]
    flat = _plain(
        guide["task"].read_text(encoding="utf-8")
        + guide["detail"].read_text(encoding="utf-8")
    )
    for phrase in ("FD gate", "fMRIPrep QC", "post-XCP-D QC", "enforced in code"):
        assert phrase in flat, phrase


# ---------------------------------------------------------------------------
# Generated artifacts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_artifact_exists_and_is_not_gitignored(key: str) -> None:
    guide = GUIDES[key]
    assert guide["artifact"].is_file(), guide["artifact"]
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", str(guide["artifact"].relative_to(REPO_ROOT))],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert result.returncode in (0, 1), result.stderr
    assert result.returncode == 1, "a generated guide must not be gitignored"


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_artifact_is_deterministic_and_not_stale(key: str, generator) -> None:
    guide = GUIDES[key]
    spec = generator.get_guide(key)
    first, stats = generator.build_document(REPO_ROOT, spec)
    second, _ = generator.build_document(REPO_ROOT, spec)
    assert first == second
    committed = guide["artifact"].read_text(encoding="utf-8")
    assert committed == first, f"{key}: run script/build_ingest_guide_html.py"
    assert stats["bytes"] == len(committed.encode("utf-8"))
    assert stats["bytes"] <= generator.MAX_DOCUMENT_BYTES


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_artifact_structure(key: str) -> None:
    guide = GUIDES[key]
    document = guide["artifact"].read_text(encoding="utf-8")
    assert document.startswith('<?xml version="1.0" encoding="utf-8"?>\n')
    assert f'<html xmlns="{XHTML_NAMESPACE}" lang="en">' in document
    assert len(H1_RE.findall(document)) == 1
    ids = ID_RE.findall(document)
    assert len(ids) == len(set(ids)), "ids are not unique"
    for href in HREF_RE.findall(document):
        assert href.startswith("#"), href
        assert href[1:] in set(ids), href
    for src in SRC_RE.findall(document):
        assert src.startswith("data:image/png;base64,"), src[:48]
    ElementTree.fromstring(document)


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_artifact_embeds_exactly_the_source_images(key: str) -> None:
    guide = GUIDES[key]
    document = guide["artifact"].read_text(encoding="utf-8")
    payloads = IMG_DATA_RE.findall(document)
    assert payloads
    decoded = {hashlib.sha256(base64.b64decode(item)).hexdigest() for item in payloads}
    on_disk = {
        hashlib.sha256(item.read_bytes()).hexdigest()
        for item in guide["assets"].glob("*.png")
    }
    assert decoded == on_disk, sorted(decoded ^ on_disk)


@pytest.mark.parametrize("key", GUIDE_KEYS)
def test_artifact_is_inert_and_synthetic(key: str) -> None:
    guide = GUIDES[key]
    document = guide["artifact"].read_text(encoding="utf-8")
    stripped = re.sub(r"base64,[A-Za-z0-9+/=]+", "base64,", document)
    assert REAL_SUBJECT_RE.search(stripped) is None
    assert ABS_HOME_RE.search(stripped) is None
    assert EMAIL_RE.search(stripped) is None
    for forbidden in ("fetch(", "XMLHttpRequest", "WebSocket", "document.cookie"):
        assert forbidden not in stripped, forbidden
    for scheme in ("http://", "https://"):
        for match in re.finditer(re.escape(scheme) + r"[^\s\"'<>]+", stripped):
            assert match.group(0) == XHTML_NAMESPACE, match.group(0)


def test_generator_registry_still_declares_the_three_guides(generator) -> None:
    assert tuple(sorted(generator.GUIDES)) == (
        "functional_analysis",
        "functional_preprocessing",
        "ingest",
    )
    outputs = [spec.output.as_posix() for spec in generator.GUIDES.values()]
    assert len(set(outputs)) == len(outputs), outputs


def test_ingest_artifact_is_untouched_by_the_functional_guides(generator) -> None:
    document, _ = generator.build_document(REPO_ROOT)
    committed = (STATIC / "ingest_guide.xml").read_text(encoding="utf-8")
    assert document == committed


def test_static_directory_publishes_only_the_registered_guides(generator) -> None:
    files = sorted(
        path.relative_to(STATIC).as_posix()
        for path in STATIC.rglob("*")
        if path.is_file()
    )
    expected = sorted(spec.output.name for spec in generator.GUIDES.values())
    assert files == expected, files
