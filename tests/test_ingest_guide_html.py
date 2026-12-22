"""Static validation of the generated standalone DICOM ingest guide.

These tests are deliberately static: they build the artifact in memory, read
the committed artifact, and read the two Markdown sources and the promoted PNG
assets. No browser, no pixel comparison and no golden image is involved, so
the whole file runs in the ordinary unit lane.

What is checked
---------------
* the generator is reproducible and the committed artifact is not stale;
* ``--check`` fails on a stale artifact;
* the guide opens with the task index, all twelve index links resolve, and
  every section carries a "Back to task index" link that resolves;
* generated heading ids are namespaced by source document (``task-`` /
  ``ref-``), so a heading present in both documents keeps two distinct ids and
  a cross-document link targets the right one;
* the document has exactly one ``<h1>``, unique ids, a visible ``<h2>`` for
  every section, and no skipped heading level;
* the artifact is well-formed XML (it is served as ``application/xml``);
* the sticky task index, its responsive fallback and the theme control exist
  and are accessible;
* both Markdown sources are represented;
* every embedded image decodes and matches the PNG set the sources reference;
* there is no external resource URL, remote script, style or font, and no
  local link that does not resolve;
* the artifact is static, synthetic-only public content: no real subject id,
  no token, no privacy finding, and nothing that reads project data;
* the finished artifact stays inside the 5 MiB budget, and an over-budget
  build aborts both the plain build and ``--check``;
* the app registers the launcher page and the page module honours the
  render() contract;
* the generator fails closed on a hostile anchor, on an image source outside the
  asset root, and on an unresolved rendered link.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import importlib.util
import re
import struct
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GENERATOR_PATH = REPO_ROOT / "script" / "build_ingest_guide_html.py"
GENERATED = REPO_ROOT / "neuconn_app" / "static" / "ingest_guide.xml"
RETIRED_ARTIFACT = REPO_ROOT / "neuconn_app" / "docs" / "ingest_guide.html"
TEMPLATE = REPO_ROOT / "neuconn_app" / "templates" / "ingest_guide.html.j2"
PAGE_MODULE = REPO_ROOT / "neuconn_app" / "pages_ingest" / "08_ingest_guide.py"
APP_ENTRY = REPO_ROOT / "neuconn_app" / "app.py"
APP_CONFIG = REPO_ROOT / "neuconn_app" / ".streamlit" / "config.toml"
ROOT_CONFIG = REPO_ROOT / ".streamlit" / "config.toml"

TASK_SOURCE = REPO_ROOT / "docs" / "user" / "workflows" / "dicom-ingest-workflows.md"
DETAIL_SOURCE = REPO_ROOT / "docs" / "user" / "workflows" / "dicom-ingest.md"
ASSETS = REPO_ROOT / "docs" / "user" / "workflows" / "assets" / "dicom-ingest"

WORKFLOW_COUNT = 12

#: The twelve workflows the task index must offer, in document order.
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

#: Anchor namespace per source document.
TASK_PREFIX = "task-"
REF_PREFIX = "ref-"

#: The one identifier that is deliberately shared and therefore unprefixed.
TASK_INDEX_ID = "task-index"

#: The synthetic, visible ``<h2>`` headings the generator adds per section.
TASK_SECTION_HEADING_ID = "task-workflows-heading"
DETAIL_SECTION_HEADING_ID = "detailed-reference-heading"
TASK_NAV_HEADING_ID = "task-index-nav-heading"

#: The XHTML namespace declaration. It is a namespace identifier, never a
#: fetched resource, so it is excluded from the "no external resource" check.
XHTML_NAMESPACE = "http://www.w3.org/1999/xhtml"

#: Headings that must survive from each source document.
TASK_SOURCE_MARKERS = (
    "Before you start",
    "Where the screenshots come from",
    "Decision branches",
    "Expected final state",
    "What not to do",
)
DETAIL_SOURCE_MARKERS = (
    "Quick issue index",
    "Normal ingest path",
    "Issue procedures",
    "Reference",
    "Privacy",
)

ID_RE = re.compile(r'\sid="([^"]+)"')
HREF_RE = re.compile(r'\shref="([^"]+)"')
IMG_SRC_RE = re.compile(r'<img\s[^>]*src="data:image/png;base64,([A-Za-z0-9+/=]+)"')
BACKLINK_RE = re.compile(r'<p class="backlink"><a href="([^"]+)">([^<]+)</a></p>')
SECTION_RE = re.compile(r'<section id="([^"]+)"')
HEADING_RE = re.compile(r'<h([1-6]) id="([^"]+)">')
ANY_HEADING_RE = re.compile(r"<h([1-6])([^>]*)>(.*?)</h\1>", re.S)
TASK_NAV_ITEM_RE = re.compile(r'<li><a href="([^"]+)">([^<]+)</a></li>')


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
def document() -> str:
    assert GENERATED.is_file(), "run script/build_ingest_guide_html.py"
    return GENERATED.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def ids(document: str) -> set[str]:
    return set(ID_RE.findall(document))


# ---------------------------------------------------------------------------
# Generator contract
# ---------------------------------------------------------------------------


def test_generator_is_reproducible(generator) -> None:
    first, _ = generator.build_document(REPO_ROOT)
    second, _ = generator.build_document(REPO_ROOT)
    assert first == second
    assert first.encode("utf-8") == GENERATED.read_bytes()


def test_committed_artifact_is_not_stale(generator) -> None:
    assert generator.main(["--check"]) == 0


def test_check_fails_on_a_stale_artifact(generator, tmp_path: Path) -> None:
    # The output must stay inside the repository root it is built against, so
    # the stale artifact is planted inside a temporary repo root.
    root = _minimal_repo(tmp_path)
    stale = root / "neuconn_app" / "static" / "ingest_guide.xml"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text("<html/>\n", encoding="utf-8")
    assert generator.main(["--check", "--repo-root", str(root)]) == 1


def test_check_fails_when_the_artifact_is_missing(generator, tmp_path: Path) -> None:
    root = _minimal_repo(tmp_path)
    assert (
        generator.main(
            [
                "--check",
                "--repo-root",
                str(root),
                "--output",
                "neuconn_app/static/absent.xml",
            ]
        )
        == 1
    )


def test_generated_artifact_is_tracked_and_template_exists() -> None:
    assert TEMPLATE.is_file()
    assert GENERATED.is_file()
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", str(GENERATED.relative_to(REPO_ROOT))],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert result.returncode in (0, 1), result.stderr
    assert result.returncode == 1, "the generated guide must not be gitignored"


def test_there_is_exactly_one_generated_artifact() -> None:
    """The retired in-iframe artifact must be gone, not merely unused."""

    assert not RETIRED_ARTIFACT.exists(), (
        f"{RETIRED_ARTIFACT} still exists; there must be a single artifact"
    )
    assert GENERATED.parent == REPO_ROOT / "neuconn_app" / "static"


def test_no_timestamp_or_random_value_in_the_artifact(document: str) -> None:
    # A build timestamp would look like an ISO date or a 10-digit epoch. Base64
    # payloads are stripped first so they cannot masquerade as either.
    stripped = re.sub(r'base64,[A-Za-z0-9+/=]+', "base64,", document)
    assert re.search(r"\b20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}", stripped) is None
    assert re.search(r"\b1[6-9]\d{8}\b", stripped) is None


# ---------------------------------------------------------------------------
# Standalone XHTML document
# ---------------------------------------------------------------------------


def test_artifact_is_well_formed_xml(document: str) -> None:
    root = ElementTree.fromstring(document)
    assert root.tag == f"{{{XHTML_NAMESPACE}}}html"
    assert root.get("lang") == "en"


def test_artifact_declares_the_xhtml_namespace(document: str) -> None:
    assert document.startswith('<?xml version="1.0" encoding="utf-8"?>\n')
    assert f'<html xmlns="{XHTML_NAMESPACE}" lang="en">' in document


def test_artifact_has_no_fixed_component_height(document: str) -> None:
    """The document scrolls naturally; no iframe and no fixed frame height."""

    markup = re.sub(r"base64,[A-Za-z0-9+/=]+", "base64,", document)
    assert re.search(r"<iframe\b", markup) is None
    assert "820" not in markup
    # The only viewport-relative rule is the sticky index max-height.
    assert markup.count("100vh") == 1
    assert "max-height: calc(100vh - 2rem)" in markup


# ---------------------------------------------------------------------------
# Structure: task index first, back-links everywhere
# ---------------------------------------------------------------------------


def test_sections_are_task_first(document: str) -> None:
    sections = SECTION_RE.findall(document)
    assert sections == ["task-index", "task-workflows", "detailed-reference"]


def test_task_index_is_the_first_section_and_first_content_heading(
    document: str,
) -> None:
    index_at = document.index('<section id="task-index"')
    workflows_at = document.index('<section id="task-workflows"')
    detail_at = document.index('<section id="detailed-reference"')
    assert index_at < workflows_at < detail_at
    # The first anchored heading of the content column is the task index.
    content = document[document.index('<div class="guide-content">') :]
    first_heading = HEADING_RE.search(content)
    assert first_heading is not None
    assert first_heading.group(2) == TASK_PREFIX + "what-do-you-need-to-do"


def test_task_index_offers_every_workflow(document: str, ids: set[str]) -> None:
    section = document[
        document.index('<section id="task-index"') : document.index(
            '<section id="task-workflows"'
        )
    ]
    links = re.findall(r'<a href="(#[^"]+)"', section)
    assert len(links) == WORKFLOW_COUNT, links
    assert tuple(link.lstrip("#") for link in links) == tuple(
        TASK_PREFIX + slug for slug in REQUIRED_WORKFLOW_SLUGS
    )
    for link in links:
        assert link.lstrip("#") in ids, link


def test_every_workflow_and_reference_section_has_a_backlink(
    document: str, ids: set[str]
) -> None:
    backlinks = BACKLINK_RE.findall(document)
    assert backlinks, "no back-links were generated"
    for href, label in backlinks:
        assert href == f"#{TASK_INDEX_ID}", href
        assert "Back to task index" in label
    assert TASK_INDEX_ID in ids

    # Every source-document heading except the task index heading carries one.
    headings = [slug for _level, slug in HEADING_RE.findall(document)]
    assert headings
    synthetic = {
        TASK_SECTION_HEADING_ID,
        DETAIL_SECTION_HEADING_ID,
        TASK_NAV_HEADING_ID,
    }
    source_headings = [slug for slug in headings if slug not in synthetic]
    assert len(source_headings) == len(headings) - 3
    linked = document.count('<p class="backlink">')
    assert linked == len(source_headings) - 1, (linked, len(source_headings))


def test_detailed_reference_is_reachable_from_the_top_navigation(
    document: str, ids: set[str]
) -> None:
    nav = document[document.index('<nav class="guide-nav"') : document.index("</nav>")]
    targets = [href.lstrip("#") for href in HREF_RE.findall(nav)]
    assert TASK_INDEX_ID in targets
    assert "detailed-reference" in targets
    assert REF_PREFIX + "quick-issue-index" in targets
    for target in targets:
        assert target in ids, target


def test_quick_issue_index_still_links_to_every_procedure(
    document: str, ids: set[str]
) -> None:
    at = document.index(f'id="{REF_PREFIX}quick-issue-index"')
    table = document[at : document.index("</table>", at)]
    links = re.findall(r'<a href="(#[^"]+)"', table)
    assert len(links) >= 25, len(links)
    for link in links:
        assert link.lstrip("#") in ids, link


# ---------------------------------------------------------------------------
# Sticky task index
# ---------------------------------------------------------------------------


def _task_nav(document: str) -> str:
    start = document.index('<nav class="task-index-nav"')
    return document[start : document.index("</nav>", start)]


def test_sticky_task_index_lists_every_task_and_the_reference(
    document: str, ids: set[str]
) -> None:
    nav = _task_nav(document)
    assert f'aria-labelledby="{TASK_NAV_HEADING_ID}"' in nav
    assert f'<h2 id="{TASK_NAV_HEADING_ID}">Tasks</h2>' in nav
    items = TASK_NAV_ITEM_RE.findall(nav)
    assert len(items) == WORKFLOW_COUNT, items
    assert tuple(href.lstrip("#") for href, _label in items) == tuple(
        TASK_PREFIX + slug for slug in REQUIRED_WORKFLOW_SLUGS
    )
    for href, _label in items:
        assert href.lstrip("#") in ids, href
    assert (
        '<p class="task-index-extra"><a href="#detailed-reference">'
        "Detailed reference</a></p>" in nav
    )


def test_sticky_task_index_css_is_present_and_responsive(document: str) -> None:
    css = document[document.index("<style>") : document.index("</style>")]
    # Desktop: sticky, bounded width, independently scrollable.
    assert ".task-index-nav {" in css
    assert "position: sticky;" in css
    assert "top: 1rem;" in css
    assert "flex: 0 0 17.5rem;" in css
    assert "max-height: calc(100vh - 2rem);" in css
    assert "overflow-y: auto;" in css
    # The content column must be allowed to shrink so nothing overflows.
    assert ".guide-content {" in css
    assert "min-width: 0;" in css
    # Narrow widths: a normal wrapped block, never a horizontal overflow.
    assert "@media (max-width: 60rem)" in css
    narrow = css[css.index("@media (max-width: 60rem)") :]
    assert "position: static;" in narrow
    assert "max-height: none;" in narrow
    assert "overflow: visible;" in narrow
    assert "flex-wrap: wrap;" in narrow


def test_sticky_task_index_does_not_cover_the_content(document: str) -> None:
    """The index is a layout column, not an overlay."""

    css = document[document.index("<style>") : document.index("</style>")]
    assert ".guide-layout {" in css
    assert "display: flex;" in css
    assert "gap: 2rem;" in css
    nav_rule = css[css.index(".task-index-nav {") : css.index("}", css.index(".task-index-nav {"))]
    assert "position: fixed" not in nav_rule
    assert "position: absolute" not in nav_rule


# ---------------------------------------------------------------------------
# Theme control
# ---------------------------------------------------------------------------


def test_theme_control_is_accessible_and_complete(document: str) -> None:
    assert '<div class="theme-control" role="group" aria-label="Colour theme">' in document
    for option, label in (
        ("light", "Light"),
        ("dark", "Dark"),
        ("system", "System"),
    ):
        assert (
            f'<button type="button" data-theme-option="{option}" '
            f'aria-pressed="{"true" if option == "system" else "false"}">'
            f"{label}</button>" in document
        ), option


def test_theme_control_persists_and_applies_the_preference(document: str) -> None:
    script = document[document.index("<script") : document.index("</script>")]
    assert '"neuconn.ingestGuide.theme"' in script
    assert "window.localStorage.getItem" in script
    assert "window.localStorage.setItem" in script
    assert 'root.setAttribute("data-theme", preference)' in script
    assert 'root.removeAttribute("data-theme")' in script
    assert 'button.setAttribute("aria-pressed"' in script
    # No external library and no remote script.
    assert "import " not in script
    assert "src=" not in script


def test_dark_mode_supports_the_system_preference(document: str) -> None:
    css = document[document.index("<style>") : document.index("</style>")]
    assert "@media (prefers-color-scheme: dark)" in css
    assert ':root:not([data-theme="light"])' in css
    assert ':root[data-theme="dark"]' in css
    assert ':root[data-theme="light"]' in css
    assert "color-scheme: dark;" in css
    assert "color-scheme: light dark;" in css


def test_dark_mode_keeps_screenshots_truthful(document: str) -> None:
    """Screenshots stay light captures; they get a readable surface."""

    css = document[document.index("<style>") : document.index("</style>")]
    assert "background: var(--shot-surface);" in css
    assert "--shot-surface: #ffffff;" in css
    # No pixel inversion anywhere.
    assert "invert(" not in css
    assert "filter:" not in css


def test_focus_states_are_visible(document: str) -> None:
    css = document[document.index("<style>") : document.index("</style>")]
    assert "a:focus-visible," in css
    assert "button:focus-visible" in css
    assert "outline: 2px solid var(--focus);" in css


# ---------------------------------------------------------------------------
# Anchor namespacing
# ---------------------------------------------------------------------------


def test_generated_heading_ids_are_namespaced_by_source_document(
    document: str,
) -> None:
    """Only the shared task index id and the section headings are special."""

    heading_ids = [slug for _level, slug in HEADING_RE.findall(document)]
    assert heading_ids
    synthetic = {
        TASK_SECTION_HEADING_ID,
        DETAIL_SECTION_HEADING_ID,
        TASK_NAV_HEADING_ID,
    }
    for identifier in heading_ids:
        if identifier in synthetic:
            continue
        assert identifier.startswith((TASK_PREFIX, REF_PREFIX)), identifier
        assert identifier != TASK_INDEX_ID

    detail_at = document.index('<section id="detailed-reference"')
    for level, identifier in HEADING_RE.findall(document[detail_at:]):
        if identifier in synthetic:
            continue
        assert identifier.startswith(REF_PREFIX), (level, identifier)
    task_at = document.index('<section id="task-workflows"')
    for level, identifier in HEADING_RE.findall(document[task_at:detail_at]):
        if identifier in synthetic:
            continue
        assert identifier.startswith(TASK_PREFIX), (level, identifier)


def test_cross_document_links_target_the_reference_namespace(
    document: str, ids: set[str]
) -> None:
    """``dicom-ingest.md#slug`` must resolve to ``ref-<slug>``."""

    hrefs = {href.lstrip("#") for href in HREF_RE.findall(document)}
    reference_targets = {href for href in hrefs if href.startswith(REF_PREFIX)}
    assert reference_targets, "no reference-namespace link was generated"
    for target in reference_targets:
        assert target in ids, target
    assert REF_PREFIX + "privacy" in reference_targets
    assert REF_PREFIX + "about-the-screenshots" in reference_targets


