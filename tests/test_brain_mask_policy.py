"""Read-back classification of brain-mask provenance.

The project dilated MNI mask is the only policy-satisfying candidate.  The
legacy FSL fallback shares its file name, so a read-back path can never decide
compliance from a basename: it must use the recorded source, or the recorded
full path when the source key predates it.

Run:
    python -m pytest tests/test_brain_mask_policy.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import brain_mask_policy as bmp  # noqa: E402

NAME = bmp.BRAIN_MASK_FILENAME


# ---------------------------------------------------------------------------
# Path classification
# ---------------------------------------------------------------------------


def test_project_mask_path_is_project() -> None:
    assert (
        bmp.classify_brain_mask_path(f"/proj/atlases/{NAME}") == bmp.SOURCE_PROJECT
    )


def test_fsl_standard_path_is_fallback() -> None:
    assert (
        bmp.classify_brain_mask_path(f"/opt/fsl/data/standard/{NAME}")
        == bmp.SOURCE_FSL_FALLBACK
    )


def test_fsl_path_wins_over_an_atlases_lookalike() -> None:
    """``data/standard`` is the fallback even under an ``atlases`` root."""

    assert (
        bmp.classify_brain_mask_path(f"/x/atlases/data/standard/{NAME}")
        == bmp.SOURCE_FSL_FALLBACK
    )


def test_missing_and_blank_paths_are_none() -> None:
    assert bmp.classify_brain_mask_path(None) == bmp.SOURCE_NONE
    assert bmp.classify_brain_mask_path("") == bmp.SOURCE_NONE
    assert bmp.classify_brain_mask_path("   ") == bmp.SOURCE_NONE


def test_unrecognised_paths_are_unknown_never_compliant() -> None:
    for path in (
        f"/proj/masks/{NAME}",
        "/proj/atlases/some_other_mask.nii.gz",
        "/proj/atlases",
    ):
        assert bmp.classify_brain_mask_path(path) == bmp.SOURCE_UNKNOWN


@pytest.mark.parametrize(
    "path",
    [
        NAME,                       # bare file name — no parent directory at all
        f"  {NAME}  ",               # same, padded
        f"./{NAME}",
        f"//{NAME}",
    ],
)
def test_a_bare_file_name_is_unknown_and_never_raises(path: str) -> None:
    """A bare name carries no provenance; it must not raise IndexError."""

    assert bmp.classify_brain_mask_path(path) == bmp.SOURCE_UNKNOWN


def test_only_the_project_source_is_compliant() -> None:
    assert bmp.source_is_policy_compliant(bmp.SOURCE_PROJECT) is True
    for source in (
        bmp.SOURCE_FSL_FALLBACK,
        bmp.SOURCE_NONE,
        bmp.SOURCE_UNKNOWN,
        "something-else",
    ):
        assert bmp.source_is_policy_compliant(source) is False


# ---------------------------------------------------------------------------
# Metadata read-back
# ---------------------------------------------------------------------------


def test_explicit_project_source_is_compliant() -> None:
    prov = bmp.read_brain_mask_provenance(
        {
            "brain_mask_path": f"/proj/atlases/{NAME}",
            "n_brain_voxels": 10,
            "brain_mask_source": bmp.SOURCE_PROJECT,
        }
    )
    assert prov.source == bmp.SOURCE_PROJECT
    assert prov.policy_compliant is True
    assert prov.label == bmp.COMPLIANT_LABEL
    assert prov.explicitly_recorded is True
    assert prov.n_voxels == 10


def test_explicit_fallback_source_is_noncompliant() -> None:
    prov = bmp.read_brain_mask_provenance(
        {
            "brain_mask_path": f"/opt/fsl/data/standard/{NAME}",
            "brain_mask_source": bmp.SOURCE_FSL_FALLBACK,
        }
    )
    assert prov.policy_compliant is False
    assert prov.label == bmp.NONCOMPLIANT_LABEL


def test_fallback_path_overrides_a_claiming_source() -> None:
    """The invariant holds even for inconsistent or hand-edited metadata."""

    prov = bmp.read_brain_mask_provenance(
        {
            "brain_mask_path": f"/opt/fsl/data/standard/{NAME}",
            "brain_mask_source": bmp.SOURCE_PROJECT,
            "brain_mask_policy_compliant": True,
        }
    )
    assert prov.source == bmp.SOURCE_FSL_FALLBACK
    assert prov.policy_compliant is False
    assert prov.label == bmp.NONCOMPLIANT_LABEL


@pytest.mark.parametrize(
    "path",
    [
        None,                       # no path recorded at all
        f"/proj/masks/{NAME}",      # unprovable location
        NAME,                       # bare file name
    ],
)
def test_a_claiming_project_source_needs_a_project_path(path: str | None) -> None:
    """``project_dilated_mni`` is accepted only when the path proves it."""

    meta = {"brain_mask_source": bmp.SOURCE_PROJECT}
    if path is not None:
        meta["brain_mask_path"] = path
    prov = bmp.read_brain_mask_provenance(meta)
    assert prov.source == bmp.SOURCE_UNKNOWN
    assert prov.policy_compliant is False
    assert prov.label == bmp.NONCOMPLIANT_LABEL


def test_a_claiming_project_source_with_an_fsl_path_stays_fallback() -> None:
    prov = bmp.read_brain_mask_provenance(
        {
            "brain_mask_path": f"/opt/fsl/data/standard/{NAME}",
            "brain_mask_source": bmp.SOURCE_PROJECT,
        }
    )
    assert prov.source == bmp.SOURCE_FSL_FALLBACK
    assert prov.policy_compliant is False


def test_a_recorded_fallback_source_is_never_upgraded_by_a_project_path() -> None:
    """A contradicting pair must not resolve to the compliant source."""

    prov = bmp.read_brain_mask_provenance(
        {
            "brain_mask_path": f"/proj/atlases/{NAME}",
            "brain_mask_source": bmp.SOURCE_FSL_FALLBACK,
        }
    )
    assert prov.source == bmp.SOURCE_FSL_FALLBACK
    assert prov.policy_compliant is False


def test_a_recorded_none_source_is_never_upgraded_by_a_project_path() -> None:
    prov = bmp.read_brain_mask_provenance(
        {
            "brain_mask_path": f"/proj/atlases/{NAME}",
            "brain_mask_source": bmp.SOURCE_NONE,
        }
    )
    assert prov.source == bmp.SOURCE_NONE
    assert prov.policy_compliant is False


@pytest.mark.parametrize(
    "path,expected",
    [
        (f"/proj/atlases/{NAME}", bmp.SOURCE_PROJECT),
        (f"/opt/fsl/data/standard/{NAME}", bmp.SOURCE_FSL_FALLBACK),
        (None, bmp.SOURCE_NONE),
        (f"/proj/masks/{NAME}", bmp.SOURCE_UNKNOWN),
    ],
)
def test_legacy_metadata_without_a_source_key_is_classified_from_the_path(
    path: str | None, expected: str
) -> None:
    """Historical outputs are read back, never rewritten."""

    meta = {"brain_mask_path": path} if path is not None else {"brain_mask_path": None}
    prov = bmp.read_brain_mask_provenance(meta)
    assert prov.source == expected
    assert prov.explicitly_recorded is False
    assert prov.policy_compliant is (expected == bmp.SOURCE_PROJECT)


def test_unknown_source_value_is_not_trusted() -> None:
    prov = bmp.read_brain_mask_provenance(
        {
            "brain_mask_path": f"/proj/atlases/{NAME}",
            "brain_mask_source": "looks-fine-to-me",
        }
    )
    assert prov.explicitly_recorded is False
    # Falls back to the recorded path, which is the project mask.
    assert prov.source == bmp.SOURCE_PROJECT


def test_empty_metadata_is_noncompliant() -> None:
    for meta in (None, {}, {"brain_mask_path": None}):
        prov = bmp.read_brain_mask_provenance(meta)
        assert prov.source == bmp.SOURCE_NONE
        assert prov.policy_compliant is False
        assert prov.label == bmp.NONCOMPLIANT_LABEL


def test_non_integer_voxel_count_is_tolerated() -> None:
    prov = bmp.read_brain_mask_provenance(
        {"brain_mask_path": f"/proj/atlases/{NAME}", "n_brain_voxels": "many"}
    )
    assert prov.n_voxels is None
    assert prov.policy_compliant is True


def test_as_dict_carries_the_label() -> None:
    prov = bmp.read_brain_mask_provenance(
        {"brain_mask_path": f"/opt/fsl/data/standard/{NAME}"}
    )
    payload = prov.as_dict()
    assert payload["label"] == bmp.NONCOMPLIANT_LABEL
    assert payload["policy_compliant"] is False
    assert payload["source"] == bmp.SOURCE_FSL_FALLBACK
