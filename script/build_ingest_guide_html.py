#!/usr/bin/env python
"""Generate the self-contained, standalone DICOM ingest guide document.

The two Markdown documents under ``docs/user/workflows/`` remain the **only**
content source. This generator converts them into one read-only document that
Streamlit serves as a **static file** (``neuconn_app/static/ingest_guide.xml``
at ``/app/static/ingest_guide.xml``). The Streamlit page
``neuconn_app/pages_ingest/08_ingest_guide.py`` is only an authenticated
launcher that links to it. Nothing is generated at runtime.

Output format
-------------
The artifact is a **well-formed XHTML** document, not an HTML5 document, and it
is written with the ``.xml`` extension on purpose. Streamlit's
``AppStaticFileHandler`` forces ``Content-Type: text/plain`` plus
``X-Content-Type-Options: nosniff`` for every extension outside its safe list,
and ``.html`` is not in that list, so an ``.html`` artifact is shown as source
instead of being rendered. ``.xml`` is in the safe list and is served as
``application/xml``, which browsers render as XHTML. The generator therefore
also parses the finished document with an XML parser and refuses to emit a
document that is not well formed.

Design rules
------------
* **Deterministic.** No timestamp, no random value, no environment-dependent
  ordering. Regenerating from the same sources yields byte-identical output.
* **Self-contained.** Every screenshot is embedded as a ``data:`` URI, the CSS
  and the single navigation script are inline. No external stylesheet, script,
  font or image is referenced.
* **Task-first.** The generated page opens with the "What do you need to do?"
  task index; the ~2000-line detailed reference comes after the twelve
  workflows, never before the index. A sticky navigation column repeats the
  twelve tasks so they stay reachable while scrolling.
* **Collision-resistant anchors.** Every generated heading id is namespaced by
  the source document it came from (``task-`` for
  ``dicom-ingest-workflows.md``, ``ref-`` for ``dicom-ingest.md``). A heading
  that exists in both documents therefore produces two distinct ids, and a
  same-document Markdown link is rewritten with the prefix of the document the
  link lives in. Only the shared ``task-index`` section id is unprefixed.
* **Accessible headings.** The template owns the single ``<h1>``. Each section
  carries its own visible ``<h2>``; source document titles and subsections are
  demoted so no level is skipped and nothing competes with the page ``<h1>``.
* **No broken links.** Cross-document Markdown links become in-page anchors,
  and links to repository files (the capture harness, the capture manifest)
  become inert ``<code>`` path labels rather than unresolvable URLs.
* **Fail closed.** The build aborts with :class:`GuideError` on an unsafe
  internal anchor, on an image source that resolves outside the screenshot
  asset root, on any rendered ``href`` without a matching ``id``, on a document
  that is not well-formed XML, and when the finished document exceeds
  :data:`MAX_DOCUMENT_BYTES`.

Usage
-----
    python script/build_ingest_guide_html.py            # write the artifact
    python script/build_ingest_guide_html.py --check    # fail when stale
    python script/build_ingest_guide_html.py --guide functional_preprocessing

Guides
------
A guide is described by one :class:`GuideSpec` in :data:`GUIDES`. A spec is the
only place a Markdown source, an image root or a static output filename may come
from, so ``--guide`` selects a guide but can never invent a path. Every spec is
validated at import time by :func:`validate_spec` (repo-relative paths, sources
under ``docs/user/workflows``, screenshots under
``docs/user/workflows/assets``, output directly inside ``neuconn_app/static``
with the ``.xml`` extension, distinct anchor prefixes, a safe theme storage
key). ``ingest`` is the default and the only guide with sources today; the
functional guides are declared so their roots and output names are fixed, and a
build of either fails closed until its Markdown exists.
"""

from __future__ import annotations

import argparse
import base64
import html as html_module
import posixpath
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]

#: Everything below is repo-relative on purpose (AGENTS.md section 3).
DOC_DIR = Path("docs/user/workflows")
TASK_SOURCE = DOC_DIR / "dicom-ingest-workflows.md"
DETAIL_SOURCE = DOC_DIR / "dicom-ingest.md"
#: The only directory a screenshot may be read from, after resolution.
IMAGE_ROOT = DOC_DIR / "assets" / "dicom-ingest"
TEMPLATE = Path("neuconn_app/templates/ingest_guide.html.j2")
#: Streamlit serves ``neuconn_app/static/`` at ``/app/static/``. The artifact is
#: written with the ``.xml`` extension because Streamlit's static handler
#: refuses to serve ``.html`` with an HTML content type (see the module
#: docstring).
DEFAULT_OUTPUT = Path("neuconn_app/static/ingest_guide.xml")

TITLE = "DICOM ingest guide"
LEDE = (
    "Task-first help for the Data Ingest module. Find the job you have to do, "
    "follow that workflow end to end, and use the detailed reference when you "
    "need the exact procedure. This page is read-only."
)

#: The anchor every "Back to task index" link points at. This is the only
#: unprefixed identifier: it is shared by both source documents on purpose.
TASK_INDEX_ID = "task-index"
TASK_SECTION_ID = "task-workflows"
DETAIL_SECTION_ID = "detailed-reference"
#: Visible text of the synthetic detailed-reference section heading and of the
#: sticky index link that points at it. Shared by every guide.
DETAIL_SECTION_LABEL = "Detailed reference"
#: Visible ``<h2>`` ids for the two synthetic section headings. They are kept
#: distinct from the section ids so an ``id`` is never used twice.
TASK_SECTION_HEADING_ID = "task-workflows-heading"
DETAIL_SECTION_HEADING_ID = "detailed-reference-heading"

#: Anchor namespace per source document. Two documents may legitimately use the
#: same heading text, so a bare GitHub slug is not a safe identifier once both
#: documents are merged into one page.
TASK_PREFIX = "task-"
REF_PREFIX = "ref-"

#: Internal document keys. ``task`` is dicom-ingest-workflows.md and ``ref`` is
#: dicom-ingest.md; they are used to namespace anchors and to resolve links.
DOC_KEYS: tuple[str, str] = ("task", "ref")
DOC_PREFIX: dict[str, str] = {"task": TASK_PREFIX, "ref": REF_PREFIX}
DOC_SOURCE: dict[str, str] = {
    "task": TASK_SOURCE.name,
    "ref": DETAIL_SOURCE.name,
}

