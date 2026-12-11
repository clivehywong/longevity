"""Protocol finding-to-series focus tests."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _review_module():
    path = Path(__file__).resolve().parents[2] / "neuconn_app" / "pages_ingest" / "02_review_commit.py"
    spec = importlib.util.spec_from_file_location("review_protocol_focus_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_protocol_focus_matches_mapping_and_description():
    module = _review_module()
    entry = {
        "description": "t1_mprage_sag_p4_0.9iso",
        "mapping": {"target_path": "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w"},
    }
    assert module._matches_protocol_focus(entry, "T1w")
    assert module._matches_protocol_focus(entry, "t1w")
    assert not module._matches_protocol_focus(entry, "T2w")
    assert not module._matches_protocol_focus(entry, "")
