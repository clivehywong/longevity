"""Privacy-safe longitudinal identity history tests."""

from __future__ import annotations

import json

from utils.identity_history import (
    compare_with_history,
    hash_birth_date,
    hash_patient_name,
    record_committed_identity,
    series_identity_facts,
)


def _facts(name="SYNTHPATIENT ZETA", birth="19580715", identity="id-a"):
    return {
        "identity_hash": [identity],
        "patient_name_hash": [hash_patient_name(name)] if name else [],
        "birth_date_hash": [hash_birth_date(birth)] if birth else [],
    }


def test_name_spelling_change_is_warning_not_raw_identifier():
    history = {"sessions": {"ses-01": _facts()}}
    result = compare_with_history(_facts(name="SYNTHPATIENT-ZETA"), history, "ses-02")
    # Punctuation normalization should not create a false mismatch.
    assert result["status"] == "pass"

    result = compare_with_history(_facts(name="SYNTHPATIENT ETA"), history, "ses-02")
    assert result["status"] == "warn"
    assert result["issues"][0]["code"] == "identity_name_mismatch"
    assert "SYNTHPATIENT" not in json.dumps(result)


def test_birth_date_change_fails():
    history = {"sessions": {"ses-01": _facts()}}
    result = compare_with_history(_facts(birth="19580716"), history, "ses-02")
    assert result["status"] == "fail"
    codes = {issue["code"] for issue in result["issues"]}
    assert "identity_birth_date_mismatch" in codes


def test_legacy_identity_hash_is_not_compared_as_modern():
    history = {"sessions": {"ses-01": {"identity_hash": ["legacy-name-hash"]}}}
    facts = {
        "identity_hash": ["modern-hash"],
        "identity_hash_version": ["2"],
        "patient_name_hash": [],
        "birth_date_hash": [],
    }
    result = compare_with_history(facts, history, "ses-02")
    assert result["status"] == "not_checked"
    assert result["issues"] == []


def test_missing_history_is_not_checked_not_pass():
    result = compare_with_history(_facts(), {"sessions": {}}, "ses-01")
    assert result["status"] == "not_checked"
    assert result["issues"] == []


def test_commit_history_round_trip(tmp_path):
    path = tmp_path / "sub-902_sessions.json"
    record_committed_identity(path, "sub-902", "ses-01", _facts())
    result = compare_with_history(
        _facts(),
        json.loads(path.read_text(encoding="utf-8")),
        "ses-02",
    )
    assert result["status"] == "pass"
    assert result["reference_sessions"] == ["ses-01"]


def test_series_facts_keep_name_for_authorized_verification():
    facts = series_identity_facts(
        [
            {
                "identity_hash": "id-a",
                "patient_name_hash": hash_patient_name("A B"),
                "birth_date_hash": hash_birth_date("19500101"),
                "patient_name": "A B",
            }
        ]
    )
    assert facts["identity_hash"] == ["id-a"]
    assert facts["patient_name"] == ["A B"]
    assert "19500101" not in json.dumps(facts)