def _same_document_slugs(source: Path) -> list[str]:
    """Every bare ``#slug`` link target the Markdown source uses."""

    text = source.read_text(encoding="utf-8")
    return re.findall(r"\]\(#([^)\s]+)\)", text)


def test_same_document_links_get_the_prefix_of_their_own_document(
    document: str, ids: set[str]
) -> None:
    """A bare ``#slug`` must be rewritten with the prefix of its own document."""

    for source, prefix in ((TASK_SOURCE, TASK_PREFIX), (DETAIL_SOURCE, REF_PREFIX)):
        slugs = _same_document_slugs(source)
        assert slugs, f"{source.name} has no same-document link"
        for slug in slugs:
            expected = prefix + slug
            assert expected in ids, f"{source.name} -> {slug}"
            assert f'href="#{expected}"' in document, f"{source.name} -> {slug}"
            assert f'id="{slug}"' not in document, slug


# ---------------------------------------------------------------------------
# Heading accessibility
# ---------------------------------------------------------------------------


def test_document_has_exactly_one_h1(document: str) -> None:
    levels = [int(level) for level, _attrs, _text in ANY_HEADING_RE.findall(document)]
    assert levels.count(1) == 1, [level for level in levels if level == 1]
    assert '<h1 class="guide-title">DICOM ingest guide</h1>' in document


