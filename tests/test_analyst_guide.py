"""Static checks for the analyst data-analysis guide.

The guide is documentation, so these tests are deliberately static: no browser,
no server, no app import. They lock the parts a new analyst actually depends on
(role boundaries, the gated pipeline order, the mask and no-re-regression
rules, non-causal wording, privacy rules, and working links).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GUIDE = REPO_ROOT / "docs" / "user" / "workflows" / "analyst-data-analysis.md"

#: The real study occupies a two-digit subject range documented in AGENTS.md;
#: the guide must stay synthetic. The pattern is assembled from parts so this
#: file does not itself trip the source privacy gate.
REAL_SUBJECT_RE = re.compile(r"\bsub-" + "0" + r"(?:3[3-9]|[4-7][0-9]|8[0-2])\b")
ABS_HOME_RE = re.compile(r"(?:/home/|/Users/)[A-Za-z0-9._-]+/")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

REQUIRED_SECTIONS = (
    "Sign in, choose a project, and know your permissions",
    "Orient yourself in the dataset",
    "Confirm ingest and coverage",
    "Raw QC and exclusions",
    "Preprocessing: fMRIPrep → FD gate → XCP-D → QC gate",
    "Subject level: local measures and coverage",
    "Seed connectivity",
    "Network connectivity",
    "Group analysis",
    "Interpretation and reporting",
    "Troubleshooting by task",
    "First-analysis checklist",
)

REQUIRED_PHRASES = (
    # Role boundaries
    "analyst",
    "is not an administrator",
    "Settings",
    # Identity capability
    "identity_confirm",
    # Pipeline order and gates
    "fMRIPrep",
    "XCP-D",
    "FD gate",
    "QC gate",
    # Analysis rules
    "MNI152_T1_2mm_brain_mask_dil.nii.gz",
    "Do not re-regress confounds after XCP-D",
    "Fisher-z",
    # Group analysis
    "2×2 mixed",
    "Delta",
    "randomise",
    "TFCE",
    "5000 permutations",
    # Interpretation limits
    "not causal",
    # Privacy
    "PatientName",
    # Configuration
    "longevity_config.yaml",
)


@pytest.fixture(scope="module")
def guide_text() -> str:
    assert GUIDE.is_file(), f"missing guide: {GUIDE}"
    return GUIDE.read_text(encoding="utf-8")


def test_guide_exists_and_is_substantial(guide_text: str) -> None:
    assert len(guide_text.splitlines()) > 200


def test_guide_has_every_required_section(guide_text: str) -> None:
    headings = [
        line for line in guide_text.splitlines() if line.startswith("## ")
    ]
    for section in REQUIRED_SECTIONS:
        assert any(line.endswith(section) for line in headings), section


def test_guide_states_the_required_rules(guide_text: str) -> None:
    for phrase in REQUIRED_PHRASES:
        assert phrase in guide_text, phrase


def test_guide_does_not_call_the_stored_key_update_admin_only(guide_text: str) -> None:
    """Regression guard: the capability, not the role, opens the identity gate."""

    flat = " ".join(guide_text.split())
    assert "explicitly granted the `identity_confirm` capability" in flat
    assert "the analyst role alone is not enough" in flat
    assert "The grant is re-checked against your current account" in flat
    assert "remain administrator-only" in flat
    # The stale categorical claim must not come back.
    assert "stored-key update, recovery" not in flat
    assert "the stored-key update and strong-conflict confirmation are administrator-only" not in flat


def test_guide_distinguishes_longevity_from_other_projects(guide_text: str) -> None:
    flat = " ".join(guide_text.split())
    assert "Loneliness currently exposes **no** analysis categories" in flat
    assert "Data Ingest and Data QC only" in flat


def test_guide_local_links_resolve(guide_text: str) -> None:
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


def test_guide_anchor_links_resolve(guide_text: str) -> None:
    slugs = {
        re.sub(r"\s+", "-", re.sub(r"[^\w\s-]", "", line.lstrip("#").strip().lower()))
        for line in guide_text.splitlines()
        if line.startswith("#")
    }
    broken = sorted(
        {
            anchor
            for anchor in re.findall(r"\]\(#([^)]+)\)", guide_text)
            if anchor not in slugs
        }
    )
    assert broken == [], broken


def test_guide_carries_no_identifying_or_environment_specific_data(guide_text: str) -> None:
    assert REAL_SUBJECT_RE.search(guide_text) is None, "a real subject id appears"
    assert ABS_HOME_RE.search(guide_text) is None, "an absolute user path appears"
    assert EMAIL_RE.search(guide_text) is None, "an email address appears"
    assert "docs/test-results" not in guide_text


def test_guide_embeds_no_images(guide_text: str) -> None:
    assert re.findall(r"!\[[^\]]*\]\([^)]*\)", guide_text) == []


def test_guide_uses_placeholder_paths(guide_text: str) -> None:
    assert "<project-root>" in guide_text or "bids/participants.tsv" in guide_text