#: Hard ceiling on the finished artifact. Screenshots are embedded as base64
#: ``data:`` URIs, so the artifact grows with every distinct PNG; without a
#: budget the page could silently become too heavy to render in the app.
MAX_DOCUMENT_BYTES = 5 * 1024 * 1024

NAV_ITEMS: tuple[dict[str, str], ...] = (
    {"id": TASK_INDEX_ID, "label": "What do you need to do?"},
    {"id": TASK_SECTION_ID, "label": "Task workflows"},
    {"id": DETAIL_SECTION_ID, "label": "Detailed reference"},
    {"id": "quick-issue-index", "label": "Quick issue index"},
)

#: The slug of the task index heading inside the task source document.
TASK_INDEX_HEADING_SLUG = "what-do-you-need-to-do"

#: The slug of the detail document heading the top navigation links to. It is
#: resolved through the reference slug map at build time, never hardcoded.
QUICK_ISSUE_SLUG = "quick-issue-index"

#: Source heading levels are demoted by this offset inside the two content
#: sections, so the template ``<h1>`` stays the only level-1 heading and the
#: synthetic section ``<h2>`` headings stay the direct children of the page.
CONTENT_LEVEL_OFFSET = 2

BACKLINK_LABEL = "↑ Back to task index"


# ---------------------------------------------------------------------------
# Markdown subset (only what the two source documents actually use)
# ---------------------------------------------------------------------------

FENCE_RE = re.compile(r"^```(.*)$")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
HR_RE = re.compile(r"^(?:---|\*\*\*|___)\s*$")
UL_RE = re.compile(r"^(\s*)[-*+][ \t]+(.*)$")
OL_RE = re.compile(r"^(\s*)(\d+)[.)][ \t]+(.*)$")
TABLE_SEP_RE = re.compile(r"^\|(?:\s*:?-{1,}:?\s*\|)+$")
IMAGE_ONLY_RE = re.compile(r"^\s*!\[(.*?)\]\(([^)]+)\)\s*$")

CODE_SPAN_RE = re.compile(r"`([^`]+)`")
IMAGE_INLINE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]*)\)")
LINK_RE = re.compile(r"\[((?:[^\[\]]|\x00T\d+\x00)*)\]\(([^)\s]*)\)")
STRONG_RE = re.compile(r"\*\*(.+?)\*\*")
EM_RE = re.compile(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)")

_SENTINEL = "\x00T{}\x00"
_PLACEHOLDER_RE = re.compile(r"\x00T(\d+)\x00")

#: An internal anchor may only contain word characters and hyphens. This is
#: exactly what ``slugify`` can produce, and it excludes quotes, angle
#: brackets, ampersands, whitespace and path separators, so a hostile anchor in
#: the Markdown cannot break out of an ``href`` / ``id`` attribute.
ANCHOR_RE = re.compile(r"[\w-]+")

#: Post-build validation patterns (attribute values only; base64 payloads
#: cannot contain a space or a quote, so they can never match these).
_ID_ATTR_RE = re.compile(r'\sid="([^"]*)"')
_HREF_ATTR_RE = re.compile(r'\shref="([^"]*)"')
_SRC_ATTR_RE = re.compile(r'\ssrc="([^"]*)"')


def _require_anchor(anchor: str, context: str) -> str:
    """Return *anchor* only when it is a safe bare fragment identifier."""

    if not anchor or ANCHOR_RE.fullmatch(anchor) is None:
        raise GuideError(
            f"refusing unsafe internal anchor in {context}: {anchor!r}"
        )
    return anchor


def _anchor_href(anchor: str, context: str) -> str:
    """A validated and attribute-escaped ``#anchor`` href value."""

    return "#" + html_module.escape(_require_anchor(anchor, context), quote=True)


def _anchor_id(anchor: str, context: str) -> str:
    """A validated and attribute-escaped ``id`` value."""

    return html_module.escape(_require_anchor(anchor, context), quote=True)


def _restore(text: str, tokens: dict[str, str]) -> str:
    """Resolve every inline placeholder, innermost first."""

    for _ in range(16):
        if not _PLACEHOLDER_RE.search(text):
            return text
        text = _PLACEHOLDER_RE.sub(lambda match: tokens[match.group(1)], text)
    raise GuideError("unresolved inline placeholder")


def _list_marker(line: str) -> tuple[int, int, str, bool] | None:
    """``(indent, text_column, text, ordered)`` for a list marker line."""

    ordered_match = OL_RE.match(line)
    if ordered_match is not None:
        return (
            len(ordered_match.group(1)),
            ordered_match.start(3),
            ordered_match.group(3),
            True,
        )
    unordered_match = UL_RE.match(line)
    if unordered_match is not None:
        return (
            len(unordered_match.group(1)),
            unordered_match.start(2),
            unordered_match.group(2),
            False,
        )
    return None


class GuideError(RuntimeError):
    """Raised when the sources cannot be converted safely."""


def slugify(text: str) -> str:
    """GitHub-compatible heading slug (matches tests/test_ingest_docs.py)."""

    text = text.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s+", "-", text)


# ---------------------------------------------------------------------------
# Declarative guide registry
# ---------------------------------------------------------------------------
#
# Every generated guide is described by one :class:`GuideSpec`. A spec is the
# **only** place a source path, an image root or an output filename may come
# from: the CLI can select a guide by key, but it can never invent a root or an
# output name. That keeps the build deterministic and keeps the published
# artifact set closed.

#: Directory every generated artifact is written to. Streamlit serves
#: ``neuconn_app/static/`` at ``/app/static/`` **without authentication**, so
#: nothing else may ever be written there.
STATIC_ROOT = Path("neuconn_app/static")

#: The only directories a spec may read Markdown sources / screenshots from.
SOURCE_ROOT = Path("docs/user/workflows")
ASSET_ROOT_PREFIX = Path("docs/user/workflows/assets")
TEMPLATE_ROOT = Path("neuconn_app/templates")