def test_every_id_is_unique(document: str) -> None:
    raw = ID_RE.findall(document)
    duplicated = sorted({value for value in raw if raw.count(value) > 1})
    assert duplicated == [], duplicated


def test_every_section_has_its_own_visible_h2(document: str) -> None:
    assert '<h2 id="task-what-do-you-need-to-do">What do you need to do?</h2>' in document
    assert f'<h2 id="{TASK_SECTION_HEADING_ID}">Task workflows</h2>' in document
    assert f'<h2 id="{DETAIL_SECTION_HEADING_ID}">Detailed reference</h2>' in document
    # The detailed-reference navigation target has a visible heading of its
    # own, not only the demoted source document title.
    detail_at = document.index('<section id="detailed-reference"')
    section = document[detail_at : document.index("</section>", detail_at)]
    first = HEADING_RE.search(section)
    assert first is not None
    assert first.group(1) == "2"
    assert first.group(2) == DETAIL_SECTION_HEADING_ID


def test_source_headings_are_demoted_below_the_page_h1(document: str) -> None:
    """No source title competes with the page ``<h1>``; levels never skip."""

    levels = [int(level) for level, _attrs, _text in ANY_HEADING_RE.findall(document)]
    assert levels[0] == 1
    for previous, current in zip(levels, levels[1:]):
        assert current <= previous + 1, (previous, current, levels)

    assert '<h3 id="task-dicom-ingest-task-workflows-longevity-loneliness">' in document
    assert '<h3 id="ref-dicom-ingest-longevity-loneliness">' in document


