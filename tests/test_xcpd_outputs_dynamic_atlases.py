"""Dynamic atlas discovery in ``neuconn_app/utils/xcpd_outputs.py``.

The discovery used to look for a hardcoded list of five atlas IDs, so any
project-local or newly registered custom atlas was invisible even when XCP-D had
written its files.  These tests build a synthetic XCP-D tree and prove that:

* every atlas ID present on disk in the requested space/stat/suffix slot is
  discovered, whatever the ID is;
* ``parcel_labels`` works for the newly discovered IDs;
* files in another space, another stat/suffix slot, or a non-TSV extension are
  ignored;
* ambiguous duplicate matches are rejected instead of silently resolved.

Run:
    python -m pytest tests/test_xcpd_outputs_dynamic_atlases.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.xcpd_outputs import (  # noqa: E402
    AmbiguousXcpdAtlasOutputError,
    KNOWN_ATLASES,
    XCPD_SPACE,
    XcpdDiscovery,
    _atlas_dict,
    discover_atlas_ids,
)

SUBJECT = "sub-001"
SESSION = "ses-01"
PIPELINE = "fc"

CUSTOM_ATLASES = {
    "Yan2023Yeo7": 400,
    "NettekovenSym32": 32,
    "Longevity442": 442,
}


def _write_timeseries(func_dir: Path, atlas: str, n_parcels: int, *, space: str = XCPD_SPACE) -> Path:
    func_dir.mkdir(parents=True, exist_ok=True)
    path = func_dir / (
        f"{SUBJECT}_{SESSION}_task-rest_space-{space}_atlas-{atlas}"
        f"_stat-mean_timeseries.tsv"
    )
    header = "\t".join(f"{atlas}_parcel_{i}" for i in range(1, n_parcels + 1))
    path.write_text(header + "\n" + "\t".join(["0.1"] * n_parcels) + "\n")
    # XCP-D also writes a JSON sidecar; it must never be mistaken for the TSV.
    path.with_suffix(".json").write_text("{}\n")
    return path


def _func_dir(root: Path, subject: str = SUBJECT, session: str = SESSION) -> Path:
    return (
        root / "derivatives" / "preprocessing" / "xcpd" / PIPELINE
        / subject / session / "func"
    )


@pytest.fixture()
def synthetic_root(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    func_dir = _func_dir(root)

    # built-in atlases the old hardcoded list knew about
    for atlas in KNOWN_ATLASES:
        _write_timeseries(func_dir, atlas, 10)

    # custom atlas IDs the old hardcoded list could never see
    for atlas, n_parcels in CUSTOM_ATLASES.items():
        _write_timeseries(func_dir, atlas, n_parcels)

    # decoys that must stay invisible
    _write_timeseries(func_dir, "OtherSpaceAtlas", 5, space="MNI152NLin2009cAsym")
    (func_dir / (
        f"{SUBJECT}_{SESSION}_task-rest_space-{XCPD_SPACE}_atlas-Yan2023Yeo7"
        f"_stat-alff_bold.tsv"
    )).write_text("a\tb\n1\t2\n")
    (func_dir / (
        f"{SUBJECT}_{SESSION}_task-rest_space-{XCPD_SPACE}_atlas-Yan2023Yeo7"
        f"_stat-mean_timeseries.tsv.gz"
    )).write_text("not a tsv\n")
    return root


def test_custom_atlas_ids_are_discovered(synthetic_root: Path) -> None:
    out = XcpdDiscovery(synthetic_root, pipeline=PIPELINE).get(SUBJECT, SESSION, PIPELINE)
    atlases = out.list_atlases()
    assert set(atlases) == set(KNOWN_ATLASES) | set(CUSTOM_ATLASES)
    assert "OtherSpaceAtlas" not in atlases


def test_parcel_labels_works_for_new_ids(synthetic_root: Path) -> None:
    out = XcpdDiscovery(synthetic_root, pipeline=PIPELINE).get(SUBJECT, SESSION, PIPELINE)
    for atlas, n_parcels in CUSTOM_ATLASES.items():
        labels = out.parcel_labels(atlas)
        assert len(labels) == n_parcels
        assert labels[0] == f"{atlas}_parcel_1"
        assert labels[-1] == f"{atlas}_parcel_{n_parcels}"


def test_parcel_labels_unknown_atlas_raises(synthetic_root: Path) -> None:
    out = XcpdDiscovery(synthetic_root, pipeline=PIPELINE).get(SUBJECT, SESSION, PIPELINE)
    with pytest.raises(KeyError):
        out.parcel_labels("NoSuchAtlas")


def test_other_slots_are_not_mixed_in(synthetic_root: Path) -> None:
    out = XcpdDiscovery(synthetic_root, pipeline=PIPELINE).get(SUBJECT, SESSION, PIPELINE)
    # the alff_bold decoy exists on disk but must not appear in mean_timeseries
    assert out.mean_timeseries["Yan2023Yeo7"].name.endswith("_stat-mean_timeseries.tsv")
    assert out.alff_parcel["Yan2023Yeo7"].name.endswith("_stat-alff_bold.tsv")
    assert set(out.alff_parcel) == {"Yan2023Yeo7"}


def test_coverage_table_lists_custom_atlases(synthetic_root: Path) -> None:
    df = XcpdDiscovery(synthetic_root, pipeline=PIPELINE).coverage_table(PIPELINE)
    present = df.loc[(SUBJECT, SESSION), "atlases_present"]
    assert set(CUSTOM_ATLASES) <= set(present)


def test_ambiguous_duplicates_are_rejected(tmp_path: Path) -> None:
    root = tmp_path / "project"
    func_dir = _func_dir(root)
    for run in ("run-01", "run-02"):
        path = func_dir / (
            f"{SUBJECT}_{SESSION}_task-rest_{run}_space-{XCPD_SPACE}"
            f"_atlas-Yan2023Yeo7_stat-mean_timeseries.tsv"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("a\tb\n1\t2\n")

    with pytest.raises(AmbiguousXcpdAtlasOutputError) as excinfo:
        XcpdDiscovery(root, pipeline=PIPELINE).get(SUBJECT, SESSION, PIPELINE)
    message = str(excinfo.value)
    assert "Yan2023Yeo7" in message
    assert "run-01" in message and "run-02" in message


def test_ambiguity_is_per_slot(tmp_path: Path) -> None:
    """A duplicate in one slot must not hide an unambiguous atlas elsewhere.

    ``XcpdDiscovery.get`` builds every slot, so an ambiguous slot makes the whole
    subject discovery fail loudly; the unambiguous slot itself stays correct.
    """
    root = tmp_path / "project"
    func_dir = _func_dir(root)
    func_dir.mkdir(parents=True, exist_ok=True)
    (func_dir / (
        f"{SUBJECT}_{SESSION}_task-rest_space-{XCPD_SPACE}_atlas-Gordon_stat-mean_timeseries.tsv"
    )).write_text("a\tb\n1\t2\n")
    for run in ("run-01", "run-02"):
        (func_dir / (
            f"{SUBJECT}_{SESSION}_task-rest_{run}_space-{XCPD_SPACE}"
            f"_atlas-Tian_stat-alff_bold.tsv"
        )).write_text("a\tb\n1\t2\n")

    assert list(_atlas_dict(func_dir, "mean", "timeseries")) == ["Gordon"]
    with pytest.raises(AmbiguousXcpdAtlasOutputError):
        _atlas_dict(func_dir, "alff", "bold")
    with pytest.raises(AmbiguousXcpdAtlasOutputError):
        XcpdDiscovery(root, pipeline=PIPELINE).get(SUBJECT, SESSION, PIPELINE)


def test_atlas_dict_on_missing_directory(tmp_path: Path) -> None:
    assert _atlas_dict(tmp_path / "nope", "mean", "timeseries") == {}


def test_atlas_id_with_underscore_is_not_dropped(tmp_path: Path) -> None:
    """An unusual ID must be reported rather than silently skipped."""
    func_dir = tmp_path / "func"
    func_dir.mkdir()
    (func_dir / (
        f"{SUBJECT}_{SESSION}_task-rest_space-{XCPD_SPACE}_atlas-weird_id"
        f"_stat-mean_timeseries.tsv"
    )).write_text("a\tb\n1\t2\n")
    found = _atlas_dict(func_dir, "mean", "timeseries")
    assert list(found) == ["weird_id"]


def test_missing_session_returns_empty(synthetic_root: Path) -> None:
    out = XcpdDiscovery(synthetic_root, pipeline=PIPELINE).get("sub-999", "ses-99", PIPELINE)
    assert out.list_atlases() == []
    assert out.mean_timeseries == {}


# ---------------------------------------------------------------------------
# discover_atlas_ids
# ---------------------------------------------------------------------------

def test_discover_atlas_ids_is_the_union_over_subjects(tmp_path: Path) -> None:
    root = tmp_path / "project"
    first = _func_dir(root, "sub-001", "ses-01")
    _write_timeseries(first, "4S256Parcels", 10)
    _write_timeseries(first, "Yan2023Yeo7", 400)
    second = _func_dir(root, "sub-002", "ses-01")
    _write_timeseries(second, "NettekovenSym32", 32)

    assert discover_atlas_ids(root, PIPELINE) == [
        "4S256Parcels", "NettekovenSym32", "Yan2023Yeo7",
    ]


def test_discover_atlas_ids_is_empty_without_outputs(tmp_path: Path) -> None:
    """No outputs means no IDs - never a hardcoded fallback list."""
    assert discover_atlas_ids(tmp_path / "empty", PIPELINE) == []


def test_discover_atlas_ids_never_returns_the_legacy_list(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_timeseries(_func_dir(root), "OnlyThisOne", 4)
    found = discover_atlas_ids(root, PIPELINE)
    assert found == ["OnlyThisOne"]
    assert set(KNOWN_ATLASES) & set(found) == set()


def test_discover_atlas_ids_stays_fail_loud_on_ambiguity(tmp_path: Path) -> None:
    root = tmp_path / "project"
    func_dir = _func_dir(root)
    for run in ("run-01", "run-02"):
        path = func_dir / (
            f"{SUBJECT}_{SESSION}_task-rest_{run}_space-{XCPD_SPACE}"
            f"_atlas-Tian_stat-mean_timeseries.tsv"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("a\tb\n1\t2\n")

    with pytest.raises(AmbiguousXcpdAtlasOutputError):
        discover_atlas_ids(root, PIPELINE)