#: A theme storage key must look like ``neuconn.<name>Guide.theme`` so it can
#: never inject a quote into the inline script.
THEME_KEY_RE = re.compile(r"neuconn\.[A-Za-z0-9]+Guide\.theme")

#: An anchor prefix must be a lowercase word followed by a hyphen, so every id
#: a spec can produce still satisfies :data:`ANCHOR_RE`.
PREFIX_RE = re.compile(r"[a-z][a-z0-9]*-")


@dataclass(frozen=True)
class GuideSpec:
    """One declaratively configured standalone guide.

    All paths are **repo-relative** (AGENTS.md section 3) and are validated by
    :func:`validate_spec` before any guide can be built.
    """

    key: str
    title: str
    lede: str
    task_source: Path
    detail_source: Path
    image_root: Path
    template: Path
    output: Path
    task_prefix: str
    ref_prefix: str
    theme_storage_key: str
    max_bytes: int = MAX_DOCUMENT_BYTES
    task_index_heading_slug: str = "what-do-you-need-to-do"
    quick_issue_slug: str = "quick-issue-index"


def validate_spec(spec: GuideSpec) -> GuideSpec:
    """Fail closed when a spec could read or write outside its allowed roots."""

    if not spec.key or not re.fullmatch(r"[a-z][a-z0-9_]*", spec.key):
        raise GuideError(f"invalid guide key: {spec.key!r}")

    for label, path in (
        ("task source", spec.task_source),
        ("detail source", spec.detail_source),
        ("image root", spec.image_root),
        ("template", spec.template),
        ("output", spec.output),
    ):
        if path.is_absolute() or ".." in path.parts:
            raise GuideError(
                f"guide {spec.key!r}: {label} must be a repo-relative path "
                f"without '..': {path}"
            )

    for label, path, root in (
        ("task source", spec.task_source, SOURCE_ROOT),
        ("detail source", spec.detail_source, SOURCE_ROOT),
        ("image root", spec.image_root, ASSET_ROOT_PREFIX),
        ("template", spec.template, TEMPLATE_ROOT),
        ("output", spec.output, STATIC_ROOT),
    ):
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise GuideError(
                f"guide {spec.key!r}: {label} {path} is outside {root}"
            ) from exc

    if spec.output.suffix != ".xml":
        raise GuideError(
            f"guide {spec.key!r}: output must use the .xml extension "
            "(Streamlit refuses to serve .html as HTML): "
            f"{spec.output}"
        )
    if spec.output.name == "" or spec.output.parent != STATIC_ROOT:
        raise GuideError(
            f"guide {spec.key!r}: output must be a file directly inside "
            f"{STATIC_ROOT}: {spec.output}"
        )

    for label, prefix in (("task", spec.task_prefix), ("ref", spec.ref_prefix)):
        if PREFIX_RE.fullmatch(prefix) is None:
            raise GuideError(
                f"guide {spec.key!r}: {label} anchor prefix must match "
                f"{PREFIX_RE.pattern}: {prefix!r}"
            )
    if spec.task_prefix == spec.ref_prefix:
        raise GuideError(
            f"guide {spec.key!r}: the two anchor prefixes must differ so a "
            "heading shared by both sources keeps two distinct ids"
        )
    if THEME_KEY_RE.fullmatch(spec.theme_storage_key) is None:
        raise GuideError(
            f"guide {spec.key!r}: theme storage key must match "
            f"{THEME_KEY_RE.pattern}: {spec.theme_storage_key!r}"
        )
    if not 0 < spec.max_bytes <= MAX_DOCUMENT_BYTES:
        raise GuideError(
            f"guide {spec.key!r}: size budget must be positive and no larger "
            f"than {MAX_DOCUMENT_BYTES} bytes: {spec.max_bytes}"
        )
    for label, slug in (
        ("task index heading slug", spec.task_index_heading_slug),
        ("quick issue slug", spec.quick_issue_slug),
    ):
        _require_anchor(slug, f"guide {spec.key!r} {label}")
    return spec


#: The DICOM ingest guide: the default, and the only guide with sources today.
INGEST_GUIDE = GuideSpec(
    key="ingest",
    title=TITLE,
    lede=LEDE,
    task_source=TASK_SOURCE,
    detail_source=DETAIL_SOURCE,
    image_root=IMAGE_ROOT,
    template=TEMPLATE,
    output=DEFAULT_OUTPUT,
    task_prefix=TASK_PREFIX,
    ref_prefix=REF_PREFIX,
    theme_storage_key="neuconn.ingestGuide.theme",
    max_bytes=MAX_DOCUMENT_BYTES,
    task_index_heading_slug=TASK_INDEX_HEADING_SLUG,
    quick_issue_slug=QUICK_ISSUE_SLUG,
)

#: Declared up front so the roots and the static output names are fixed before
#: any content exists. A build of either guide fails closed until its two
#: Markdown sources are added; no artifact is written.
FUNCTIONAL_PREPROCESSING_GUIDE = GuideSpec(
    key="functional_preprocessing",
    title="Functional preprocessing guide",
    lede=(
        "Task-first help for the fMRI preprocessing module: fMRIPrep, fMRIPrep "
        "QC, the FD gate, XCP-D and post-XCP-D QC. This page is read-only."
    ),
    task_source=SOURCE_ROOT / "functional-preprocessing-workflows.md",
    detail_source=SOURCE_ROOT / "functional-preprocessing.md",
    image_root=ASSET_ROOT_PREFIX / "functional-preprocessing",
    template=TEMPLATE,
    output=STATIC_ROOT / "functional_preprocessing_guide.xml",
    task_prefix=TASK_PREFIX,
    ref_prefix=REF_PREFIX,
    theme_storage_key="neuconn.functionalPreprocessingGuide.theme",
    max_bytes=MAX_DOCUMENT_BYTES,
)