def test_sections_are_labelled_by_their_heading(document: str) -> None:
    for section_id, heading_id in (
        (TASK_INDEX_ID, TASK_PREFIX + "what-do-you-need-to-do"),
        ("task-workflows", TASK_SECTION_HEADING_ID),
        ("detailed-reference", DETAIL_SECTION_HEADING_ID),
    ):
        assert f'<section id="{section_id}" aria-labelledby="{heading_id}">' in document


# ---------------------------------------------------------------------------
# Both sources represented
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("marker", TASK_SOURCE_MARKERS)
def test_task_source_is_represented(document: str, marker: str) -> None:
    assert marker in document


@pytest.mark.parametrize("marker", DETAIL_SOURCE_MARKERS)
def test_detail_source_is_represented(document: str, marker: str) -> None:
    assert marker in document


def test_task_source_headings_are_all_present(document: str) -> None:
    source = TASK_SOURCE.read_text(encoding="utf-8")
    for line in source.splitlines():
        match = re.match(r"^#{2,6}\s+(.*)$", line)
        if match:
            assert match.group(1) in document, match.group(1)


def test_detail_source_headings_are_all_present(document: str) -> None:
    source = DETAIL_SOURCE.read_text(encoding="utf-8")
    for line in source.splitlines():
        match = re.match(r"^#{2,6}\s+(.*)$", line)
        if match:
            assert match.group(1) in document, match.group(1)


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------


def _referenced_images() -> dict[str, str]:
    """filename -> sha256 for every PNG the two sources reference."""

    out: dict[str, str] = {}
    for source in (TASK_SOURCE, DETAIL_SOURCE):
        text = source.read_text(encoding="utf-8")
        for path in re.findall(r"^\s*!\[.*?\]\(([^)]+)\)\s*$", text, re.M):
            asset = ASSETS / Path(path).name
            assert asset.is_file(), path
            out[asset.name] = hashlib.sha256(asset.read_bytes()).hexdigest()
    return out


def test_every_embedded_image_decodes_and_matches_the_sources(document: str) -> None:
    payloads = IMG_SRC_RE.findall(document)
    assert payloads, "no embedded images"

    expected = _referenced_images()
    seen: dict[str, str] = {}
    for payload in payloads:
        data = base64.b64decode(payload, validate=True)
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        seen[hashlib.sha256(data).hexdigest()] = data

    assert set(seen) == set(expected.values())
    for name, digest in expected.items():
        assert digest in seen, name


def test_embedded_image_count_matches_the_source_references(document: str) -> None:
    references = 0
    for source in (TASK_SOURCE, DETAIL_SOURCE):
        references += len(
            re.findall(r"^\s*!\[.*?\]\([^)]+\)\s*$", source.read_text(encoding="utf-8"), re.M)
        )
    assert len(IMG_SRC_RE.findall(document)) == references


def test_images_declare_alt_text(document: str) -> None:
    tags = re.findall(r"<img\s[^>]*/?>", document)
    assert tags
    for tag in tags:
        alt = re.search(r'\salt="([^"]*)"', tag)
        assert alt is not None, tag[:120]
        assert len(alt.group(1).split()) >= 6, alt.group(1)


# ---------------------------------------------------------------------------
# Self-containment and links
# ---------------------------------------------------------------------------


def test_no_external_resource_is_referenced(document: str) -> None:
    # The XHTML namespace declaration is an identifier, never a fetched URL.
    without_namespace = document.replace(XHTML_NAMESPACE, "")
    assert "http://" not in without_namespace
    assert "https://" not in without_namespace
    assert "www." not in without_namespace
    assert re.search(r"<script[^>]*\ssrc=", document) is None
    assert re.search(r"<link\b", document) is None
    assert "@import" not in document
    assert "@font-face" not in document
    assert re.search(r"url\((?!'data:)", document) is None
    assert re.search(r"<iframe\b", document) is None
    for src in re.findall(r'\ssrc="([^"]*)"', document):
        assert src.startswith("data:image/png;base64,"), src[:40]


def test_every_link_resolves_to_an_anchor_in_the_document(
    document: str, ids: set[str]
) -> None:
    hrefs = HREF_RE.findall(document)
    assert hrefs
    broken = [href for href in hrefs if not href.startswith("#")]
    assert broken == [], broken
    unresolved = sorted({href for href in hrefs if href.lstrip("#") not in ids})
    assert unresolved == [], unresolved


def test_repository_file_links_become_inert_code_labels(document: str) -> None:
    # The capture harness and the capture manifest are repository files, not
    # web resources, so they must never become hrefs.
    assert "tests/e2e/ingest_doc_capture.py" in document
    assert "docs/user/workflows/assets/dicom-ingest/capture-manifest.json" in document
    for path in (
        "tests/e2e/ingest_doc_capture.py",
        "docs/user/workflows/assets/dicom-ingest/capture-manifest.json",
    ):
        assert f'href="{path}"' not in document


# ---------------------------------------------------------------------------
# Static, synthetic-only public content
# ---------------------------------------------------------------------------


def test_no_real_range_subject_ids(document: str) -> None:
    pattern = re.compile(r"\bsub-0(?:3[3-9]|[4-7][0-9]|8[0-2])\b")
    assert pattern.search(document) is None


def test_no_upload_token_material(document: str) -> None:
    lowered = document.lower()
    for needle in ("token=", "upload_token", "bearer ", "api_key", "apikey"):
        assert needle not in lowered, needle
    assert "#token=" not in document


