"""Canonical project-scoped SessionKey tests."""

from __future__ import annotations

import pytest

from utils.session_keys import SessionKey


def test_session_key_is_immutable_hashable_and_project_scoped():
    longevity = SessionKey("longevity", "sub-902", "ses-01")
    loneliness = SessionKey("loneliness", "sub-902", "ses-01")
    assert longevity != loneliness
    assert longevity.pair == loneliness.pair == ("sub-902", "ses-01")
    assert len({longevity, loneliness}) == 2
    assert longevity.as_tuple() == ("longevity", "sub-902", "ses-01")
    assert str(longevity) == "longevity/sub-902/ses-01"
    assert SessionKey.from_pair("longevity", longevity.pair) == longevity
    with pytest.raises((AttributeError, TypeError)):
        longevity.subject = "sub-903"


def test_session_key_rejects_empty_and_path_like_components():
    with pytest.raises(ValueError, match="must not be empty"):
        SessionKey("longevity", "", "ses-01")
    with pytest.raises(ValueError, match="path separator"):
        SessionKey("longevity", "sub-902/other", "ses-01")
    with pytest.raises(ValueError, match="path separator"):
        SessionKey("longevity", "sub-902", "ses-01\\other")


def test_session_key_trims_but_does_not_rewrite_legacy_labels():
    key = SessionKey(" longevity ", " sub-933 dicom ", " ses-01 ")
    assert key.project_id == "longevity"
    assert key.subject == "sub-933 dicom"
    assert key.session == "ses-01"