FUNCTIONAL_ANALYSIS_GUIDE = GuideSpec(
    key="functional_analysis",
    title="Functional analysis guide",
    lede=(
        "Task-first help for the fMRI analysis module: local measures, seed and "
        "network connectivity, and group statistics. This page is read-only."
    ),
    task_source=SOURCE_ROOT / "functional-analysis-workflows.md",
    detail_source=SOURCE_ROOT / "functional-analysis.md",
    image_root=ASSET_ROOT_PREFIX / "functional-analysis",
    template=TEMPLATE,
    output=STATIC_ROOT / "functional_analysis_guide.xml",
    task_prefix=TASK_PREFIX,
    ref_prefix=REF_PREFIX,
    theme_storage_key="neuconn.functionalAnalysisGuide.theme",
    max_bytes=MAX_DOCUMENT_BYTES,
)

GUIDES: dict[str, GuideSpec] = {
    spec.key: validate_spec(spec)
    for spec in (
        INGEST_GUIDE,
        FUNCTIONAL_PREPROCESSING_GUIDE,
        FUNCTIONAL_ANALYSIS_GUIDE,
    )
}

DEFAULT_GUIDE_KEY = INGEST_GUIDE.key


def get_guide(key: str) -> GuideSpec:
    """Return the registered spec for *key*, or fail closed."""

    try:
        return GUIDES[key]
    except KeyError:
        known = ", ".join(sorted(GUIDES))
        raise GuideError(f"unknown guide: {key!r} (known guides: {known})") from None



# ---------------------------------------------------------------------------
# Block parsing
# ---------------------------------------------------------------------------


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_block_start(line: str, following: str | None) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.startswith("```"):
        return True
    if HEADING_RE.match(stripped):
        return True
    if HR_RE.match(stripped):
        return True
    if UL_RE.match(line) or OL_RE.match(line):
        return True
    if IMAGE_ONLY_RE.match(line):
        return True
    if stripped.startswith("|") and following is not None:
        if TABLE_SEP_RE.match(following.strip()):
            return True
    return False


def split_table_row(line: str) -> list[str]:
    """Split one Markdown table row, ignoring pipes inside code spans."""

    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    cells: list[str] = []
    current: list[str] = []
    in_code = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == "`":
            in_code = not in_code
            current.append(char)
        elif char == "\\" and index + 1 < len(text) and text[index + 1] == "|":
            current.append("|")
            index += 1
        elif char == "|" and not in_code:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        index += 1
    cells.append("".join(current).strip())
    return cells


def _parse_list(lines: Sequence[str], start: int) -> tuple[dict[str, Any], int]:
    first = _list_marker(lines[start])
    assert first is not None
    base_indent, _, _, ordered = first

    items: list[list[str]] = []
    current: list[str] | None = None
    index = start
    total = len(lines)

    while index < total:
        line = lines[index]
        if not line.strip():
            look = index
            while look < total and not lines[look].strip():
                look += 1
            if look >= total:
                break
            nxt = lines[look]
            nxt_marker = _list_marker(nxt)
            if (
                nxt_marker is not None
                and nxt_marker[0] == base_indent
                and nxt_marker[3] == ordered
            ):
                index = look
                continue
            if _indent_of(nxt) > base_indent and current is not None:
                current.append("")
                index += 1
                continue
            break

        marker = _list_marker(line)
        if marker is not None and marker[0] == base_indent and marker[3] == ordered:
            current = [" " * marker[1] + marker[2]]
            items.append(current)
            index += 1
            continue
        if _indent_of(line) > base_indent and current is not None:
            current.append(line)
            index += 1
            continue
        break

    parsed_items: list[list[dict[str, Any]]] = []
    for item_lines in items:
        parsed_items.append(parse_blocks(_dedent(item_lines)))

    return {"type": "ol" if ordered else "ul", "items": parsed_items}, index


def _dedent(lines: Sequence[str]) -> list[str]:
    indents = [_indent_of(line) for line in lines if line.strip()]
    if not indents:
        return list(lines)
    cut = min(indents)
    return [line[cut:] if len(line) >= cut else line for line in lines]


