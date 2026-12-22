"""Guards on the recorded outputs and on the documented statements.

These read the committed artefacts; they never write to the pack.  They exist so
that a later run cannot silently change the recorded statuses, and so that the
two documentation corrections stay corrected.
"""
from __future__ import annotations

import json

import pytest

from ._support import DOCS, PACK, REPO

pytestmark = pytest.mark.skipif(
    not (DOCS / "grid_verification.json").is_file(),
    reason="recorded cerebellar outputs are not present in this checkout",
)


def test_recorded_classification_counts() -> None:
    grid = json.loads((DOCS / "grid_verification.json").read_text())
    assert grid["classification_counts"] == {
        "validated_native": 27,
        "validated_transformed": 2,
        "requires_transform": 13,
        "blocked": 5,
    }


def test_recorded_run_used_an_explicit_live_root() -> None:
    grid = json.loads((DOCS / "grid_verification.json").read_text())
    assert grid["live_root_used"], "the recorded outputs must come from an explicit --live-root run"
    assert grid["templateflow_root_used"]


def test_recorded_official_bytes() -> None:
    manifest = json.loads((PACK / "manifest.json").read_text())
    assert manifest["official_file_count"] == 88
    assert manifest["file_count"] == manifest["official_file_count"] + manifest["derived_file_count"]


def test_recorded_readiness_has_nothing_ready() -> None:
    readiness = json.loads((DOCS / "qsirecon_readiness.json").read_text())
    assert readiness["target_available"] is True
    assert all(v["qsirecon_ready_as_is"] is False for v in readiness["volumes"].values())


def test_reference_independence_is_recorded_per_volume() -> None:
    grid = json.loads((DOCS / "grid_verification.json").read_text())
    levels = set(grid["reference_independence_counts"])
    assert levels <= {"independent_templateflow_crosscheck", "independent_trusted_rendering",
                      "upstream_template_only", "none"}
    for rel, rec in grid["volumes"].items():
        assert "reference_independence" in rec, rel
        assert rec["reference_independence"]["level"] in levels


def test_symc_and_suit_are_not_claimed_as_independently_verified() -> None:
    grid = json.loads((DOCS / "grid_verification.json").read_text())
    seen = 0
    for rel, rec in grid["volumes"].items():
        space = rec.get("declared_space_identity")
        if space not in {"MNI152NLin2009cSymC", "SUIT"}:
            continue
        indep = rec["reference_independence"]
        assert indep["independent_crosscheck"] is False, rel
        if rec["classification"] == "blocked":
            # a blocked volume must not claim any reference evidence at all
            assert indep["level"] == "none", rel
        else:
            assert indep["level"] == "upstream_template_only", rel
            seen += 1
    assert seen > 0, "no SUIT / 2009cSymC volume was checked"


def test_qsirecon_directory_statement_is_4S456_only() -> None:
    text = (DOCS / "selection-pack.md").read_text()
    assert "Only the 4S456 copy exists in the QSIRecon atlas directory" in text
    assert "no**\n`LongevitySchaefer400TianCer` atlas directory there" in text or \
           "LongevitySchaefer400TianCer` atlas directory there" in text
    # the overbroad sentence must be gone
    assert "already native to XCP-D and to the QSIRecon atlas directory" not in text
    assert "only 4S456 is additionally present in the QSIRecon" in text


def test_heavy_helper_reference_uses_wait_then_claim() -> None:
    text = (PACK / "README.md").read_text()
    assert "heavy.cjs" in text
    assert 'wait ' in text and "claim " in text
    assert "openchamber-heavy run" not in text
    assert "claim.sh" not in text