def test_artifact_is_static_and_reads_no_project_data(document: str) -> None:
    """The static route is unauthenticated, so the artifact must be inert."""

    script = document[document.index("<script") : document.index("</script>")]
    for forbidden in (
        "fetch(",
        "XMLHttpRequest",
        "WebSocket",
        "document.cookie",
        "sessionStorage",
        "XMLHttpRequest",
        "import(",
    ):
        assert forbidden not in script, forbidden
    # The only browser storage use is the local theme preference.
    assert script.count("localStorage") == 2
    # The document never points at an application endpoint.
    assert not re.search(r'(?:src|href|action)="(?!#|data:)', document)


def test_privacy_scanner_finds_nothing_in_the_new_artifacts() -> None:
    spec = importlib.util.spec_from_file_location(
        "privacy_scan", REPO_ROOT / "script" / "privacy_scan.py"
    )
    assert spec is not None and spec.loader is not None
    scanner = importlib.util.module_from_spec(spec)
    sys.modules["privacy_scan"] = scanner
    spec.loader.exec_module(scanner)
    findings = scanner.scan(
        [GENERATED, TEMPLATE, PAGE_MODULE, GENERATOR_PATH], scan_ports=True
    )
    errors = [f for f in findings if f.severity == "error"]
    assert errors == [], [f"{f.path}:{f.line}:{f.rule}:{f.detail}" for f in errors]


# ---------------------------------------------------------------------------
# Static serving configuration
# ---------------------------------------------------------------------------


def test_static_serving_is_enabled_for_both_launch_roots() -> None:
    import tomllib

    for config in (APP_CONFIG, ROOT_CONFIG):
        assert config.is_file(), config
        parsed = tomllib.loads(config.read_text(encoding="utf-8"))
        assert parsed["server"]["enableStaticServing"] is True, config


def test_static_directory_publishes_only_the_registered_guides(generator) -> None:
    """The published set is an exact allowlist, never a suffix wildcard.

    ``neuconn_app/static`` is served without authentication, so a new file
    appearing there must be a deliberate registry change, not anything that
    happens to end in ``.xml``.
    """

    files = sorted(
        path.relative_to(GENERATED.parent).as_posix()
        for path in GENERATED.parent.rglob("*")
        if path.is_file()
    )
    expected = sorted(spec.output.name for spec in generator.GUIDES.values())
    assert expected == [
        "functional_analysis_guide.xml",
        "functional_preprocessing_guide.xml",
        "ingest_guide.xml",
    ], expected
    assert files == expected, files


# ---------------------------------------------------------------------------
# App wiring
# ---------------------------------------------------------------------------


def test_app_registers_the_ingest_guide_without_changing_the_default() -> None:
    source = APP_ENTRY.read_text(encoding="utf-8")
    assert '"Ingest Guide",' in source
    assert '"Ingest Guide": ("ingest_guide", "08_ingest_guide.py")' in source
    assert 'st.session_state["ingest_page"] = "Dashboard"' in source
    for existing in (
        "Dashboard",
        "Upload DICOM",
        "Review & Commit",
        "Jobs & History",
        "Participants",
        "MRI Protocol",
        "Verify Identity",
        "Compare Series",
    ):
        assert f'"{existing}"' in source


def test_page_module_is_a_launcher_and_reads_only() -> None:
    source = PAGE_MODULE.read_text(encoding="utf-8")
    assert "def render() -> None:" in source
    assert 'if __name__ == "__main__":' in source
    assert 'resolve_documentation("page.ingest")' in source
    assert "st.link_button(" in source
    assert "STATIC_ROUTE" in source
    # No iframe for reading.
    assert "components.html(" not in source
    assert "import streamlit.components" not in source
    for forbidden in ("write_text", "write_bytes", "open(", "subprocess", "requests"):
        assert forbidden not in source, forbidden


def test_launcher_builds_a_base_url_path_safe_link() -> None:
    source = PAGE_MODULE.read_text(encoding="utf-8")
    assert "st.context.url" in source
    assert 'base.rstrip("/") + STATIC_ROUTE' in source
    assert 'STATIC_ROUTE = "/app/static/ingest_guide.xml"' in source


def test_guide_page_is_documented_as_read_only() -> None:
    source = PAGE_MODULE.read_text(encoding="utf-8")
    assert "read-only" in source.lower()


def test_launcher_link_uses_a_real_canonical_help_key() -> None:
    source = PAGE_MODULE.read_text(encoding="utf-8")
    assert 'ui_help.resolve_tooltip("control.open_guide_in_new_tab")' in source

    if str(REPO_ROOT / "neuconn_app") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
    ui_help = pytest.importorskip("utils.ui_help")
    entry = ui_help.get("control.open_guide_in_new_tab")
    assert entry.tooltip
    assert "new browser tab" in entry.tooltip
    # The consequence must not claim a destructive or unsafe effect.
    assert "no project data is read or changed" in entry.consequence


def test_guide_page_passes_only_supported_streamlit_arguments() -> None:
    """The launcher must not invent an unsupported Streamlit keyword."""

    tree = ast.parse(PAGE_MODULE.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.value.__class__ is ast.Name
        and node.func.value.id == "st"
    ]
    assert calls, "no st.* call was found in the page module"
    streamlit = pytest.importorskip("streamlit")
    import inspect

    for call in calls:
        name = call.func.attr
        if not hasattr(streamlit, name):
            continue
        supported = set(inspect.signature(getattr(streamlit, name)).parameters)
        used = {keyword.arg for keyword in call.keywords if keyword.arg}
        assert used <= supported, (name, sorted(used - supported))


# ---------------------------------------------------------------------------
# Size budget
# ---------------------------------------------------------------------------


def test_committed_artifact_is_inside_the_size_budget(generator, document: str) -> None:
    limit = generator.MAX_DOCUMENT_BYTES
    size = len(document.encode("utf-8"))
    assert size <= limit, f"{size} bytes exceeds the {limit}-byte budget"


def test_size_budget_error_names_size_limit_and_remedies(generator) -> None:
    oversized = "x" * (generator.MAX_DOCUMENT_BYTES + 1)
    with pytest.raises(generator.GuideError) as excinfo:
        generator.enforce_size_budget(oversized)
    message = str(excinfo.value)
    assert str(len(oversized)) in message
    assert str(generator.MAX_DOCUMENT_BYTES) in message
    assert "MiB" in message
    for remedy in ("redundant image references", "optimise or crop", "MAX_DOCUMENT_BYTES"):
        assert remedy in message, remedy

    # At or under the limit the gate is a no-op that reports the size.
    assert generator.enforce_size_budget("x") == 1