def parse_blocks(lines: Sequence[str]) -> list[dict[str, Any]]:
    """Parse a Markdown block sequence into a small, explicit block tree."""

    blocks: list[dict[str, Any]] = []
    index = 0
    total = len(lines)

    while index < total:
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        stripped = line.strip()
        following = lines[index + 1] if index + 1 < total else None

        fence = FENCE_RE.match(stripped)
        if fence is not None and stripped.startswith("```"):
            language = fence.group(1).strip()
            index += 1
            body: list[str] = []
            while index < total and not lines[index].strip().startswith("```"):
                body.append(lines[index])
                index += 1
            if index >= total:
                raise GuideError("unterminated fenced code block")
            index += 1
            blocks.append({"type": "code", "lang": language, "lines": body})
            continue

        heading = HEADING_RE.match(stripped)
        if heading is not None:
            blocks.append(
                {
                    "type": "heading",
                    "level": len(heading.group(1)),
                    "text": heading.group(2),
                }
            )
            index += 1
            continue

        if HR_RE.match(stripped):
            blocks.append({"type": "hr"})
            index += 1
            continue

        if stripped.startswith("|") and following is not None:
            if TABLE_SEP_RE.match(following.strip()):
                header = split_table_row(stripped)
                index += 2
                rows: list[list[str]] = []
                while index < total and lines[index].strip().startswith("|"):
                    rows.append(split_table_row(lines[index].strip()))
                    index += 1
                blocks.append({"type": "table", "header": header, "rows": rows})
                continue

        if UL_RE.match(line) or OL_RE.match(line):
            block, index = _parse_list(lines, index)
            blocks.append(block)
            continue

        image = IMAGE_ONLY_RE.match(line)
        if image is not None:
            blocks.append(
                {"type": "image", "alt": image.group(1), "src": image.group(2)}
            )
            index += 1
            continue

        paragraph: list[str] = []
        while index < total and lines[index].strip():
            nxt = lines[index + 1] if index + 1 < total else None
            if paragraph and _is_block_start(lines[index], nxt):
                break
            if not paragraph and _is_block_start(lines[index], nxt):
                # Defensive: never loop forever on an unparsable line.
                paragraph.append(lines[index].strip())
                index += 1
                break
            paragraph.append(lines[index].strip())
            index += 1
        blocks.append({"type": "para", "lines": paragraph})

    return blocks


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _png_size(data: bytes) -> tuple[int, int]:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise GuideError("embedded asset is not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


class Renderer:
    """Converts the parsed block tree into HTML."""

    def __init__(
        self,
        doc_dir: Path,
        asset_root: Path,
        image_root: Path,
        source_names: tuple[str, str],
        doc_anchors: dict[str, str],
        slug_maps: dict[str, dict[str, str]],
        spec: GuideSpec | None = None,
    ) -> None:
        self.spec = spec if spec is not None else INGEST_GUIDE
        self.doc_dir = doc_dir
        self.asset_root = asset_root
        self.image_root = image_root.resolve()
        self.source_names = source_names
        self.doc_anchors = doc_anchors
        self.slug_maps = slug_maps
        self.doc_prefix: dict[str, str] = {
            "task": self.spec.task_prefix,
            "ref": self.spec.ref_prefix,
        }
        self.doc_source: dict[str, str] = {
            "task": self.spec.task_source.name,
            "ref": self.spec.detail_source.name,
        }
        self._image_cache: dict[str, dict[str, Any]] = {}
        self.embedded_images: list[str] = []

    # -- inline ------------------------------------------------------------

    def _image_html(self, alt: str, src: str) -> str:
        if posixpath.isabs(src) or src.startswith("\\"):
            raise GuideError(f"image source must be relative: {src!r}")
        path = (self.asset_root / src).resolve()
        try:
            path.relative_to(self.image_root)
        except ValueError as exc:
            raise GuideError(
                "image source resolves outside the screenshot asset root: "
                f"{src!r} -> {path}"
            ) from exc
        if not path.is_file():
            raise GuideError(f"missing screenshot: {src}")
        cached = self._image_cache.get(src)
        if cached is None:
            data = path.read_bytes()
            width, height = _png_size(data)
            cached = {
                "uri": "data:image/png;base64,"
                + base64.b64encode(data).decode("ascii"),
                "width": width,
                "height": height,
                "sha256_bytes": data,
            }
            self._image_cache[src] = cached
        self.embedded_images.append(src)
        # Self-closed: the artifact is well-formed XHTML, served as XML.
        return (
            f'<img src="{cached["uri"]}" alt="{html_module.escape(alt, quote=True)}"'
            f' width="{cached["width"]}" height="{cached["height"]}"/>'
        )

    def _namespaced_anchor(self, doc_key: str, anchor: str, target: str) -> str:
        """Map a Markdown fragment onto the namespaced id of *doc_key*.

        The fragment is allowlisted first, so a hostile anchor still aborts the
        build before any attribute is written. An anchor that no heading in
        *doc_key* provides is not resolved here: it is prefixed and handed on,
        so the post-build gate reports it as an unresolved ``href`` with the
        id it would have needed.
        """

        _require_anchor(anchor, f"link target {target!r}")
        resolved = self.slug_maps[doc_key].get(anchor)
        if resolved is None:
            resolved = self.doc_prefix[doc_key] + anchor
        return _require_anchor(resolved, f"link target {target!r}")

    def _doc_key_for_source(self, name: str) -> str:
        for key, source in self.doc_source.items():
            if source == name:
                return key
        raise GuideError(f"unknown source document: {name}")

    def _resolve_link(self, target: str, doc_key: str) -> tuple[str, str]:
        """Return ``(kind, value)`` where kind is ``anchor`` or ``code``.

        For ``anchor`` the value is the bare fragment identifier; it is
        allowlisted here and escaped again when the attribute is written.
        """

        path_part, _, anchor = target.partition("#")
        if path_part == "":
            if not anchor:
                raise GuideError("empty link target")
            return "anchor", self._namespaced_anchor(doc_key, anchor, target)
        name = posixpath.basename(path_part)
        if name in self.source_names and "/" not in path_part:
            target_key = self._doc_key_for_source(name)
            if anchor:
                return "anchor", self._namespaced_anchor(target_key, anchor, target)
            slug = self.doc_anchors.get(name)
            if slug is None:
                raise GuideError(f"no anchor for document link: {target}")
            return "anchor", slug
        repo_relative = posixpath.normpath(posixpath.join(str(self.doc_dir), path_part))
        return "code", repo_relative

    def render_inline(self, text: str, doc_key: str) -> str:
        tokens: dict[str, str] = {}

        def add(value: str) -> str:
            key = str(len(tokens))
            tokens[key] = value
            return _SENTINEL.format(key)

        working = CODE_SPAN_RE.sub(
            lambda match: add(
                "<code>" + html_module.escape(match.group(1), quote=False) + "</code>"
            ),
            text,
        )
        working = IMAGE_INLINE_RE.sub(
            lambda match: add(self._image_html(match.group(1), match.group(2))),
            working,
        )

        def strip_link(match: re.Match[str]) -> str:
            target = match.group(2)
            kind, value = self._resolve_link(target, doc_key)
            inner = self._escape_and_emphasise(match.group(1), add)
            if kind == "anchor":
                return add(f'<a href="{_anchor_href(value, target)}">{inner}</a>')
            return add(
                '<code class="repo-path">'
                + html_module.escape(value, quote=False)
                + "</code>"
            )

        working = LINK_RE.sub(strip_link, working)
        return _restore(self._escape_and_emphasise(working, add), tokens)

    @staticmethod
    def _escape_and_emphasise(text: str, add: Callable[[str], str]) -> str:
        escaped = html_module.escape(text, quote=False)
        escaped = STRONG_RE.sub(
            lambda match: add("<strong>" + match.group(1) + "</strong>"), escaped
        )
        escaped = EM_RE.sub(
            lambda match: add("<em>" + match.group(1) + "</em>"), escaped
        )
        return escaped

    # -- blocks ------------------------------------------------------------

    @staticmethod
    def _is_italic_caption(block: dict[str, Any]) -> str | None:
        if block.get("type") != "para":
            return None
        lines = block["lines"]
        if len(lines) != 1:
            return None
        text = lines[0]
        if len(text) < 3 or not text.startswith("*") or not text.endswith("*"):
            return None
        if text.startswith("**") or text.endswith("**"):
            return None
        return text[1:-1]

    def render_blocks(self, blocks: Sequence[dict[str, Any]], doc_key: str) -> list[str]:
        out: list[str] = []
        index = 0
        total = len(blocks)
        while index < total:
            block = blocks[index]
            kind = block["type"]
            if kind == "heading":
                out.extend(self._render_heading(block, doc_key))
            elif kind == "hr":
                # Self-closed: the artifact is well-formed XHTML, served as XML.
                out.append("<hr/>")
            elif kind == "para":
                text = " ".join(block["lines"])
                out.append(f"<p>{self.render_inline(text, doc_key)}</p>")
            elif kind == "code":
                out.extend(self._render_code(block))
            elif kind == "table":
                out.extend(self._render_table(block, doc_key))
            elif kind == "image":
                caption = None
                if index + 1 < total:
                    caption = self._is_italic_caption(blocks[index + 1])
                if caption is not None:
                    index += 1
                    out.append(
                        '<figure class="shot">'
                        + self._image_html(block["alt"], block["src"])
                        + "<figcaption>"
                        + self.render_inline(caption, doc_key)
                        + "</figcaption></figure>"
                    )
                else:
                    out.append(
                        '<figure class="shot">'
                        + self._image_html(block["alt"], block["src"])
                        + "</figure>"
                    )
            elif kind in ("ul", "ol"):
                out.extend(self._render_list(block, doc_key))
            else:  # pragma: no cover - defensive
                raise GuideError(f"unknown block type: {kind}")
            index += 1
        return out

    def _render_heading(self, block: dict[str, Any], doc_key: str) -> list[str]:
        if "slug" not in block:
            raise GuideError(
                f"heading outside the document outline: {block.get('text')!r}"
            )
        level = max(1, min(6, block["level"]))
        slug = block["slug"]
        text = self.render_inline(block["text"], doc_key)
        identifier = _anchor_id(slug, f"heading {block['text']!r}")
        lines = [f'<h{level} id="{identifier}">{text}</h{level}>']
        if not block.get("no_backlink"):
            href = _anchor_href(TASK_INDEX_ID, "back-link")
            lines.append(
                f'<p class="backlink"><a href="{href}">{BACKLINK_LABEL}</a></p>'
            )
        return lines

    def _render_code(self, block: dict[str, Any]) -> list[str]:
        body = "\n".join(block["lines"])
        escaped = html_module.escape(body, quote=False)
        language = block["lang"]
        attribute = ""
        if language:
            attribute = f' class="language-{html_module.escape(language, quote=True)}"'
        return [f"<pre><code{attribute}>{escaped}</code></pre>"]

    def _render_table(self, block: dict[str, Any], doc_key: str) -> list[str]:
        header = "".join(
            f"<th>{self.render_inline(cell, doc_key)}</th>" for cell in block["header"]
        )
        rows = []
        for row in block["rows"]:
            cells = "".join(
                f"<td>{self.render_inline(cell, doc_key)}</td>" for cell in row
            )
            rows.append(f"<tr>{cells}</tr>")
        body = "".join(rows)
        return [
            '<div class="table-wrap">',
            f"<table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>",
            "</div>",
        ]

    def _render_list(self, block: dict[str, Any], doc_key: str) -> list[str]:
        tag = block["type"]
        parts = [f"<{tag}>"]
        for item_blocks in block["items"]:
            inner = self.render_blocks(item_blocks, doc_key)
            if len(inner) == 1 and inner[0].startswith("<p>") and inner[0].endswith("</p>"):
                parts.append(f"<li>{inner[0][3:-4]}</li>")
            else:
                parts.append("<li>" + "".join(inner) + "</li>")
        parts.append(f"</{tag}>")
        return parts


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


def _split_task_document(
    blocks: list[dict[str, Any]],
    index_slug: str = TASK_INDEX_HEADING_SLUG,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    index_at = None
    for position, block in enumerate(blocks):
        if block["type"] == "heading" and slugify(block["text"]) == index_slug:
            index_at = position
            break
    if index_at is None:
        raise GuideError("task index heading not found in the task source")

    end = index_at + 1
    while end < len(blocks):
        block = blocks[end]
        if block["type"] == "heading" and block["level"] <= 2:
            break
        end += 1

    pre = blocks[:index_at]
    index_heading = blocks[index_at]
    index_body = blocks[index_at + 1 : end]
    rest = blocks[end:]
    return pre, index_heading, index_body, rest


def _assign_slugs(blocks: Iterable[dict[str, Any]], prefix: str) -> dict[str, str]:
    """Namespace every heading id of one source document with *prefix*.

    Returns the Markdown-slug -> namespaced-id map the link resolver uses. The
    first occurrence of a repeated heading wins the bare slug, which is what
    GitHub does and therefore what a Markdown ``#slug`` link means.
    """

    seen: dict[str, int] = {}
    slug_map: dict[str, str] = {}
    for block in blocks:
        if block["type"] != "heading":
            continue
        base = slugify(block["text"])
        if not base:
            raise GuideError(f"heading without a slug: {block['text']!r}")
        count = seen.get(base, 0) + 1
        seen[base] = count
        block["slug"] = _require_anchor(
            prefix + (base if count == 1 else f"{base}-{count}"),
            f"heading {block['text']!r}",
        )
        slug_map.setdefault(base, block["slug"])
    return slug_map


def _demote_headings(blocks: Iterable[dict[str, Any]], offset: int) -> None:
    """Shift every source heading level down by *offset*, clamped at ``<h6>``."""

    for block in blocks:
        if block["type"] != "heading":
            continue
        block["level"] = max(1, min(6, block["level"] + offset))


def validate_document(document: str) -> None:
    """Fail closed when the rendered guide is not internally consistent.

    * every ``href`` must be a ``#fragment`` that resolves to an ``id`` in the
      same document (no external link, no dangling anchor);
    * every ``id`` must be unique, so a fragment resolves to exactly one target;
    * every ``src`` must be an embedded PNG data URI (no remote resource).

    This runs on the finished document, so it also covers anchors and links
    produced by the template, not only the ones the Markdown produced.
    """

    raw_ids = [html_module.unescape(value) for value in _ID_ATTR_RE.findall(document)]
    ids = set(raw_ids)
    problems: set[str] = set()
    duplicated = sorted({value for value in raw_ids if raw_ids.count(value) > 1})
    for value in duplicated:
        problems.add(f"duplicate id {value!r}")
    for raw in _HREF_ATTR_RE.findall(document):
        href = html_module.unescape(raw)
        if not href.startswith("#"):
            problems.add(f"non-anchor href {href!r}")
            continue
        if href[1:] not in ids:
            problems.add(f"unresolved anchor href {href!r}")
    for raw in _SRC_ATTR_RE.findall(document):
        if not raw.startswith("data:image/png;base64,"):
            problems.add(f"non-embedded src {raw[:48]!r}")
    if problems:
        raise GuideError(
            "generated guide failed validation: " + "; ".join(sorted(problems))
        )


def validate_well_formed(document: str) -> None:
    """Fail closed when the finished document is not well-formed XML.

    The artifact is served as ``application/xml``, so the browser uses an XML
    parser. A single unescaped ``&`` or an unclosed void element would turn the
    whole guide into an XML parse error page, so this is a build gate and not
    only a test.
    """

    import xml.etree.ElementTree as ElementTree

    try:
        ElementTree.fromstring(document)
    except ElementTree.ParseError as exc:
        raise GuideError(
            f"generated guide is not well-formed XML: {exc}. The artifact is "
            "served as application/xml, so an XML parse error would replace the "
            "whole guide with a browser error page."
        ) from exc


def _task_nav_items(
    index_body: Sequence[dict[str, Any]], slug_map: dict[str, str]
) -> list[dict[str, str]]:
    """The twelve task rows of the index table, as ``{id, label}`` pairs.

    The sticky navigation column repeats exactly the links the in-flow task
    index offers, so it is derived from the same parsed table rather than from
    a second hand-maintained list.
    """

    items: list[dict[str, str]] = []
    for block in index_body:
        if block["type"] != "table":
            continue
        for row in block["rows"]:
            if not row:
                continue
            cell = row[-1]
            match = LINK_RE.search(cell)
            if match is None:
                continue
            target = match.group(2)
            if not target.startswith("#"):
                continue
            anchor = target[1:]
            identifier = slug_map.get(anchor)
            if identifier is None:
                raise GuideError(
                    f"task index row links to an unknown task anchor: {target!r}"
                )
            items.append(
                {
                    "id": _anchor_id(identifier, f"task index row {target!r}"),
                    "label": html_module.escape(match.group(1), quote=True),
                }
            )
        break
    if not items:
        raise GuideError("the task index table produced no navigation entries")
    return items


def enforce_size_budget(document: str, spec: GuideSpec | None = None) -> int:
    """Fail closed when the finished document exceeds the guide's size budget.

    Defaults to the ingest guide, so the historical one-argument call keeps its
    exact behaviour and message. Returns the encoded size so callers can report
    it.
    """

    spec = spec if spec is not None else INGEST_GUIDE
    limit = spec.max_bytes
    size = len(document.encode("utf-8"))
    if size > limit:
        raise GuideError(
            f"generated guide is {size} bytes "
            f"({size / 1024 / 1024:.2f} MiB), over the "
            f"{limit}-byte "
            f"({limit / 1024 / 1024:.0f} MiB) budget. "
            "Remedies: remove redundant image references from "
            f"{spec.task_source} and {spec.detail_source}; optimise or crop "
            f"the PNG screenshots under {spec.image_root}/; or raise "
            "MAX_DOCUMENT_BYTES in "
            "script/build_ingest_guide_html.py after review."
        )
    return size


def build_document(
    repo_root: Path, spec: GuideSpec | None = None
) -> tuple[str, dict[str, Any]]:
    """Build the guide HTML for *spec*. Returns ``(html, stats)``.

    *spec* defaults to the DICOM ingest guide, so every existing caller keeps
    byte-identical output.
    """

    spec = validate_spec(spec if spec is not None else INGEST_GUIDE)

    task_path = repo_root / spec.task_source
    detail_path = repo_root / spec.detail_source
    for label, path, source in (
        ("task source", task_path, spec.task_source),
        ("detail source", detail_path, spec.detail_source),
    ):
        if not path.is_file():
            raise GuideError(f"guide {spec.key!r}: missing {label}: {source}")
    asset_root = task_path.parent

    task_blocks = parse_blocks(task_path.read_text(encoding="utf-8").splitlines())
    detail_blocks = parse_blocks(detail_path.read_text(encoding="utf-8").splitlines())

    pre, index_heading, index_body, rest = _split_task_document(
        task_blocks, spec.task_index_heading_slug
    )
    index_heading["no_backlink"] = True

    # The task index heading is the visible heading of the task-index section,
    # so it keeps its source level (h2). Everything else is demoted so the
    # template h1 stays the only level-1 heading and the synthetic section
    # headings stay the direct children of the page.
    _demote_headings([index_heading], 0)
    _demote_headings(pre, CONTENT_LEVEL_OFFSET)
    _demote_headings(rest, CONTENT_LEVEL_OFFSET)
    _demote_headings(detail_blocks, CONTENT_LEVEL_OFFSET)

    slug_maps = {
        "task": _assign_slugs(
            [index_heading, *index_body, *pre, *rest], spec.task_prefix
        ),
        "ref": _assign_slugs(detail_blocks, spec.ref_prefix),
    }

    def _doc_title_slug(blocks: Sequence[dict[str, Any]], label: str) -> str:
        for block in blocks:
            if block["type"] == "heading":
                return block["slug"]
        raise GuideError(f"{label} has no heading to link to")

    doc_anchors = {
        spec.task_source.name: _doc_title_slug(pre, str(spec.task_source)),
        spec.detail_source.name: _doc_title_slug(detail_blocks, str(spec.detail_source)),
    }

    quick_issue_id = slug_maps["ref"].get(spec.quick_issue_slug)
    if quick_issue_id is None:
        raise GuideError(
            f"{spec.detail_source} has no '{spec.quick_issue_slug}' heading for "
            "the top navigation to link to"
        )

    renderer = Renderer(
        doc_dir=spec.task_source.parent,
        asset_root=asset_root,
        image_root=repo_root / spec.image_root,
        source_names=(spec.task_source.name, spec.detail_source.name),
        doc_anchors=doc_anchors,
        slug_maps=slug_maps,
        spec=spec,
    )

    index_html = renderer.render_blocks([index_heading, *index_body], "task")
    task_html = renderer.render_blocks([*pre, *rest], "task")
    detail_html = renderer.render_blocks(detail_blocks, "ref")

    def _id(identifier: str, context: str) -> str:
        return _anchor_id(identifier, context)

    section_ids = {
        TASK_INDEX_ID: "task index section",
        TASK_SECTION_ID: "task workflow section",
        DETAIL_SECTION_ID: "detailed reference section",
    }
    body_lines = [
        f'<section id="{_id(TASK_INDEX_ID, section_ids[TASK_INDEX_ID])}"'
        f' aria-labelledby="{_id(index_heading["slug"], "task index heading")}">',
        *index_html,
        "</section>",
        f'<section id="{_id(TASK_SECTION_ID, section_ids[TASK_SECTION_ID])}"'
        f' aria-labelledby="{_id(TASK_SECTION_HEADING_ID, "task workflow heading")}">',
        f'<h2 id="{_id(TASK_SECTION_HEADING_ID, "task workflow heading")}">'
        "Task workflows</h2>",
        *task_html,
        "</section>",
        f'<section id="{_id(DETAIL_SECTION_ID, section_ids[DETAIL_SECTION_ID])}"'
        f' aria-labelledby="{_id(DETAIL_SECTION_HEADING_ID, "reference heading")}">',
        f'<h2 id="{_id(DETAIL_SECTION_HEADING_ID, "reference heading")}">'
        f"{DETAIL_SECTION_LABEL}</h2>",
        *detail_html,
        "</section>",
    ]
    body = "\n".join(body_lines)

    nav_ids = {
        TASK_INDEX_ID: TASK_INDEX_ID,
        TASK_SECTION_ID: TASK_SECTION_ID,
        DETAIL_SECTION_ID: DETAIL_SECTION_ID,
        spec.quick_issue_slug: quick_issue_id,
    }
    nav_items = [
        {"id": _id(nav_ids[item["id"]], "top navigation"), "label": item["label"]}
        for item in NAV_ITEMS
    ]

    task_nav_items = _task_nav_items(index_body, slug_maps["task"])

    from jinja2 import Environment, FileSystemLoader, StrictUndefined

    template_path = repo_root / spec.template
    if not template_path.is_file():
        raise GuideError(f"guide {spec.key!r}: missing template: {spec.template}")
    env = Environment(
        loader=FileSystemLoader(str(template_path.parent)),
        autoescape=False,
        undefined=StrictUndefined,
        keep_trailing_newline=True,
        trim_blocks=False,
        lstrip_blocks=False,
    )
    template = env.get_template(spec.template.name)
    document = template.render(
        title=spec.title,
        lede=spec.lede,
        nav_items=nav_items,
        task_nav_items=task_nav_items,
        body=body,
        theme_storage_key=spec.theme_storage_key,
        detail_section_id=DETAIL_SECTION_ID,
        detail_section_label=DETAIL_SECTION_LABEL,
    )
    if not document.endswith("\n"):
        document += "\n"

    # Post-build gate: an unresolved anchor or a non-embedded resource aborts
    # the build instead of shipping a broken or leaking guide.
    validate_document(document)

    # The artifact is served as application/xml, so a document that is not
    # well formed would render as a browser XML error page instead of the guide.
    validate_well_formed(document)

    # Size gate: the artifact is served by the app, so an oversized build is
    # a defect, not something to discover at runtime.
    size = enforce_size_budget(document, spec)

    stats = {
        "images_embedded": len(renderer.embedded_images),
        "images_distinct": len(renderer._image_cache),
        "bytes": size,
    }
    return document, stats


def _resolve_output(repo_root: Path, raw: str) -> Path:
    """Resolve *raw* against *repo_root* and refuse anything outside it.

    The published artifact set is closed: a build may only ever write inside the
    repository it was pointed at, so an absolute or traversing ``--output``
    cannot drop a guide somewhere the app does not serve.
    """

    output = (repo_root / raw).resolve()
    try:
        output.relative_to(repo_root)
    except ValueError:
        raise GuideError(
            "refusing an output path outside the repository root: "
            f"{raw!r} -> {output}"
        ) from None
    if output.suffix != ".xml":
        raise GuideError(
            f"refusing a non-.xml output path: {raw!r}. Streamlit serves "
            "neuconn_app/static/ without authentication and refuses to serve "
            ".html as HTML."
        )
    return output


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail when the committed artifact differs from a fresh build",
    )
    parser.add_argument(
        "--guide",
        default=DEFAULT_GUIDE_KEY,
        help=(
            "registered guide to build (default: %(default)s); known guides: "
            + ", ".join(sorted(GUIDES))
        ),
    )
    parser.add_argument(
        "--output",
        default=None,
        help=(
            "repo-relative output path; must stay inside the repository root "
            "and use the .xml extension (default: the selected guide's static "
            f"output, {DEFAULT_OUTPUT})"
        ),
    )
    parser.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="repository root used to resolve every repo-relative path",
    )
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    try:
        spec = get_guide(args.guide)
        raw_output = args.output if args.output is not None else str(spec.output)
        output = _resolve_output(repo_root, raw_output)
        document, stats = build_document(repo_root, spec)
    except GuideError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    payload = document.encode("utf-8")

    if args.check:
        if not output.is_file():
            print(f"STALE: {raw_output} does not exist", file=sys.stderr)
            return 1
        current = output.read_bytes()
        if current != payload:
            print(
                f"STALE: {raw_output} differs from a fresh build "
                f"({len(current)} bytes on disk, {len(payload)} bytes rebuilt)",
                file=sys.stderr,
            )
            return 1
        print(f"OK: {raw_output} is up to date ({stats['bytes']} bytes)")
        return 0

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(payload)
    print(
        f"wrote {raw_output} ({stats['bytes']} bytes, "
        f"{stats['images_embedded']} embedded images, "
        f"{stats['images_distinct']} distinct)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