# ---------------------------------------------------------------------------
# Fail-closed generator behaviour (regression)
# ---------------------------------------------------------------------------

#: Minimal but complete source pair: it satisfies every structural requirement
#: of the real documents (task index heading, a workflow heading, and the
#: "Quick issue index" heading the template navigation links to), so a build of
#: it succeeds unless the case under test deliberately breaks something.
MINIMAL_TASK = """\
# Guide to ingest tasks

Intro paragraph.

## What do you need to do?

| Your goal | Workflow |
|---|---|
| Do the thing | [1. Do the thing](#1-do-the-thing) |

## 1. Do the thing

Body text.
"""

MINIMAL_DETAIL = """\
# DICOM Ingest

## Quick issue index

Nothing yet.
"""


def _minimal_repo(tmp_path: Path, task: str = MINIMAL_TASK, detail: str = MINIMAL_DETAIL) -> Path:
    """Create (or refresh) a minimal source tree. Idempotent by design."""

    root = tmp_path / "repo"
    docs = root / "docs" / "user" / "workflows"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "dicom-ingest-workflows.md").write_text(task, encoding="utf-8")
    (docs / "dicom-ingest.md").write_text(detail, encoding="utf-8")
    (docs / "assets" / "dicom-ingest").mkdir(parents=True, exist_ok=True)
    template_dir = root / "neuconn_app" / "templates"
    template_dir.mkdir(parents=True, exist_ok=True)
    (template_dir / "ingest_guide.html.j2").write_text(
        TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    return root


def test_minimal_repo_builds_cleanly(generator, tmp_path: Path) -> None:
    """The fixture itself is valid, so every negative case below is meaningful."""

    document, _ = generator.build_document(_minimal_repo(tmp_path))
    assert '<section id="task-index"' in document
    assert f'<h2 id="{TASK_PREFIX}what-do-you-need-to-do">' in document
    assert f'<h3 id="{TASK_PREFIX}guide-to-ingest-tasks">' in document
    ElementTree.fromstring(document)


def test_quote_bearing_anchor_cannot_inject_an_attribute(
    generator, tmp_path: Path
) -> None:
    """A hostile fragment must abort the build, never reach an href."""

    hostile = '#1-do-the-thing"onmouseover="alert(1)'
    task = MINIMAL_TASK.replace("(#1-do-the-thing)", f"({hostile})")
    with pytest.raises(generator.GuideError) as excinfo:
        generator.build_document(_minimal_repo(tmp_path, task=task))
    assert "unsafe internal anchor" in str(excinfo.value)


def test_anchor_href_is_allowlisted_and_escaped(generator) -> None:
    for hostile in (
        'x" onmouseover="alert(1)',
        "x'><script>alert(1)</script>",
        "x&y",
        "x y",
        "x/y",
        "javascript:alert(1)",
        "",
    ):
        with pytest.raises(generator.GuideError):
            generator._anchor_href(hostile, "test")
    # A well-formed slug is accepted and left byte-identical.
    assert generator._anchor_href("1-do-the-thing", "test") == "#1-do-the-thing"


def test_image_outside_the_asset_root_is_refused(generator, tmp_path: Path) -> None:
    """``assets/../../outside.png`` must be refused before it is read."""

    root = _minimal_repo(tmp_path)
    outside = root / "docs" / "outside.png"
    outside.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    task = MINIMAL_TASK.replace(
        "Body text.",
        "![A screenshot that lives outside the asset root]"
        "(assets/../../outside.png)",
    )
    with pytest.raises(generator.GuideError) as excinfo:
        generator.build_document(_minimal_repo(tmp_path, task=task))
    message = str(excinfo.value)
    assert "outside the screenshot asset root" in message
    assert "assets/../../outside.png" in message


def test_image_inside_the_asset_root_still_embeds(generator, tmp_path: Path) -> None:
    root = _minimal_repo(tmp_path)
    payload = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
    (root / "docs" / "user" / "workflows" / "assets" / "dicom-ingest" / "ok.png").write_bytes(
        payload
    )
    task = MINIMAL_TASK.replace(
        "Body text.", "![A screenshot that lives inside the asset root](assets/dicom-ingest/ok.png)"
    )
    document, stats = generator.build_document(_minimal_repo(tmp_path, task=task))
    assert stats["images_embedded"] == 1
    assert 'src="data:image/png;base64,' in document


def test_unresolved_rendered_link_aborts_the_build(
    generator, tmp_path: Path
) -> None:
    """The post-build gate catches a link whose target no heading provides."""

    task = MINIMAL_TASK.replace(
        "Body text.", "See [the missing section](#no-such-section)."
    )
    with pytest.raises(generator.GuideError) as excinfo:
        generator.build_document(_minimal_repo(tmp_path, task=task))
    message = str(excinfo.value)
    assert "failed validation" in message
    assert "unresolved anchor href" in message
    # The gate reports the namespaced id the link would have needed.
    assert f"#{TASK_PREFIX}no-such-section" in message


def test_task_index_row_with_an_unknown_anchor_aborts_the_build(
    generator, tmp_path: Path
) -> None:
    """The sticky index is derived from the table, so it fails closed too."""

    task = MINIMAL_TASK.replace("(#1-do-the-thing)", "(#no-such-section)")
    with pytest.raises(generator.GuideError) as excinfo:
        generator.build_document(_minimal_repo(tmp_path, task=task))
    assert "unknown task anchor" in str(excinfo.value)


def test_unresolved_cross_document_link_aborts_the_build(
    generator, tmp_path: Path
) -> None:
    """A reference-document link with no matching heading must fail closed."""

    task = MINIMAL_TASK.replace(
        "Body text.", "See [the missing section](dicom-ingest.md#no-such-section)."
    )
    with pytest.raises(generator.GuideError) as excinfo:
        generator.build_document(_minimal_repo(tmp_path, task=task))
    message = str(excinfo.value)
    assert "failed validation" in message
    assert f"#{REF_PREFIX}no-such-section" in message


def test_validate_document_rejects_external_and_duplicate_targets(generator) -> None:
    with pytest.raises(generator.GuideError) as excinfo:
        generator.validate_document('<a href="https://example.invalid/x">y</a>')
    assert "non-anchor href" in str(excinfo.value)

    with pytest.raises(generator.GuideError) as excinfo:
        generator.validate_document('<img src="https://cdn.invalid/x.png">')
    assert "non-embedded src" in str(excinfo.value)

    with pytest.raises(generator.GuideError) as excinfo:
        generator.validate_document('<h2 id="a">x</h2><h2 id="a">y</h2>')
    assert "duplicate id" in str(excinfo.value)

    generator.validate_document(
        '<h2 id="a">x</h2><a href="#a">y</a>'
        '<img src="data:image/png;base64,AAAA"/>'
    )


def test_malformed_xml_is_refused(generator) -> None:
    with pytest.raises(generator.GuideError) as excinfo:
        generator.validate_well_formed("<html><body><img></body></html>")
    assert "not well-formed XML" in str(excinfo.value)
    generator.validate_well_formed('<html xmlns="http://www.w3.org/1999/xhtml"/>')


def test_current_artifact_passes_the_post_build_gate(generator) -> None:
    document = GENERATED.read_text(encoding="utf-8")
    generator.validate_document(document)
    generator.validate_well_formed(document)


# ---------------------------------------------------------------------------
# Collision resistance (a heading that exists in BOTH documents)
# ---------------------------------------------------------------------------

#: Both documents use the *identical* heading text "Shared heading". Without
#: namespacing the merged page would either duplicate the id or silently
#: rewrite one of the two links to the other document's section.
COLLIDING_TASK = """\
# Guide to ingest tasks

Intro paragraph.

## What do you need to do?

| Your goal | Workflow |
|---|---|
| Do the thing | [1. Do the thing](#1-do-the-thing) |

## 1. Do the thing

Same-document link: [the task copy](#shared-heading).

Cross-document link: [the reference copy](dicom-ingest.md#shared-heading).

## Shared heading

Task-side body.
"""

COLLIDING_DETAIL = """\
# DICOM Ingest

## Quick issue index

Nothing yet.

## Shared heading

Reference-side body.
"""


def test_identical_headings_in_both_documents_stay_unique(
    generator, tmp_path: Path
) -> None:
    document, _ = generator.build_document(
        _minimal_repo(tmp_path, task=COLLIDING_TASK, detail=COLLIDING_DETAIL)
    )
    ids = ID_RE.findall(document)
    assert ids.count(f"{TASK_PREFIX}shared-heading") == 1
    assert ids.count(f"{REF_PREFIX}shared-heading") == 1
    assert len(set(ids)) == len(ids), "ids are not unique"

    task_at = document.index('<section id="task-workflows"')
    detail_at = document.index('<section id="detailed-reference"')
    task_section = document[task_at:detail_at]
    reference_section = document[detail_at:]

    assert f'id="{TASK_PREFIX}shared-heading"' in task_section
    assert f'id="{TASK_PREFIX}shared-heading"' not in reference_section
    assert f'id="{REF_PREFIX}shared-heading"' in reference_section
    assert f'id="{REF_PREFIX}shared-heading"' not in task_section

    assert f'<a href="#{TASK_PREFIX}shared-heading">' in task_section
    assert f'<a href="#{REF_PREFIX}shared-heading">' in task_section
    assert f'<a href="#{REF_PREFIX}shared-heading">' not in reference_section

    generator.validate_document(document)


# ---------------------------------------------------------------------------
# Size budget on a synthetic tree
# ---------------------------------------------------------------------------


def _png_blob(payload_bytes: int) -> bytes:
    """A PNG-signature blob large enough to inflate the artifact."""

    header = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + struct.pack(">II", 4, 4)
    return header + b"\x00" * payload_bytes


def _oversized_repo(generator, tmp_path: Path) -> Path:
    root = _minimal_repo(tmp_path)
    assets = root / "docs" / "user" / "workflows" / "assets" / "dicom-ingest"
    # base64 inflates by 4/3, so this single PNG pushes the document past the
    # 5 MiB budget while staying a perfectly valid asset reference.
    (assets / "huge.png").write_bytes(_png_blob(generator.MAX_DOCUMENT_BYTES))
    task = MINIMAL_TASK.replace(
        "Body text.",
        "![A synthetic screenshot that is deliberately far too large]"
        "(assets/dicom-ingest/huge.png)",
    )
    return _minimal_repo(tmp_path, task=task)


def test_synthetic_build_under_the_limit_succeeds(generator, tmp_path: Path) -> None:
    document, stats = generator.build_document(_minimal_repo(tmp_path))
    assert stats["bytes"] <= generator.MAX_DOCUMENT_BYTES
    assert len(document.encode("utf-8")) == stats["bytes"]


def test_synthetic_build_over_the_limit_aborts(generator, tmp_path: Path) -> None:
    root = _oversized_repo(generator, tmp_path)
    with pytest.raises(generator.GuideError) as excinfo:
        generator.build_document(root)
    message = str(excinfo.value)
    assert "over the" in message
    assert str(generator.MAX_DOCUMENT_BYTES) in message


def test_check_applies_the_same_size_gate(generator, tmp_path: Path, capsys) -> None:
    root = _oversized_repo(generator, tmp_path)
    assert generator.main(["--check", "--repo-root", str(root)]) == 1
    captured = capsys.readouterr()
    assert "over the" in captured.err
    assert str(generator.MAX_DOCUMENT_BYTES) in captured.err


def test_plain_build_applies_the_same_size_gate(
    generator, tmp_path: Path, capsys
) -> None:
    root = _oversized_repo(generator, tmp_path)
    output = root / "neuconn_app" / "static" / "ingest_guide.xml"
    assert generator.main(["--repo-root", str(root)]) == 1
    captured = capsys.readouterr()
    assert "over the" in captured.err
    assert not output.exists(), "an over-budget artifact must never be written"


# ---------------------------------------------------------------------------
# Declarative guide registry (multi-guide support)
# ---------------------------------------------------------------------------

#: The guides the registry must declare. Only ``ingest`` has sources today; the
#: two functional guides are declared so their roots and static output names are
#: fixed before any content exists, and a build of either fails closed.
EXPECTED_GUIDE_KEYS = ("ingest", "functional_analysis", "functional_preprocessing")


def _spec_repo(generator, tmp_path: Path, spec) -> Path:
    """A minimal source tree laid out exactly where *spec* expects it."""

    root = tmp_path / f"repo-{spec.key}"
    for source in (spec.task_source, spec.detail_source):
        target = root / source
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            MINIMAL_TASK if source == spec.task_source else MINIMAL_DETAIL,
            encoding="utf-8",
        )
    (root / spec.image_root).mkdir(parents=True, exist_ok=True)
    template_target = root / spec.template
    template_target.parent.mkdir(parents=True, exist_ok=True)
    template_target.write_text(TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
    return root


def test_registry_declares_the_default_and_the_functional_guides(generator) -> None:
    assert tuple(sorted(generator.GUIDES)) == tuple(sorted(EXPECTED_GUIDE_KEYS))
    assert generator.DEFAULT_GUIDE_KEY == "ingest"
    assert generator.get_guide("ingest") is generator.INGEST_GUIDE


def test_every_registered_spec_stays_inside_its_allowed_roots(generator) -> None:
    static_root = generator.STATIC_ROOT
    for key, spec in generator.GUIDES.items():
        assert spec.key == key
        for path in (
            spec.task_source,
            spec.detail_source,
            spec.image_root,
            spec.template,
            spec.output,
        ):
            assert not path.is_absolute(), (key, path)
            assert ".." not in path.parts, (key, path)
        # Every artifact is a .xml file directly inside the static root that
        # Streamlit serves without authentication.
        assert spec.output.parent == static_root, (key, spec.output)
        assert spec.output.suffix == ".xml", (key, spec.output)
        assert spec.task_prefix != spec.ref_prefix, key
        assert spec.max_bytes == generator.MAX_DOCUMENT_BYTES, key
    # The registry is validated at import time, so a build can never be handed
    # an unchecked spec.
    for spec in generator.GUIDES.values():
        assert generator.validate_spec(spec) is spec


def test_spec_output_names_are_distinct(generator) -> None:
    outputs = [spec.output.as_posix() for spec in generator.GUIDES.values()]
    assert len(set(outputs)) == len(outputs), outputs
    theme_keys = [spec.theme_storage_key for spec in generator.GUIDES.values()]
    assert len(set(theme_keys)) == len(theme_keys), theme_keys


def test_default_build_is_the_ingest_spec(generator, tmp_path: Path) -> None:
    root = _minimal_repo(tmp_path)
    assert generator.build_document(root)[0] == generator.build_document(
        root, generator.INGEST_GUIDE
    )[0]


def test_functional_guides_fail_closed_without_sources(generator, tmp_path: Path) -> None:
    root = _minimal_repo(tmp_path)
    for key in ("functional_preprocessing", "functional_analysis"):
        spec = generator.get_guide(key)
        with pytest.raises(generator.GuideError) as excinfo:
            generator.build_document(root, spec)
        message = str(excinfo.value)
        assert "missing task source" in message, message
        assert spec.task_source.as_posix() in message, message
        assert not (root / spec.output).exists()


def test_unknown_guide_is_refused(generator, capsys) -> None:
    with pytest.raises(generator.GuideError) as excinfo:
        generator.get_guide("no-such-guide")
    assert "unknown guide" in str(excinfo.value)

    assert generator.main(["--guide", "no-such-guide"]) == 1
    captured = capsys.readouterr()
    assert "unknown guide" in captured.err
    for key in EXPECTED_GUIDE_KEYS:
        assert key in captured.err


def test_functional_guide_builds_its_own_namespaced_document(
    generator, tmp_path: Path
) -> None:
    spec = generator.get_guide("functional_analysis")
    root = _spec_repo(generator, tmp_path, spec)
    document, stats = generator.build_document(root, spec)

    assert f'<h1 class="guide-title">{spec.title}</h1>' in document
    assert f'"{spec.theme_storage_key}"' in document
    assert '"neuconn.ingestGuide.theme"' not in document
    assert f'id="{spec.task_prefix}what-do-you-need-to-do"' in document
    assert f'id="{spec.ref_prefix}quick-issue-index"' in document
    assert stats["bytes"] == len(document.encode("utf-8"))
    generator.validate_document(document)
    generator.validate_well_formed(document)


def test_two_specs_build_two_independent_documents(generator, tmp_path: Path) -> None:
    ingest = generator.build_document(_minimal_repo(tmp_path))[0]
    spec = generator.get_guide("functional_preprocessing")
    functional = generator.build_document(
        _spec_repo(generator, tmp_path, spec), spec
    )[0]
    assert ingest != functional
    assert '"neuconn.ingestGuide.theme"' in ingest
    assert f'"{spec.theme_storage_key}"' in functional
    # The shared section structure is identical across guides.
    for document in (ingest, functional):
        assert '<section id="task-index"' in document
        assert '<section id="detailed-reference"' in document


def test_guide_cli_writes_the_spec_output(generator, tmp_path: Path) -> None:
    spec = generator.get_guide("functional_analysis")
    root = _spec_repo(generator, tmp_path, spec)
    assert generator.main(["--repo-root", str(root), "--guide", spec.key]) == 0
    assert (root / spec.output).is_file()
    # The default artifact is untouched by a functional build.
    assert not (root / generator.INGEST_GUIDE.output).exists()


def test_output_outside_the_repository_root_is_refused(
    generator, tmp_path: Path, capsys
) -> None:
    root = _minimal_repo(tmp_path)
    outside = tmp_path / "escape.xml"
    assert (
        generator.main(
            ["--repo-root", str(root), "--output", str(outside)]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert "outside the repository root" in captured.err
    assert not outside.exists()


def test_traversing_and_non_xml_outputs_are_refused(
    generator, tmp_path: Path, capsys
) -> None:
    root = _minimal_repo(tmp_path)
    for raw in ("../escape.xml", "neuconn_app/static/guide.html"):
        assert generator.main(["--repo-root", str(root), "--output", raw]) == 1
        captured = capsys.readouterr()
        assert "refusing" in captured.err
    assert not (tmp_path / "escape.xml").exists()


def test_spec_validation_rejects_unsafe_declarations(generator) -> None:
    from dataclasses import replace

    spec = generator.INGEST_GUIDE
    bad = (
        replace(spec, task_source=generator.Path("/etc/passwd")),
        replace(spec, image_root=generator.Path("docs/user/workflows/assets/../../x")),
        replace(spec, output=generator.Path("docs/user/guide.xml")),
        replace(spec, output=generator.Path("neuconn_app/static/guide.html")),
        replace(spec, task_prefix=spec.ref_prefix),
        replace(spec, theme_storage_key='x"; alert(1); //'),
        replace(spec, max_bytes=generator.MAX_DOCUMENT_BYTES + 1),
        replace(spec, key="Not A Key"),
    )
    for candidate in bad:
        with pytest.raises(generator.GuideError):
            generator.validate_spec(candidate)


def test_per_guide_size_budget_is_enforced(generator, tmp_path: Path) -> None:
    from dataclasses import replace

    spec = replace(generator.get_guide("functional_analysis"), max_bytes=64)
    root = _spec_repo(generator, tmp_path, spec)
    with pytest.raises(generator.GuideError) as excinfo:
        generator.build_document(root, spec)
    message = str(excinfo.value)
    assert "over the" in message
    assert "64-byte" in message
    assert spec.task_source.as_posix() in message
