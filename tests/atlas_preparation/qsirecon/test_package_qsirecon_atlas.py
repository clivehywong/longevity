"""Hermetic tests for the generic QSIRecon BIDS-Atlas packaging tool.

Every test builds synthetic NIfTI volumes in ``tmp_path`` and runs the real
script against them.  Nothing outside ``tmp_path`` is read or written, no
subject data is used, and no external program is started: the tests that reach
the cross-template path stop at the refusal, and the one that would need ANTs
asserts that ANTs is *not* invoked when it is not explicitly requested.

The oblique-grid constants below were produced by ITK itself: a displacement
field on a deliberately oblique grid was resampled by
``antsApplyTransforms -o DisplacementField[collapsed.h5]``, and the fixed
parameters ITK wrote were read back.  They pin the LPS->RAS conversion of the
direction cosines (``D_ras = F @ D_lps``) and prove that the point-to-point
double flip (``F @ M @ F``) is *not* correct for direction cosines.

Run:
    python -m pytest tests/atlas_preparation/qsirecon/ -q
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SCRIPT = ROOT / "script" / "atlas_preparation" / "package_qsirecon_atlas.py"

pytestmark = pytest.mark.requires_nifti


def load_module():
    spec = importlib.util.spec_from_file_location("package_qsirecon_atlas", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


MODULE = load_module()

REF_SHAPE = (8, 9, 10)
REF_AFFINE = np.array([[1.0, 0.0, 0.0, -4.0],
                       [0.0, 1.0, 0.0, -5.0],
                       [0.0, 0.0, 1.0, -6.0],
                       [0.0, 0.0, 0.0, 1.0]])

SRC_SHAPE = (8, 9, 10)
SRC_AFFINE = np.array([[1.0, 0.0, 0.0, -4.0],
                       [0.0, 1.0, 0.0, -5.0],
                       [0.0, 0.0, 1.0, -6.0],
                       [0.0, 0.0, 0.0, 1.0]])

# a second, different grid in the same template space (2 mm, shifted origin)
ALT_SHAPE = (5, 5, 6)
ALT_AFFINE = np.array([[2.0, 0.0, 0.0, -4.0],
                       [0.0, 2.0, 0.0, -5.0],
                       [0.0, 0.0, 2.0, -6.0],
                       [0.0, 0.0, 0.0, 1.0]])

# --- oblique regression constants written by ITK itself ----------------------
OBLIQUE_SHAPE = (12, 13, 14)
OBLIQUE_AFFINE = np.array([
    [1.299038105676658, -0.9396926207859083, 0.4275251791570858, 10.0],
    [0.7499999999999999, 1.6275953626987476, -0.7404953318150597, -20.0],
    [0.0, 0.6840402866513374, 2.3492315519647713, 30.0],
    [0.0, 0.0, 0.0, 1.0],
])
# [size(3), origin(3), spacing(3), direction(9)] exactly as ITK wrote them
OBLIQUE_FIXED_PARAMS = np.array([
    12.0, 13.0, 14.0,
    -10.0, 20.0, 30.0,
    1.5, 2.0, 2.5,
    -0.8660253949314785, 0.4698463179395005, -0.17101008152523994,
    -0.5000000153337767, -0.8137976695364079, 0.29619813749245727,
    0.0, 0.34202016106628175, 0.9396926174886818,
])
LPS_TO_RAS = np.diag([-1.0, -1.0, 1.0])

LICENSE = "CC BY 4.0 (test fixture)"
CITATION = "Test et al. 2026, Journal of Fixtures"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_volume(path: Path, data: np.ndarray, affine: np.ndarray,
                 qform_code: int = 2, sform_code: int = 2) -> Path:
    """Write a synthetic volume.

    The default xform codes are ``2`` (``aligned_anat``): since 1.0.1 the tool
    refuses to write an output whose xform code is outside ``{1, 2, 3}``, so the
    fixtures must not default to ``4`` (``MNI_152``).  The refusal itself is
    covered by ``test_output_xform_code_outside_1_2_3_is_refused``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    img = nib.Nifti1Image(data, affine)
    img.set_sform(affine, code=sform_code)
    img.set_qform(affine, code=qform_code)
    nib.save(img, str(path))
    return path


def make_source(path: Path, shape=SRC_SHAPE, affine=SRC_AFFINE) -> Path:
    data = np.zeros(shape, dtype=np.uint8)
    data[1:4, 1:4, 1:4] = 1
    data[4:7, 1:4, 1:4] = 2
    data[1:4, 4:7, 1:4] = 3
    return write_volume(path, data, affine)


def make_reference(path: Path, shape=REF_SHAPE, affine=REF_AFFINE) -> Path:
    data = np.zeros(shape, dtype=np.uint16)
    return write_volume(path, data, affine)


def write_labels_tsv(path: Path, rows: list[tuple[int, str]]) -> Path:
    lines = ["index\tlabel"] + [f"{i}\t{name}" for i, name in rows]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def meta_args() -> list[str]:
    return ["--license", LICENSE, "--citation", CITATION]


def base_args(tmp_path: Path, **overrides) -> list[str]:
    src = make_source(tmp_path / "src" / "atlas-src_space-MNI152NLin6Asym_dseg.nii")
    ref = make_reference(tmp_path / "ref" / "ref_space-MNI152NLin2009cAsym_res-01_dseg.nii.gz")
    labels = write_labels_tsv(tmp_path / "labels" / "labels.tsv",
                              [(1, "one"), (2, "two"), (3, "three")])
    args = {
        "--atlas-id": "TestAtlas",
        "--source": str(src),
        "--labels": str(labels),
        "--reference": str(ref),
        "--output-root": str(tmp_path / "out"),
        "--source-space": "MNI152NLin6Asym",
        "--reference-space": "MNI152NLin6Asym",
        "--reference-res": "01",
    }
    args.update({k: str(v) for k, v in overrides.items()})
    argv: list[str] = []
    for key, value in args.items():
        argv.extend([key, value])
    return argv + meta_args()


def run(argv: list[str], capsys) -> tuple[int, str]:
    code = MODULE.main(argv)
    captured = capsys.readouterr()
    return code, captured.err


def read_tsv(path: Path) -> tuple[list[str], list[list[str]]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    header = lines[0].split("\t")
    rows = [ln.split("\t") for ln in lines[1:]]
    return header, rows


# --------------------------------------------------------------------------- tests
def test_same_grid_identity_package(tmp_path: Path, capsys) -> None:
    code, err = run(base_args(tmp_path), capsys)
    assert code == 0, err

    out_root = tmp_path / "out"
    atlas_dir = out_root / "atlas-TestAtlas"
    assert atlas_dir.is_dir()

    desc = json.loads((out_root / "dataset_description.json").read_text())
    assert desc["DatasetType"] == "atlas"
    # one root may hold several atlases with different licences, so the root
    # file must not claim a single licence
    assert "License" not in desc

    dseg = atlas_dir / "atlas-TestAtlas_space-MNI152NLin6Asym_res-01_dseg.nii.gz"
    tsv = atlas_dir / "atlas-TestAtlas_space-MNI152NLin6Asym_res-01_dseg.tsv"
    sidecar = atlas_dir / "atlas-TestAtlas_space-MNI152NLin6Asym_res-01_dseg.json"
    manifest_path = atlas_dir / "packaging_manifest.json"
    assert dseg.is_file() and tsv.is_file() and sidecar.is_file() and manifest_path.is_file()

    out_img = nib.load(str(dseg))
    assert np.dtype(out_img.get_data_dtype()).kind in "iu"
    assert list(out_img.shape[:3]) == list(REF_SHAPE)
    assert np.allclose(out_img.affine, REF_AFFINE, atol=1e-5)
    assert nib.aff2axcodes(out_img.affine) == nib.aff2axcodes(REF_AFFINE)
    assert int(out_img.header["qform_code"]) == int(out_img.header["sform_code"]) > 0

    src_data = np.asanyarray(nib.load(str(tmp_path / "src" /
                                           "atlas-src_space-MNI152NLin6Asym_dseg.nii")).dataobj)
    out_data = np.asanyarray(out_img.dataobj)
    assert np.array_equal(src_data.astype(np.int64), out_data.astype(np.int64))

    header, rows = read_tsv(tsv)
    assert "index" in header and "label" in header
    assert [(int(r[header.index("index")]), r[header.index("label")]) for r in rows] == \
        [(1, "one"), (2, "two"), (3, "three")]

    manifest = json.loads(manifest_path.read_text())
    assert manifest["method"]["resolved"] == "identity"
    assert manifest["claims"]["qsirecon_execution_validated"] is False
    assert manifest["validation"]["all_pass"] is True
    assert manifest["metadata"]["license"] == LICENSE
    assert manifest["metadata"]["citation"] == CITATION


def test_cross_template_without_transform_is_refused(tmp_path: Path, capsys) -> None:
    argv = base_args(tmp_path)
    # keep the source in NLin6 and move the reference to 2009c
    argv[argv.index("--reference-space") + 1] = "MNI152NLin2009cAsym"
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "nonlinear --transform" in err
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"


def test_cross_template_with_affine_only_transform_is_refused(tmp_path: Path, capsys) -> None:
    affine_xfm = tmp_path / "xfm.mat"
    affine_xfm.write_text("affine only\n", encoding="utf-8")
    argv = base_args(tmp_path)
    argv[argv.index("--reference-space") + 1] = "MNI152NLin2009cAsym"
    argv += ["--transform", str(affine_xfm)]
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "affine-only" in err
    assert not (tmp_path / "out").exists()


def test_cross_template_without_ants_is_refused(tmp_path: Path, capsys) -> None:
    """A nonlinear transform that cannot be verified must not silently downgrade."""
    fake = tmp_path / "not-a-transform.h5"
    fake.write_text("not an ITK file\n", encoding="utf-8")
    argv = base_args(tmp_path)
    argv[argv.index("--reference-space") + 1] = "MNI152NLin2009cAsym"
    argv += ["--transform", str(fake),
             "--ants-apply-transforms", str(tmp_path / "missing-antsApplyTransforms")]
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert not (tmp_path / "out").exists()


def test_nearest_label_behaviour(tmp_path: Path, capsys) -> None:
    """Same space, different grid: labels stay discrete source labels."""
    src = make_source(tmp_path / "src" / "atlas-src_space-MNI152NLin6Asym_dseg.nii")
    ref = make_reference(tmp_path / "ref" / "ref_space-MNI152NLin6Asym_res-02_dseg.nii.gz",
                         shape=ALT_SHAPE, affine=ALT_AFFINE)
    labels = write_labels_tsv(tmp_path / "labels.tsv", [(1, "one"), (2, "two"), (3, "three")])
    argv = [
        "--atlas-id", "Nearest",
        "--source", str(src),
        "--labels", str(labels),
        "--reference", str(ref),
        "--output-root", str(tmp_path / "out"),
        "--source-space", "MNI152NLin6Asym",
        "--reference-space", "MNI152NLin6Asym",
        "--reference-res", "02",
    ] + meta_args()
    code, err = run(argv, capsys)
    assert code == 0, err

    dseg = next((tmp_path / "out" / "atlas-Nearest").glob("*_dseg.nii.gz"))
    img = nib.load(str(dseg))
    values = np.asanyarray(img.dataobj)
    assert np.dtype(img.get_data_dtype()).kind in "iu"
    assert np.all(np.equal(np.mod(values.astype(np.float64), 1), 0))
    # no interpolated intermediate label may appear
    assert set(np.unique(values)) <= {0, 1, 2, 3}

    manifest = json.loads((tmp_path / "out" / "atlas-Nearest" /
                           "packaging_manifest.json").read_text())
    assert manifest["method"]["resolved"] == "world-affine-nearest"
    assert manifest["validation"]["all_pass"] is True


def test_empty_label_is_refused_then_allowed_explicitly(tmp_path: Path, capsys) -> None:
    src = make_source(tmp_path / "src" / "atlas-src_space-MNI152NLin6Asym_dseg.nii")
    ref = make_reference(tmp_path / "ref" / "ref_space-MNI152NLin6Asym_res-01_dseg.nii.gz")
    labels = write_labels_tsv(tmp_path / "labels.tsv",
                              [(1, "one"), (2, "two"), (3, "three"), (4, "absent")])
    argv = [
        "--atlas-id", "Empty",
        "--source", str(src),
        "--labels", str(labels),
        "--reference", str(ref),
        "--output-root", str(tmp_path / "out"),
        "--source-space", "MNI152NLin6Asym",
        "--reference-space", "MNI152NLin6Asym",
        "--reference-res", "01",
    ] + meta_args()
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "empty" in err.lower()
    assert not (tmp_path / "out").exists()

    code, err = run(argv + ["--allow-empty-labels"], capsys)
    assert code == 0, err
    tsv = next((tmp_path / "out" / "atlas-Empty").glob("*_dseg.tsv"))
    header, rows = read_tsv(tsv)
    counts = {int(r[header.index("index")]): int(r[header.index("voxel_count")]) for r in rows}
    assert counts[4] == 0
    manifest = json.loads((tmp_path / "out" / "atlas-Empty" /
                           "packaging_manifest.json").read_text())
    assert manifest["validation"]["empty_labels"] == [4]
    assert manifest["allow_empty_labels"] is True


def test_undeclared_volume_label_is_refused(tmp_path: Path, capsys) -> None:
    src = make_source(tmp_path / "src" / "atlas-src_space-MNI152NLin6Asym_dseg.nii")
    ref = make_reference(tmp_path / "ref" / "ref_space-MNI152NLin6Asym_res-01_dseg.nii.gz")
    labels = write_labels_tsv(tmp_path / "labels.tsv", [(1, "one"), (2, "two")])
    argv = [
        "--atlas-id", "Undeclared",
        "--source", str(src),
        "--labels", str(labels),
        "--reference", str(ref),
        "--output-root", str(tmp_path / "out"),
        "--source-space", "MNI152NLin6Asym",
        "--reference-space", "MNI152NLin6Asym",
        "--reference-res", "01",
    ] + meta_args()
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "declared" in err.lower()
    assert not (tmp_path / "out").exists()


def test_metadata_tsv_and_hashes_are_consistent(tmp_path: Path, capsys) -> None:
    code, err = run(base_args(tmp_path), capsys)
    assert code == 0, err

    atlas_dir = tmp_path / "out" / "atlas-TestAtlas"
    manifest = json.loads((atlas_dir / "packaging_manifest.json").read_text())

    for record in manifest["outputs"]:
        # pack-internal paths are relative to the atlas directory that holds the
        # manifest (1.0.3), so they keep resolving after the pack is copied
        path = atlas_dir / record["path"]
        assert path.is_file(), path
        assert sha256(path) == record["sha256"]
        assert path.stat().st_size == record["size_bytes"]

    assert manifest["source"]["sha256"] == sha256(Path(manifest["source"]["path"]))
    assert manifest["reference"]["sha256"] == sha256(Path(manifest["reference"]["path"]))
    assert manifest["labels_input"]["sha256"] == sha256(Path(manifest["labels_input"]["path"]))

    ds = manifest["dataset_description"]
    assert ds["path"] == "../dataset_description.json"
    assert sha256(atlas_dir / ds["path"]) == ds["sha256"]

    sidecar = json.loads(next(atlas_dir.glob("*_dseg.json")).read_text())
    assert sidecar["Space"] == "MNI152NLin6Asym"
    assert sidecar["Resolution"] == "01"
    assert sidecar["LabelMap"].endswith(".tsv")
    assert sidecar["BackgroundValue"] == 0
    assert sidecar["License"] == LICENSE
    assert CITATION in sidecar["ReferencesAndLinks"]

    header, rows = read_tsv(next(atlas_dir.glob("*_dseg.tsv")))
    assert header[:2] == ["index", "label"]
    assert all(r[header.index("label")] for r in rows)

    checks = {c["check"]: c["pass"] for c in manifest["validation"]["checks"]}
    assert all(checks.values()), checks


def test_inputs_are_not_mutated(tmp_path: Path, capsys) -> None:
    argv = base_args(tmp_path)
    watched = [Path(argv[argv.index(flag) + 1]) for flag in ("--source", "--labels", "--reference")]
    before = {p: sha256(p) for p in watched}
    before_dirs = {p.parent: sorted(x.name for x in p.parent.iterdir()) for p in watched}

    code, err = run(argv, capsys)
    assert code == 0, err

    for path in watched:
        assert sha256(path) == before[path], f"{path} was modified"
        assert sorted(x.name for x in path.parent.iterdir()) == before_dirs[path.parent], \
            f"a file was created next to the input {path}"


def test_no_external_process_is_started(tmp_path: Path, capsys, monkeypatch) -> None:
    """Same-space packaging must not shell out to anything."""
    import subprocess

    def explode(*args, **kwargs):  # pragma: no cover - the point of the test
        raise AssertionError("an external process was started")

    monkeypatch.setattr(subprocess, "run", explode)
    monkeypatch.setattr(MODULE.subprocess, "run", explode)

    code, err = run(base_args(tmp_path), capsys)
    assert code == 0, err


def test_ambiguous_space_token_is_refused(tmp_path: Path, capsys) -> None:
    src = make_source(tmp_path / "src" / "atl-src_space-MNI_dseg.nii")
    ref = make_reference(tmp_path / "ref" / "ref_space-MNI152NLin6Asym_res-01_dseg.nii.gz")
    labels = write_labels_tsv(tmp_path / "labels.tsv", [(1, "one"), (2, "two"), (3, "three")])
    argv = [
        "--atlas-id", "Ambiguous",
        "--source", str(src),
        "--labels", str(labels),
        "--reference", str(ref),
        "--output-root", str(tmp_path / "out"),
        "--reference-space", "MNI152NLin6Asym",
        "--reference-res", "01",
    ] + meta_args()
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "MNI" in err
    assert not (tmp_path / "out").exists()


def test_contradicting_method_is_refused(tmp_path: Path, capsys) -> None:
    argv = base_args(tmp_path) + ["--method", "ants-nearest-neighbor"]
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "contradicts" in err
    assert not (tmp_path / "out").exists()


def test_existing_output_is_not_overwritten_silently(tmp_path: Path, capsys) -> None:
    argv = base_args(tmp_path)
    assert run(argv, capsys)[0] == 0
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "--overwrite" in err
    code, err = run(argv + ["--overwrite"], capsys)
    assert code == 0, err


def test_qsirecon_execution_is_never_claimed(tmp_path: Path, capsys) -> None:
    code, err = run(base_args(tmp_path), capsys)
    assert code == 0, err
    manifest = json.loads((tmp_path / "out" / "atlas-TestAtlas" /
                           "packaging_manifest.json").read_text())
    assert manifest["claims"]["qsirecon_execution_validated"] is False
    assert manifest["claims"]["qsirecon_output_inspected"] is False
    text = json.dumps(manifest)
    assert "qsirecon was not run" in text.lower()


# --------------------------------------------------------------------------- transforms
try:  # h5py is declared in neuconn_app/requirements.txt; a missing import must fail loudly
    import h5py
except ImportError as exc:  # pragma: no cover - CI installs h5py
    raise RuntimeError(
        "h5py is required by the ITK-transform regression tests and is declared in "
        "neuconn_app/requirements.txt; these tests must never skip silently"
    ) from exc


def _write_itk_h5(path: Path, transform_type: str, fixed_params: np.ndarray | None,
                  parameters: np.ndarray) -> Path:
    return _write_itk_composite_h5(
        path, [(transform_type, fixed_params, parameters)])


def _write_itk_composite_h5(path: Path,
                            entries: list[tuple[str, np.ndarray | None, np.ndarray]]) -> Path:
    """Write an ITK HDF5 transform with one TransformGroup entry per tuple."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(path, "w") as fh:
        group = fh.create_group("TransformGroup")
        for pos, (transform_type, fixed_params, parameters) in enumerate(entries):
            entry = group.create_group(str(pos))
            entry.create_dataset("TransformType", data=np.array([transform_type.encode()]))
            if fixed_params is not None:
                entry.create_dataset("TransformFixedParameters", data=np.asarray(fixed_params))
            entry.create_dataset("TransformParameters", data=np.asarray(parameters))
    return path


def _fixed_params_for(size, origin_lps, spacing=(1.0, 1.0, 1.0),
                      direction=(-1.0, 0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0, 1.0)) -> np.ndarray:
    return np.concatenate([np.asarray(size, dtype=float),
                           np.asarray(origin_lps, dtype=float),
                           np.asarray(spacing, dtype=float),
                           np.asarray(direction, dtype=float)])


def test_nonlinear_transform_on_the_wrong_grid_is_refused(tmp_path: Path, capsys) -> None:
    """A displacement field that is not defined on the reference grid is refused."""
    ref_shape = (8, 9, 10)
    # ITK LPS origin (4, 5, 6) -> RAS (-4, -5, 6); deliberately NOT the reference origin
    xfm = _write_itk_h5(
        tmp_path / "xfm.h5",
        "DisplacementFieldTransform_double_3_3",
        _fixed_params_for(ref_shape, (4.0, 5.0, 6.0)),
        np.zeros(3 * ref_shape[0] * ref_shape[1] * ref_shape[2]),
    )
    argv = base_args(tmp_path)
    argv[argv.index("--reference-space") + 1] = "MNI152NLin2009cAsym"
    argv += ["--transform", str(xfm)]
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "reference grid" in err
    assert not (tmp_path / "out").exists()


def test_affine_only_h5_transform_is_refused(tmp_path: Path, capsys) -> None:
    xfm = _write_itk_h5(
        tmp_path / "affine.h5",
        "AffineTransform_double_3_3",
        np.array([0.0, 0.0, 0.0]),
        np.eye(3).ravel().tolist() + [0.0, 0.0, 0.0],
    )
    argv = base_args(tmp_path)
    argv[argv.index("--reference-space") + 1] = "MNI152NLin2009cAsym"
    argv += ["--transform", str(xfm)]
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "nonlinear" in err.lower()
    assert not (tmp_path / "out").exists()


def test_oblique_itk_direction_uses_single_flip(tmp_path: Path) -> None:
    """Regression: ITK direction cosines convert with ``F @ D``, not ``F @ D @ F``.

    ``OBLIQUE_FIXED_PARAMS`` were written by ITK for a warp on the oblique grid
    ``OBLIQUE_AFFINE``, so the conversion must reproduce that grid exactly.
    """
    grid = MODULE._itk_grid_from_fixed_params(OBLIQUE_FIXED_PARAMS)
    true_dir = OBLIQUE_AFFINE[:3, :3] / np.array([1.5, 2.0, 2.5])
    assert np.allclose(np.asarray(grid["direction_ras"]), true_dir, atol=1e-6)
    assert np.allclose(np.asarray(grid["origin_ras"]), OBLIQUE_AFFINE[:3, 3], atol=1e-6)
    assert grid["size"] == list(OBLIQUE_SHAPE)
    assert np.allclose(grid["spacing"], [1.5, 2.0, 2.5], atol=1e-6)

    # the double flip would give a different (mirrored) direction
    wrong = LPS_TO_RAS @ OBLIQUE_FIXED_PARAMS[9:18].reshape(3, 3) @ LPS_TO_RAS
    assert not np.allclose(wrong, true_dir, atol=1e-6)


def test_oblique_transform_on_matching_reference_is_accepted(tmp_path: Path) -> None:
    xfm = _write_itk_h5(
        tmp_path / "oblique.h5",
        "DisplacementFieldTransform_double_3_3",
        OBLIQUE_FIXED_PARAMS,
        np.zeros(3 * OBLIQUE_SHAPE[0] * OBLIQUE_SHAPE[1] * OBLIQUE_SHAPE[2]),
    )
    ref = write_volume(tmp_path / "ref" / "oblique_ref.nii.gz",
                       np.zeros(OBLIQUE_SHAPE, dtype=np.uint16), OBLIQUE_AFFINE)
    record = MODULE.inspect_transform(xfm, nib.load(str(ref)))
    assert record["nonlinear"] is True
    assert record["target_grid_matches_reference"] is True


def test_oblique_transform_under_the_double_flip_convention_is_refused(tmp_path: Path) -> None:
    """A reference built as if ``F @ D @ F`` were correct must not be accepted."""
    xfm = _write_itk_h5(
        tmp_path / "oblique.h5",
        "DisplacementFieldTransform_double_3_3",
        OBLIQUE_FIXED_PARAMS,
        np.zeros(3 * OBLIQUE_SHAPE[0] * OBLIQUE_SHAPE[1] * OBLIQUE_SHAPE[2]),
    )
    wrong_dir = (LPS_TO_RAS @ OBLIQUE_FIXED_PARAMS[9:18].reshape(3, 3) @ LPS_TO_RAS)
    wrong_affine = np.eye(4)
    wrong_affine[:3, :3] = wrong_dir @ np.diag([1.5, 2.0, 2.5])
    wrong_affine[:3, 3] = OBLIQUE_AFFINE[:3, 3]
    ref = write_volume(tmp_path / "ref" / "wrong_ref.nii.gz",
                       np.zeros(OBLIQUE_SHAPE, dtype=np.uint16), wrong_affine)
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.inspect_transform(xfm, nib.load(str(ref)))
    assert "reference grid" in str(excinfo.value)


def test_affine_component_conversion_uses_double_flip() -> None:
    """An ITK affine is a point-to-point map, so ``F @ M @ F`` is correct there."""
    matrix_lps = np.array([[0.98, 0.01, 0.02],
                           [-0.01, 0.99, 0.01],
                           [-0.02, -0.01, 0.97]])
    translation_lps = np.array([0.5, -0.25, 0.125])
    centre_lps = np.array([1.0, 2.0, 3.0])
    params = np.concatenate([matrix_lps.ravel(), translation_lps])
    out = MODULE._itk_affine_to_ras(params, centre_lps)

    assert np.allclose(np.asarray(out["matrix_ras"]),
                       LPS_TO_RAS @ matrix_lps @ LPS_TO_RAS, atol=1e-12)
    # verify the RAS point map against the ITK definition on a sample point
    x_ras = np.array([3.0, -4.0, 5.0])
    x_lps = LPS_TO_RAS @ x_ras
    y_lps = matrix_lps @ (x_lps - centre_lps) + centre_lps + translation_lps
    y_ras_expected = LPS_TO_RAS @ y_lps
    y_ras_actual = np.asarray(out["matrix_ras"]) @ x_ras + np.asarray(out["offset_ras"])
    assert np.allclose(y_ras_actual, y_ras_expected, atol=1e-9)


# --------------------------------------------------------------------------- label tables
def test_known_lut_name_column_is_recognised(tmp_path: Path, capsys) -> None:
    src = make_source(tmp_path / "src" / "atlas-src_space-MNI152NLin6Asym_dseg.nii")
    ref = make_reference(tmp_path / "ref" / "ref_space-MNI152NLin6Asym_res-01_dseg.nii.gz")
    labels = tmp_path / "labels" / "lut.tsv"
    labels.parent.mkdir(parents=True, exist_ok=True)
    labels.write_text(
        "index\tlut_name\tlut_hex\n"
        "1\tone\t#ffffff\n2\ttwo\t#000000\n3\tthree\t#ff0000\n",
        encoding="utf-8")
    argv = [
        "--atlas-id", "LutName",
        "--source", str(src),
        "--labels", str(labels),
        "--reference", str(ref),
        "--output-root", str(tmp_path / "out"),
        "--source-space", "MNI152NLin6Asym",
        "--reference-space", "MNI152NLin6Asym",
        "--reference-res", "01",
    ] + meta_args()
    code, err = run(argv, capsys)
    assert code == 0, err
    manifest = json.loads((tmp_path / "out" / "atlas-LutName" /
                           "packaging_manifest.json").read_text())
    assert manifest["labels_input"]["format"] == "header-table"
    assert manifest["labels_input"]["label_column"] == "lut_name"


def test_unknown_label_column_is_refused(tmp_path: Path) -> None:
    labels = tmp_path / "labels" / "weird.tsv"
    labels.parent.mkdir(parents=True, exist_ok=True)
    labels.write_text("index\tparcel_title\n1\tone\n", encoding="utf-8")
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.parse_labels(labels)
    assert "recognised label column" in str(excinfo.value)


def test_header_without_index_column_is_refused(tmp_path: Path) -> None:
    labels = tmp_path / "labels" / "noid.tsv"
    labels.parent.mkdir(parents=True, exist_ok=True)
    labels.write_text("label\tname\none\ta\n", encoding="utf-8")
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.parse_labels(labels)
    assert "index" in str(excinfo.value)


def test_mixed_row_formats_are_refused(tmp_path: Path) -> None:
    labels = tmp_path / "labels" / "mixed.txt"
    labels.parent.mkdir(parents=True, exist_ok=True)
    labels.write_text(
        "1 0.1 0.2 0.3 One\n"
        "2 Two\n",
        encoding="utf-8")
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.parse_labels(labels)
    assert "mixes row formats" in str(excinfo.value)


def test_uniform_lut_rows_are_accepted(tmp_path: Path) -> None:
    labels = tmp_path / "labels" / "lut.txt"
    labels.parent.mkdir(parents=True, exist_ok=True)
    labels.write_text(
        "0 1.0 1.0 1.0 background\n"
        "1 0.5 0.3 0.6 M1L\n"
        "2 0.6 0.2 0.8 M2L\n",
        encoding="utf-8")
    parsed, info = MODULE.parse_labels(labels)
    assert parsed[1] == "M1L"
    assert info["format"] == "lut"
    assert info["background_index_present"] is True


def test_ragged_header_table_rows_are_refused(tmp_path: Path) -> None:
    labels = tmp_path / "labels" / "ragged.tsv"
    labels.parent.mkdir(parents=True, exist_ok=True)
    labels.write_text("index\tlabel\n1\tone\tstray\n", encoding="utf-8")
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.parse_labels(labels)
    assert "fields" in str(excinfo.value)


# --------------------------------------------------------------------------- metadata
def test_missing_license_and_citation_are_refused(tmp_path: Path) -> None:
    argv = base_args(tmp_path)
    for flag in ("--license", "--citation"):
        pos = argv.index(flag)
        del argv[pos:pos + 2]
    with pytest.raises(SystemExit) as excinfo:
        MODULE.main(argv)
    assert excinfo.value.code == 2


def test_empty_license_is_refused(tmp_path: Path, capsys) -> None:
    argv = base_args(tmp_path)
    argv[argv.index("--license") + 1] = "   "
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "--license" in err
    assert not (tmp_path / "out").exists()


def test_empty_citation_is_refused(tmp_path: Path, capsys) -> None:
    argv = base_args(tmp_path)
    argv[argv.index("--citation") + 1] = ""
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "--citation" in err
    assert not (tmp_path / "out").exists()


def test_source_atlas_components_are_recorded(tmp_path: Path, capsys) -> None:
    components = tmp_path / "components.json"
    components.write_text(json.dumps([
        {"name": "ComponentA", "license": "MIT", "citation": "A et al. 2018",
         "url": "https://example.invalid/a"},
        {"name": "ComponentB", "license": "CC BY 4.0", "citation": "B et al. 2020",
         "version": "1.2"},
    ]), encoding="utf-8")
    argv = base_args(tmp_path) + ["--source-atlas-json", str(components)]
    code, err = run(argv, capsys)
    assert code == 0, err

    atlas_dir = tmp_path / "out" / "atlas-TestAtlas"
    desc = json.loads((atlas_dir / "atlas-TestAtlas_description.json").read_text())
    assert desc["License"] == LICENSE
    assert set(desc["SourceAtlases"]) == {"ComponentA", "ComponentB"}
    assert desc["SourceAtlases"]["ComponentA"]["License"] == "MIT"
    assert desc["SourceAtlases"]["ComponentB"]["ReferencesAndLinks"] == ["B et al. 2020"]
    assert "A et al. 2018" in desc["ReferencesAndLinks"]

    manifest = json.loads((atlas_dir / "packaging_manifest.json").read_text())
    assert len(manifest["metadata"]["source_atlases"]) == 2
    assert manifest["metadata"]["source_atlas_json_sha256"] == sha256(components)


def test_source_atlas_json_without_license_is_refused(tmp_path: Path, capsys) -> None:
    components = tmp_path / "bad.json"
    components.write_text(json.dumps([{"name": "X", "citation": "X et al."}]), encoding="utf-8")
    argv = base_args(tmp_path) + ["--source-atlas-json", str(components)]
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "license" in err
    assert not (tmp_path / "out").exists()


# ============================================================ 1.0.1 fail-closed guards
def test_script_version_is_1_0_3() -> None:
    assert MODULE.SCRIPT_VERSION == "1.0.3"


# --------------------------------------------------------------- negative label indices
def test_negative_label_index_is_refused(tmp_path: Path, capsys) -> None:
    src = make_source(tmp_path / "src" / "atlas-src_space-MNI152NLin6Asym_dseg.nii")
    ref = make_reference(tmp_path / "ref" / "ref_space-MNI152NLin6Asym_res-01_dseg.nii.gz")
    labels = write_labels_tsv(tmp_path / "labels.tsv",
                              [(-1, "negative"), (1, "one"), (2, "two"), (3, "three")])
    argv = [
        "--atlas-id", "Negative",
        "--source", str(src),
        "--labels", str(labels),
        "--reference", str(ref),
        "--output-root", str(tmp_path / "out"),
        "--source-space", "MNI152NLin6Asym",
        "--reference-space", "MNI152NLin6Asym",
        "--reference-res", "01",
    ] + meta_args()
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "negative" in err.lower()
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"


def test_negative_label_index_is_refused_even_with_allow_empty_labels(
        tmp_path: Path, capsys) -> None:
    """--allow-empty-labels relaxes empty parcels only, never negative indices."""
    src = make_source(tmp_path / "src" / "atlas-src_space-MNI152NLin6Asym_dseg.nii")
    ref = make_reference(tmp_path / "ref" / "ref_space-MNI152NLin6Asym_res-01_dseg.nii.gz")
    labels = write_labels_tsv(tmp_path / "labels.tsv",
                              [(1, "one"), (2, "two"), (3, "three"), (-7, "negative")])
    argv = [
        "--atlas-id", "NegativeOverride",
        "--source", str(src),
        "--labels", str(labels),
        "--reference", str(ref),
        "--output-root", str(tmp_path / "out"),
        "--source-space", "MNI152NLin6Asym",
        "--reference-space", "MNI152NLin6Asym",
        "--reference-res", "01",
        "--allow-empty-labels",
    ] + meta_args()
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "negative" in err.lower()
    assert "--allow-empty-labels does not relax this" in err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("raw", ["-1", "-3", " -12 "])
def test_negative_index_in_headerless_table_is_refused(tmp_path: Path, raw: str) -> None:
    labels = tmp_path / "labels" / "neg.txt"
    labels.parent.mkdir(parents=True, exist_ok=True)
    labels.write_text(f"{raw} 0.1 0.2 0.3 Negative\n1 0.5 0.3 0.6 One\n", encoding="utf-8")
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.parse_labels(labels)
    assert "negative" in str(excinfo.value).lower()


def test_negative_zero_index_is_background_not_a_refusal(tmp_path: Path) -> None:
    """``-0`` is numerically 0, which is background, so it must not be refused."""
    labels = tmp_path / "labels" / "negzero.txt"
    labels.parent.mkdir(parents=True, exist_ok=True)
    labels.write_text("-0 1.0 1.0 1.0 background\n1 0.5 0.3 0.6 One\n", encoding="utf-8")
    parsed, info = MODULE.parse_labels(labels)
    assert parsed[0] == "background"
    assert info["background_index_present"] is True


def test_index_zero_stays_background_and_is_not_a_parcel(tmp_path: Path, capsys) -> None:
    """0 is background, not a negative index: it is accepted and excluded."""
    src = make_source(tmp_path / "src" / "atlas-src_space-MNI152NLin6Asym_dseg.nii")
    ref = make_reference(tmp_path / "ref" / "ref_space-MNI152NLin6Asym_res-01_dseg.nii.gz")
    labels = write_labels_tsv(tmp_path / "labels.tsv",
                              [(0, "background"), (1, "one"), (2, "two"), (3, "three")])
    argv = [
        "--atlas-id", "Background",
        "--source", str(src),
        "--labels", str(labels),
        "--reference", str(ref),
        "--output-root", str(tmp_path / "out"),
        "--source-space", "MNI152NLin6Asym",
        "--reference-space", "MNI152NLin6Asym",
        "--reference-res", "01",
    ] + meta_args()
    code, err = run(argv, capsys)
    assert code == 0, err
    manifest = json.loads((tmp_path / "out" / "atlas-Background" /
                           "packaging_manifest.json").read_text())
    assert manifest["labels_input"]["background_index_present"] is True
    assert manifest["labels_input"]["declared_parcels"] == 3
    header, rows = read_tsv(next((tmp_path / "out" / "atlas-Background").glob("*_dseg.tsv")))
    assert [int(r[header.index("index")]) for r in rows] == [1, 2, 3]


def test_negative_values_in_the_source_volume_are_refused(tmp_path: Path, capsys) -> None:
    data = np.zeros(SRC_SHAPE, dtype=np.int16)
    data[1:4, 1:4, 1:4] = 1
    data[4:7, 1:4, 1:4] = 2
    data[1:4, 4:7, 1:4] = -3
    src = write_volume(tmp_path / "src" / "atlas-src_space-MNI152NLin6Asym_dseg.nii",
                       data, SRC_AFFINE)
    ref = make_reference(tmp_path / "ref" / "ref_space-MNI152NLin6Asym_res-01_dseg.nii.gz")
    labels = write_labels_tsv(tmp_path / "labels.tsv", [(1, "one"), (2, "two")])
    argv = [
        "--atlas-id", "NegativeVoxel",
        "--source", str(src),
        "--labels", str(labels),
        "--reference", str(ref),
        "--output-root", str(tmp_path / "out"),
        "--source-space", "MNI152NLin6Asym",
        "--reference-space", "MNI152NLin6Asym",
        "--reference-res", "01",
    ] + meta_args()
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "negative" in err.lower()
    assert not (tmp_path / "out").exists()


# --------------------------------------------------------------- ITK affine rotation centre
@pytest.mark.parametrize("centre", [[0.0, 0.0], [1.0, 2.0, 3.0, 4.0], []])
def test_malformed_affine_centre_is_refused_not_zeroed(centre: list[float]) -> None:
    params = np.concatenate([np.eye(3).ravel(), [0.5, -0.25, 0.125]])
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE._itk_affine_to_ras(params, np.asarray(centre, dtype=float))
    assert "rotation centre" in str(excinfo.value)
    assert "silently" in str(excinfo.value)


def test_missing_affine_centre_is_refused() -> None:
    params = np.concatenate([np.eye(3).ravel(), [0.5, -0.25, 0.125]])
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE._itk_affine_to_ras(params, None)
    assert "rotation centre" in str(excinfo.value)


def test_non_numeric_affine_centre_is_refused() -> None:
    params = np.concatenate([np.eye(3).ravel(), [0.5, -0.25, 0.125]])
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE._itk_affine_to_ras(params, np.array(["a", "b", "c"]))
    assert "rotation centre" in str(excinfo.value)


def test_non_finite_affine_centre_is_refused() -> None:
    params = np.concatenate([np.eye(3).ravel(), [0.5, -0.25, 0.125]])
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE._itk_affine_to_ras(params, np.array([0.0, np.nan, 1.0]))
    assert "NaN" in str(excinfo.value) or "infinite" in str(excinfo.value)


def test_three_value_affine_centre_still_converts() -> None:
    """The guard must not change the correct F @ M @ F conversion."""
    params = np.concatenate([np.eye(3).ravel(), [0.5, -0.25, 0.125]])
    out = MODULE._itk_affine_to_ras(params, np.array([1.0, 2.0, 3.0]))
    assert np.allclose(np.asarray(out["matrix_ras"]), np.eye(3))
    assert np.allclose(np.asarray(out["centre_ras"]), [-1.0, -2.0, 3.0])
    assert np.allclose(np.asarray(out["offset_ras"]), [-0.5, 0.25, 0.125])


def _composite_on_reference_grid(tmp_path: Path, affine: np.ndarray,
                                 shape: tuple[int, int, int]) -> Path:
    """Displacement field on the given grid + an affine component with a bad centre."""
    origin_lps = LPS_TO_RAS @ np.asarray(affine[:3, 3], dtype=float)
    dir_ras = np.asarray(affine[:3, :3], dtype=float) / np.array([1.0, 1.0, 1.0])
    direction_lps = (LPS_TO_RAS @ dir_ras).ravel()
    fixed = np.concatenate([np.asarray(shape, dtype=float), origin_lps,
                            np.ones(3), direction_lps])
    return _write_itk_composite_h5(
        tmp_path / "composite.h5",
        [
            ("DisplacementFieldTransform_double_3_3", fixed,
             np.zeros(3 * shape[0] * shape[1] * shape[2])),
            ("AffineTransform_double_3_3", np.array([0.0, 0.0]),   # malformed centre
             np.eye(3).ravel().tolist() + [0.0, 0.0, 0.0]),
        ],
    )


def test_composite_transform_with_malformed_affine_centre_is_refused(tmp_path: Path) -> None:
    xfm = _composite_on_reference_grid(tmp_path, REF_AFFINE, REF_SHAPE)
    ref = make_reference(tmp_path / "ref" / "ref.nii.gz")
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.inspect_transform(xfm, nib.load(str(ref)))
    assert "rotation centre" in str(excinfo.value)


def test_composite_transform_without_affine_fixed_parameters_is_refused(
        tmp_path: Path) -> None:
    xfm = _write_itk_composite_h5(
        tmp_path / "nofixed.h5",
        [
            ("DisplacementFieldTransform_double_3_3",
             _fixed_params_for(REF_SHAPE, (4.0, 5.0, 6.0)),
             np.zeros(3 * REF_SHAPE[0] * REF_SHAPE[1] * REF_SHAPE[2])),
            ("AffineTransform_double_3_3", None,
             np.eye(3).ravel().tolist() + [0.0, 0.0, 0.0]),
        ],
    )
    ref = make_reference(tmp_path / "ref" / "ref.nii.gz")
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.inspect_transform(xfm, nib.load(str(ref)))
    assert "rotation centre" in str(excinfo.value)


# --------------------------------------------------------------- NIfTI displacement fields
def _write_nifti_warp(path: Path, affine: np.ndarray, shape: tuple[int, int, int],
                      qform: np.ndarray | None = None, sform: np.ndarray | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.zeros(tuple(shape) + (3,), dtype=np.float32)
    img = nib.Nifti1Image(data, affine)
    img.set_sform(affine if sform is None else sform, code=2)
    img.set_qform(affine if qform is None else qform, code=2)
    nib.save(img, str(path))
    return path


def test_nifti_warp_without_convention_acknowledgement_is_refused(
        tmp_path: Path, capsys) -> None:
    warp = _write_nifti_warp(tmp_path / "warp.nii.gz", REF_AFFINE, REF_SHAPE)
    argv = base_args(tmp_path)
    argv[argv.index("--reference-space") + 1] = "MNI152NLin2009cAsym"
    argv += ["--transform", str(warp)]
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "--acknowledge-itk-displacement-vector-convention" in err
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"


def test_nifti_warp_with_acknowledgement_is_accepted(tmp_path: Path) -> None:
    warp = _write_nifti_warp(tmp_path / "warp.nii.gz", REF_AFFINE, REF_SHAPE)
    ref = make_reference(tmp_path / "ref" / "ref.nii.gz")
    record = MODULE.inspect_transform(warp, nib.load(str(ref)),
                                      acknowledge_nifti_displacement_convention=True)
    assert record["kind"] == "nifti-displacement-field"
    assert record["nonlinear"] is True
    assert record["target_grid_matches_reference"] is True
    assert record["itk_displacement_vector_convention_acknowledged"] is True
    assert record["header"]["qform_equals_sform"] is True


def test_nifti_warp_with_ambiguous_header_is_refused(tmp_path: Path) -> None:
    """qform != sform on a warp is refused even with the acknowledgement."""
    shifted = REF_AFFINE.copy()
    shifted[:3, 3] = [100.0, 100.0, 100.0]
    warp = _write_nifti_warp(tmp_path / "warp.nii.gz", REF_AFFINE, REF_SHAPE,
                             qform=shifted)
    ref = make_reference(tmp_path / "ref" / "ref.nii.gz")
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.inspect_transform(warp, nib.load(str(ref)),
                                 acknowledge_nifti_displacement_convention=True)
    assert "ambiguous header" in str(excinfo.value)


def test_nifti_warp_ambiguity_is_refused_before_the_grid_check(tmp_path: Path) -> None:
    """The header guard must fire even when the grid would also be wrong."""
    shifted = REF_AFFINE.copy()
    shifted[:3, 3] = [100.0, 100.0, 100.0]
    warp = _write_nifti_warp(tmp_path / "warp.nii.gz", REF_AFFINE, REF_SHAPE,
                             qform=shifted)
    ref = make_reference(tmp_path / "ref" / "ref.nii.gz", shape=ALT_SHAPE, affine=ALT_AFFINE)
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.inspect_transform(warp, nib.load(str(ref)),
                                 acknowledge_nifti_displacement_convention=True)
    assert "ambiguous header" in str(excinfo.value)


def test_h5_transform_needs_no_convention_acknowledgement(tmp_path: Path) -> None:
    xfm = _write_itk_h5(
        tmp_path / "oblique.h5",
        "DisplacementFieldTransform_double_3_3",
        OBLIQUE_FIXED_PARAMS,
        np.zeros(3 * OBLIQUE_SHAPE[0] * OBLIQUE_SHAPE[1] * OBLIQUE_SHAPE[2]),
    )
    ref = write_volume(tmp_path / "ref" / "oblique_ref.nii.gz",
                       np.zeros(OBLIQUE_SHAPE, dtype=np.uint16), OBLIQUE_AFFINE)
    record = MODULE.inspect_transform(xfm, nib.load(str(ref)))
    assert record["kind"] == "itk-hdf5"
    assert record["itk_displacement_vector_convention_acknowledged"] is None


# --------------------------------------------------------------- left-handed oblique direction
LEFT_HANDED_DIR = np.array([
    [0.8660254037844387, -0.5, 0.0],
    [0.5, 0.8660254037844387, 0.0],
    [0.0, 0.0, -1.0],
])
LEFT_HANDED_SPACING = np.array([1.5, 2.0, 2.5])
LEFT_HANDED_SHAPE = (6, 7, 8)
LEFT_HANDED_AFFINE = np.eye(4)
LEFT_HANDED_AFFINE[:3, :3] = LEFT_HANDED_DIR @ np.diag(LEFT_HANDED_SPACING)
LEFT_HANDED_AFFINE[:3, 3] = [10.0, -20.0, 30.0]


def test_left_handed_direction_matrix_is_left_handed() -> None:
    assert np.linalg.det(LEFT_HANDED_DIR) < 0


def test_left_handed_oblique_direction_uses_single_flip(tmp_path: Path) -> None:
    """A left-handed (negative-determinant) direction still converts with ``F @ D``."""
    direction_lps = (LPS_TO_RAS @ LEFT_HANDED_DIR).ravel()
    fixed = np.concatenate([
        np.asarray(LEFT_HANDED_SHAPE, dtype=float),
        LPS_TO_RAS @ LEFT_HANDED_AFFINE[:3, 3],
        LEFT_HANDED_SPACING,
        direction_lps,
    ])
    grid = MODULE._itk_grid_from_fixed_params(fixed)
    assert np.allclose(np.asarray(grid["direction_ras"]), LEFT_HANDED_DIR, atol=1e-9)
    assert np.allclose(np.asarray(grid["origin_ras"]), LEFT_HANDED_AFFINE[:3, 3], atol=1e-9)
    assert grid["size"] == list(LEFT_HANDED_SHAPE)

    # the point-to-point double flip would mirror this direction and must differ
    wrong = LPS_TO_RAS @ direction_lps.reshape(3, 3) @ LPS_TO_RAS
    assert not np.allclose(wrong, LEFT_HANDED_DIR, atol=1e-9)

    ref = write_volume(tmp_path / "ref" / "lh_ref.nii.gz",
                       np.zeros(LEFT_HANDED_SHAPE, dtype=np.uint16), LEFT_HANDED_AFFINE)
    assert MODULE._grid_matches_reference(grid, nib.load(str(ref))) is True


def test_left_handed_transform_on_matching_reference_is_accepted(tmp_path: Path) -> None:
    direction_lps = (LPS_TO_RAS @ LEFT_HANDED_DIR).ravel()
    fixed = np.concatenate([
        np.asarray(LEFT_HANDED_SHAPE, dtype=float),
        LPS_TO_RAS @ LEFT_HANDED_AFFINE[:3, 3],
        LEFT_HANDED_SPACING,
        direction_lps,
    ])
    xfm = _write_itk_h5(
        tmp_path / "left_handed.h5",
        "DisplacementFieldTransform_double_3_3",
        fixed,
        np.zeros(3 * LEFT_HANDED_SHAPE[0] * LEFT_HANDED_SHAPE[1] * LEFT_HANDED_SHAPE[2]),
    )
    ref = write_volume(tmp_path / "ref" / "lh_ref.nii.gz",
                       np.zeros(LEFT_HANDED_SHAPE, dtype=np.uint16), LEFT_HANDED_AFFINE)
    record = MODULE.inspect_transform(xfm, nib.load(str(ref)))
    assert record["nonlinear"] is True
    assert record["target_grid_matches_reference"] is True


# --------------------------------------------------------------- output xform codes
@pytest.mark.parametrize("code", [0, 4, 5, -1])
def test_output_xform_code_outside_1_2_3_is_refused(tmp_path: Path, capsys,
                                                    code: int) -> None:
    argv = base_args(tmp_path) + ["--output-xform-code", str(code)]
    got, err = run(argv, capsys)
    assert got == MODULE.EXIT_REFUSED
    assert "xform code" in err
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"


def test_reference_sform_code_outside_1_2_3_is_refused(tmp_path: Path, capsys) -> None:
    ref = write_volume(tmp_path / "ref" / "ref_space-MNI152NLin6Asym_res-01_dseg.nii.gz",
                       np.zeros(REF_SHAPE, dtype=np.uint16), REF_AFFINE,
                       qform_code=4, sform_code=4)
    src = make_source(tmp_path / "src" / "atlas-src_space-MNI152NLin6Asym_dseg.nii")
    labels = write_labels_tsv(tmp_path / "labels.tsv", [(1, "one"), (2, "two"), (3, "three")])
    argv = [
        "--atlas-id", "CodeFour",
        "--source", str(src),
        "--labels", str(labels),
        "--reference", str(ref),
        "--output-root", str(tmp_path / "out"),
        "--source-space", "MNI152NLin6Asym",
        "--reference-space", "MNI152NLin6Asym",
        "--reference-res", "01",
    ] + meta_args()
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "reference sform code" in err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("code", [1, 2, 3])
def test_output_xform_codes_1_2_3_are_accepted(tmp_path: Path, capsys, code: int) -> None:
    argv = base_args(tmp_path) + ["--output-xform-code", str(code)]
    got, err = run(argv, capsys)
    assert got == 0, err
    manifest = json.loads((tmp_path / "out" / "atlas-TestAtlas" /
                           "packaging_manifest.json").read_text())
    assert manifest["output_xform_code"] == code
    checks = {c["check"]: c["pass"] for c in manifest["validation"]["checks"]}
    assert all(checks.values()), checks


# --------------------------------------------------------------- licence placeholders
@pytest.mark.parametrize("placeholder", [
    "UNRESOLVED", "unresolved", "Unknown", "N/A", "n/a", "none", "TODO", "todo",
    "TBD", "null", "-", "?", "  UNRESOLVED  ",
])
def test_placeholder_atlas_license_is_refused(tmp_path: Path, capsys,
                                              placeholder: str) -> None:
    argv = base_args(tmp_path)
    argv[argv.index("--license") + 1] = placeholder
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "unresolved" in err.lower() or "placeholder" in err.lower()
    assert "--allow-unresolved-license" in err
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"


def test_placeholder_component_license_is_refused(tmp_path: Path, capsys) -> None:
    components = tmp_path / "components.json"
    components.write_text(json.dumps([
        {"name": "ComponentA", "license": "MIT", "citation": "A et al. 2018"},
        {"name": "KingLike", "license": "UNRESOLVED - upstream CC BY vs CC BY-ND",
         "citation": "K et al. 2019"},
    ]), encoding="utf-8")
    argv = base_args(tmp_path) + ["--source-atlas-json", str(components)]
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "KingLike" in err
    assert not (tmp_path / "out").exists()


def test_allow_unresolved_license_override_is_recorded(tmp_path: Path, capsys) -> None:
    components = tmp_path / "components.json"
    components.write_text(json.dumps([
        {"name": "ComponentA", "license": "MIT", "citation": "A et al. 2018"},
        {"name": "KingLike", "license": "UNRESOLVED - upstream CC BY vs CC BY-ND",
         "citation": "K et al. 2019"},
    ]), encoding="utf-8")
    argv = base_args(tmp_path) + ["--source-atlas-json", str(components),
                                  "--allow-unresolved-license"]
    code, err = run(argv, capsys)
    assert code == 0, err

    manifest = json.loads((tmp_path / "out" / "atlas-TestAtlas" /
                           "packaging_manifest.json").read_text())
    assert manifest["metadata"]["license_status"] == "unresolved_override"
    assert manifest["metadata"]["allow_unresolved_license"] is True
    assert manifest["metadata"]["redistribution_claimed"] is False
    assert manifest["allow_unresolved_license"] is True
    fields = manifest["metadata"]["unresolved_license_fields"]
    assert any("KingLike" in f for f in fields), fields


def test_resolved_license_records_resolved_status(tmp_path: Path, capsys) -> None:
    code, err = run(base_args(tmp_path), capsys)
    assert code == 0, err
    manifest = json.loads((tmp_path / "out" / "atlas-TestAtlas" /
                           "packaging_manifest.json").read_text())
    assert manifest["metadata"]["license_status"] == "resolved"
    assert manifest["metadata"]["allow_unresolved_license"] is False
    assert manifest["metadata"]["unresolved_license_fields"] == []
    assert manifest["metadata"]["redistribution_claimed"] is False
    assert manifest["allow_unresolved_license"] is False


def test_license_that_merely_mentions_unresolved_is_not_a_placeholder() -> None:
    """A prose licence sentence is not a placeholder; only whole/first-token matches are."""
    prose = ("Composite atlas - no single licence. King 2019 MDTB cerebellum "
             "(CC BY upstream vs CC BY-ND in the pack metadata - unresolved).")
    assert MODULE.unresolved_license_token(prose) is None
    assert MODULE.unresolved_license_token("UNRESOLVED - upstream CC BY") == "unresolved"
    assert MODULE.unresolved_license_token("   ") == "empty"
    assert MODULE.unresolved_license_token("CC BY 4.0") is None
    assert MODULE.unresolved_license_token("MIT") is None


def test_license_status_is_reported_in_the_summary(tmp_path: Path, capsys) -> None:
    argv = base_args(tmp_path)
    argv[argv.index("--license") + 1] = "unknown"
    argv.append("--allow-unresolved-license")
    result = MODULE.package(MODULE.build_parser().parse_args(argv))
    assert result["summary"]["license_status"] == "unresolved_override"
    assert result["summary"]["qsirecon_execution_validated"] is False


# ============================================================ 1.0.2 fail-closed guards
# --------------------------------------------------------------- ITK affine parameter count
def _twelve_params() -> np.ndarray:
    return np.concatenate([np.eye(3).ravel(), [0.5, -0.25, 0.125]])


@pytest.mark.parametrize("n_params", [0, 1, 9, 11, 13, 15, 24])
def test_affine_parameter_count_other_than_twelve_is_refused(n_params: int) -> None:
    """A longer parameter vector is refused, never truncated to its first 12."""
    params = np.concatenate([_twelve_params(), np.zeros(max(0, n_params - 12))])[:n_params]
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE._itk_affine_to_ras(params, np.array([1.0, 2.0, 3.0]))
    message = str(excinfo.value)
    assert "exactly 12 are required" in message
    assert "truncated" in message


def test_affine_parameter_truncation_would_have_changed_the_transform() -> None:
    """The refusal is not cosmetic: the truncated vector is a different map."""
    matrix_lps = np.array([[0.98, 0.01, 0.02],
                           [-0.01, 0.99, 0.01],
                           [-0.02, -0.01, 0.97]])
    params12 = np.concatenate([matrix_lps.ravel(), [0.5, -0.25, 0.125]])
    params13 = np.concatenate([params12, [42.0]])
    with pytest.raises(MODULE.PackagingRefused):
        MODULE._itk_affine_to_ras(params13, np.array([1.0, 2.0, 3.0]))
    # the 12-value vector still converts with the unchanged F @ M @ F math
    out = MODULE._itk_affine_to_ras(params12, np.array([1.0, 2.0, 3.0]))
    assert np.allclose(np.asarray(out["matrix_ras"]),
                       LPS_TO_RAS @ matrix_lps @ LPS_TO_RAS, atol=1e-12)


def test_exactly_twelve_affine_parameters_still_convert() -> None:
    """The new count guard must not change the F @ M @ F conversion."""
    matrix_lps = np.array([[1.02, 0.03, -0.01],
                           [-0.03, 0.97, 0.02],
                           [0.01, -0.02, 1.05]])
    translation_lps = np.array([1.5, -2.5, 0.75])
    centre_lps = np.array([-2.0, 4.0, 6.0])
    params = np.concatenate([matrix_lps.ravel(), translation_lps])
    assert params.size == 12
    out = MODULE._itk_affine_to_ras(params, centre_lps)

    x_ras = np.array([7.0, -3.0, 2.0])
    y_lps = matrix_lps @ (LPS_TO_RAS @ x_ras - centre_lps) + centre_lps + translation_lps
    y_ras_expected = LPS_TO_RAS @ y_lps
    y_ras_actual = np.asarray(out["matrix_ras"]) @ x_ras + np.asarray(out["offset_ras"])
    assert np.allclose(y_ras_actual, y_ras_expected, atol=1e-9)


def test_non_numeric_affine_parameters_are_refused() -> None:
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE._itk_affine_to_ras(np.array(["a"] * 12), np.array([0.0, 0.0, 0.0]))
    assert "not numeric" in str(excinfo.value)


def test_missing_affine_parameters_are_refused() -> None:
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE._itk_affine_to_ras(None, np.array([0.0, 0.0, 0.0]))
    assert "no parameters" in str(excinfo.value)


def test_composite_transform_with_overlong_affine_parameters_is_refused(
        tmp_path: Path, capsys) -> None:
    """End-to-end: a 13-value affine component refuses and writes nothing."""
    origin_lps = LPS_TO_RAS @ REF_AFFINE[:3, 3]
    fixed = np.concatenate([np.asarray(REF_SHAPE, dtype=float), origin_lps,
                            np.ones(3), np.diag([-1.0, -1.0, 1.0]).ravel()])
    xfm = _write_itk_composite_h5(
        tmp_path / "overlong.h5",
        [
            ("DisplacementFieldTransform_double_3_3", fixed,
             np.zeros(3 * REF_SHAPE[0] * REF_SHAPE[1] * REF_SHAPE[2])),
            ("AffineTransform_double_3_3", np.array([0.0, 0.0, 0.0]),
             np.eye(3).ravel().tolist() + [0.0, 0.0, 0.0, 0.0]),   # 13 values
        ],
    )
    ref = make_reference(tmp_path / "ref" / "ref.nii.gz")
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.inspect_transform(xfm, nib.load(str(ref)))
    assert "exactly 12 are required" in str(excinfo.value)

    argv = base_args(tmp_path)
    argv[argv.index("--reference-space") + 1] = "MNI152NLin2009cAsym"
    argv += ["--transform", str(xfm)]
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "exactly 12 are required" in err
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"


# --------------------------------------------------------------- NIfTI-only acknowledgement
def _reference_grid_fixed_params() -> np.ndarray:
    """Fixed parameters of a displacement field defined on the reference grid."""
    origin_lps = LPS_TO_RAS @ REF_AFFINE[:3, 3]
    return np.concatenate([np.asarray(REF_SHAPE, dtype=float), origin_lps,
                           np.ones(3), np.diag([-1.0, -1.0, 1.0]).ravel()])


def _reference_grid_h5(tmp_path: Path) -> Path:
    return _write_itk_h5(
        tmp_path / "ongrid.h5",
        "DisplacementFieldTransform_double_3_3",
        _reference_grid_fixed_params(),
        np.zeros(3 * REF_SHAPE[0] * REF_SHAPE[1] * REF_SHAPE[2]),
    )


def _fake_ants_runner(calls: list):
    """Stand-in for ``run_ants_nearest`` that writes the source onto the reference grid.

    No external process is started: the ANTs call is replaced in-process, which
    keeps the end-to-end manifest assertions hermetic.
    """

    def _run(ants, source, reference, transform, out_path):  # noqa: ANN001
        calls.append({"ants": str(ants), "transform": str(transform)})
        src = np.asanyarray(nib.load(str(source)).dataobj).astype(np.uint8)
        ref = nib.load(str(reference))
        img = nib.Nifti1Image(src, np.asarray(ref.affine, dtype=float))
        img.set_sform(np.asarray(ref.affine, dtype=float), code=2)
        img.set_qform(np.asarray(ref.affine, dtype=float), code=2)
        nib.save(img, str(out_path))
        return {"executable": str(ants), "command": ["<fake antsApplyTransforms>"],
                "returncode": 0, "stdout_tail": "", "stderr_tail": ""}

    return _run


def _cross_template_argv(tmp_path: Path, transform: Path) -> list[str]:
    argv = base_args(tmp_path)
    argv[argv.index("--reference-space") + 1] = "MNI152NLin2009cAsym"
    argv += ["--transform", str(transform),
             "--ants-apply-transforms", str(tmp_path / "fake-antsApplyTransforms")]
    (tmp_path / "fake-antsApplyTransforms").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    return argv


def test_h5_transform_with_nifti_acknowledgement_is_refused(tmp_path: Path, capsys) -> None:
    """The acknowledgement is NIfTI-only, so it is refused for an HDF5 transform."""
    xfm = _reference_grid_h5(tmp_path)
    ref = make_reference(tmp_path / "ref" / "ref.nii.gz")
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.inspect_transform(xfm, nib.load(str(ref)),
                                 acknowledge_nifti_displacement_convention=True)
    assert "NIfTI-only" in str(excinfo.value)

    argv = _cross_template_argv(tmp_path, xfm)
    argv.append("--acknowledge-itk-displacement-vector-convention")
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "NIfTI-only" in err
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"


def test_acknowledgement_without_a_transform_is_refused(tmp_path: Path, capsys) -> None:
    argv = base_args(tmp_path)
    argv.append("--acknowledge-itk-displacement-vector-convention")
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "no --transform" in err
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"


def test_h5_manifest_does_not_claim_a_nifti_acknowledgement(tmp_path: Path, capsys,
                                                           monkeypatch) -> None:
    """End-to-end: an HDF5 run records the acknowledgement as not applicable."""
    xfm = _reference_grid_h5(tmp_path)
    argv = _cross_template_argv(tmp_path, xfm)
    calls: list = []
    monkeypatch.setattr(MODULE, "run_ants_nearest", _fake_ants_runner(calls))

    code, err = run(argv, capsys)
    assert code == 0, err
    assert len(calls) == 1

    manifest = json.loads((tmp_path / "out" / "atlas-TestAtlas" /
                           "packaging_manifest.json").read_text())
    assert manifest["transform"]["kind"] == "itk-hdf5"
    assert manifest["transform"]["itk_displacement_vector_convention_acknowledged"] is None
    assert manifest["acknowledge_itk_displacement_vector_convention"] is None
    assert "not applicable" in manifest["nifti_displacement_vector_convention_note"]
    assert MODULE.nifti_convention_acknowledgement(manifest["transform"]) is None


def test_h5_summary_does_not_claim_a_nifti_acknowledgement(tmp_path: Path,
                                                           monkeypatch) -> None:
    xfm = _reference_grid_h5(tmp_path)
    argv = _cross_template_argv(tmp_path, xfm)
    monkeypatch.setattr(MODULE, "run_ants_nearest", _fake_ants_runner([]))
    result = MODULE.package(MODULE.build_parser().parse_args(argv))
    assert result["summary"]["nifti_displacement_vector_convention_acknowledged"] is None


def test_nifti_warp_manifest_claims_the_acknowledgement(tmp_path: Path, capsys,
                                                        monkeypatch) -> None:
    """The one case that really needs the flag still records it as true."""
    warp = _write_nifti_warp(tmp_path / "warp.nii.gz", REF_AFFINE, REF_SHAPE)
    argv = _cross_template_argv(tmp_path, warp)
    argv.append("--acknowledge-itk-displacement-vector-convention")
    monkeypatch.setattr(MODULE, "run_ants_nearest", _fake_ants_runner([]))

    code, err = run(argv, capsys)
    assert code == 0, err
    manifest = json.loads((tmp_path / "out" / "atlas-TestAtlas" /
                           "packaging_manifest.json").read_text())
    assert manifest["transform"]["kind"] == "nifti-displacement-field"
    assert manifest["transform"]["itk_displacement_vector_convention_acknowledged"] is True
    assert manifest["acknowledge_itk_displacement_vector_convention"] is True
    assert "applicable" in manifest["nifti_displacement_vector_convention_note"]
    assert MODULE.nifti_convention_acknowledgement(manifest["transform"]) is True


def test_run_without_a_transform_records_no_acknowledgement(tmp_path: Path, capsys) -> None:
    code, err = run(base_args(tmp_path), capsys)
    assert code == 0, err
    manifest = json.loads((tmp_path / "out" / "atlas-TestAtlas" /
                           "packaging_manifest.json").read_text())
    assert manifest["transform"] is None
    assert manifest["acknowledge_itk_displacement_vector_convention"] is None
    assert "not applicable" in manifest["nifti_displacement_vector_convention_note"]


# ============================================================ 1.0.3 relocation-safe sidecars
TEMPLATEFLOW_URI_6ASYM_RES01 = (
    "https://templateflow.s3.amazonaws.com/tpl-MNI152NLin6Asym/"
    "tpl-MNI152NLin6Asym_res-01_T1w.nii.gz"
)


def _atlas_dir(root: Path) -> Path:
    dirs = sorted(p for p in root.iterdir() if p.is_dir())
    assert len(dirs) == 1, dirs
    return dirs[0]


def _assert_pack_is_self_consistent(root: Path, built_in: Path | None = None) -> None:
    """Re-read a pack from disk only, the way a consumer on another machine would.

    Nothing here uses the arguments of the run that produced the pack: every
    reference is resolved from the files themselves.
    """
    dataset_root = root
    atlas_dir = _atlas_dir(root)

    dataset_description = json.loads((dataset_root / "dataset_description.json").read_text())
    assert dataset_description["DatasetType"] == "atlas"
    assert dataset_description["GeneratedBy"][0]["Version"] == MODULE.SCRIPT_VERSION

    sidecar_path = next(atlas_dir.glob("*_dseg.json"))
    tsv_path = next(atlas_dir.glob("*_dseg.tsv"))
    dseg_path = next(atlas_dir.glob("*_dseg.nii.gz"))
    desc_path = next(atlas_dir.glob("*_description.json"))
    manifest_path = atlas_dir / "packaging_manifest.json"
    for path in (sidecar_path, tsv_path, dseg_path, desc_path, manifest_path):
        assert path.is_file(), path

    sidecar = json.loads(sidecar_path.read_text())
    manifest = json.loads(manifest_path.read_text())
    atlas_description = json.loads(desc_path.read_text())

    # ---- the sidecar references resolve from anywhere ----------------------
    assert sidecar["SpatialReference"] == TEMPLATEFLOW_URI_6ASYM_RES01
    assert sidecar["Sources"][0] == "packaging_manifest.json"
    assert sidecar["LabelMap"] == tsv_path.name
    assert (atlas_dir / sidecar["LabelMap"]).is_file()
    assert sidecar["Space"] == "MNI152NLin6Asym"
    assert sidecar["Resolution"] == "01"
    assert sidecar["BackgroundValue"] == 0

    # ---- no machine-local path survives in the sidecar or the description --
    for document in (sidecar, atlas_description):
        for where, value in MODULE._iter_strings(document):
            assert not MODULE.looks_like_local_path(value), (where, value)
    for path in (sidecar_path, desc_path, tsv_path):
        text = path.read_text()
        assert "/home/" not in text, path

    # ---- the manifest resolves every pack-internal reference ---------------
    for record in manifest["outputs"]:
        path = atlas_dir / record["path"]
        assert path.is_file(), path
        assert sha256(path) == record["sha256"], path
        assert path.stat().st_size == record["size_bytes"], path
    ds_record = manifest["dataset_description"]
    assert ds_record["path"] == "../dataset_description.json"
    assert sha256((atlas_dir / ds_record["path"]).resolve()) == ds_record["sha256"]

    # ---- input provenance stays truthful, and only in the manifest ---------
    for key in ("source", "reference", "labels_input"):
        record = manifest[key]
        assert Path(record["path"]).is_absolute(), key
        assert sha256(Path(record["path"])) == record["sha256"], key

    # ---- labels and volume still agree -------------------------------------
    header, rows = read_tsv(tsv_path)
    assert header[:2] == ["index", "label"]
    declared = {int(r[header.index("index")]): r[header.index("label")] for r in rows}
    assert declared == {1: "one", 2: "two", 3: "three"}
    values = np.asanyarray(nib.load(str(dseg_path)).dataobj)
    assert set(int(v) for v in np.unique(values)) - {0} <= set(declared)

    # ---- provenance records are truthful -----------------------------------
    assert manifest["spatial_reference"]["value"] == sidecar["SpatialReference"]
    assert manifest["spatial_reference"]["grid_verified_against_templateflow"] is False
    assert manifest["sources"]["entries"] == sidecar["Sources"]
    assert manifest["claims"]["qsirecon_execution_validated"] is False
    assert atlas_description["SourceAtlases"], "SourceAtlases must not be empty"
    for name, entry in atlas_description["SourceAtlases"].items():
        assert entry["Name"] == name
        assert entry["License"] == LICENSE

    # ---- nothing points back at the root the pack was built in -------------
    if built_in is not None:
        needle = str(built_in)
        for path in (sidecar_path, desc_path, tsv_path, manifest_path):
            assert needle not in path.read_text(), (path, needle)


def test_sidecar_spatial_reference_is_the_verified_templateflow_uri(
        tmp_path: Path, capsys) -> None:
    code, err = run(base_args(tmp_path), capsys)
    assert code == 0, err
    sidecar = json.loads(next((tmp_path / "out" / "atlas-TestAtlas")
                              .glob("*_dseg.json")).read_text())
    assert sidecar["SpatialReference"] == TEMPLATEFLOW_URI_6ASYM_RES01
    assert sidecar["SpatialReference"].startswith("https://templateflow.s3.amazonaws.com/tpl-")

    manifest = json.loads((tmp_path / "out" / "atlas-TestAtlas" /
                           "packaging_manifest.json").read_text())
    assert manifest["spatial_reference"]["source"] == "templateflow-table"
    assert manifest["spatial_reference"]["templateflow_table_verified_utc"] == \
        MODULE.TEMPLATEFLOW_TABLE_VERIFIED_UTC
    assert manifest["spatial_reference"]["grid_verified_against_templateflow"] is False


def test_sidecar_sources_point_at_files_that_travel_with_the_pack(
        tmp_path: Path, capsys) -> None:
    code, err = run(base_args(tmp_path), capsys)
    assert code == 0, err
    atlas_dir = tmp_path / "out" / "atlas-TestAtlas"
    sidecar = json.loads(next(atlas_dir.glob("*_dseg.json")).read_text())
    assert sidecar["Sources"] == ["packaging_manifest.json"]
    assert (atlas_dir / sidecar["Sources"][0]).is_file()


def test_no_absolute_path_survives_in_the_sidecar(tmp_path: Path, capsys) -> None:
    code, err = run(base_args(tmp_path), capsys)
    assert code == 0, err
    atlas_dir = tmp_path / "out" / "atlas-TestAtlas"
    sidecar = json.loads(next(atlas_dir.glob("*_dseg.json")).read_text())
    for where, value in MODULE._iter_strings(sidecar):
        assert not MODULE.looks_like_local_path(value), (where, value)
    text = json.dumps(sidecar, sort_keys=True)
    assert "/home/" not in text
    assert str(tmp_path) not in text


def test_manifest_output_paths_are_pack_relative(tmp_path: Path, capsys) -> None:
    code, err = run(base_args(tmp_path), capsys)
    assert code == 0, err
    atlas_dir = tmp_path / "out" / "atlas-TestAtlas"
    manifest = json.loads((atlas_dir / "packaging_manifest.json").read_text())
    for record in manifest["outputs"]:
        assert not Path(record["path"]).is_absolute(), record
        assert (atlas_dir / record["path"]).is_file()
    assert manifest["dataset_description"]["path"] == "../dataset_description.json"
    assert manifest["paths"]["relative_to"].startswith("the directory that contains")
    assert str(tmp_path / "out") not in json.dumps(manifest, sort_keys=True)


@pytest.mark.parametrize("space,res", [
    ("MNI152NLin6AsymC", "01"),        # Diedrichsen crop: not a TemplateFlow template
    ("MNI152NLin6Asym", "91k"),        # not a millimetre token at all
])
def test_unverified_space_res_pair_is_refused_unless_a_uri_is_given(
        tmp_path: Path, capsys, space: str, res: str) -> None:
    argv = base_args(tmp_path)
    argv[argv.index("--source-space") + 1] = space
    argv[argv.index("--reference-space") + 1] = space
    argv[argv.index("--reference-res") + 1] = res
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "--spatial-reference-uri" in err
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"

    code, err = run(argv + ["--spatial-reference-uri",
                            "https://example.invalid/tpl-custom_T1w.nii.gz"], capsys)
    assert code == 0, err
    sidecar = json.loads(next((tmp_path / "out" / "atlas-TestAtlas")
                              .glob("*_dseg.json")).read_text())
    assert sidecar["SpatialReference"] == "https://example.invalid/tpl-custom_T1w.nii.gz"
    manifest = json.loads((tmp_path / "out" / "atlas-TestAtlas" /
                           "packaging_manifest.json").read_text())
    assert manifest["spatial_reference"]["source"] == "cli"


@pytest.mark.parametrize("bad", [
    "/srv/atlas-packs/derivatives/x.nii.gz",
    "file:///tmp/reference.nii.gz",
    "../reference.nii.gz",
    "reference.nii.gz",
    "C:\\data\\reference.nii.gz",
    "~/reference.nii.gz",
])
def test_local_spatial_reference_uri_is_refused(tmp_path: Path, capsys, bad: str) -> None:
    argv = base_args(tmp_path) + ["--spatial-reference-uri", bad]
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"


def test_unverified_res_pair_with_a_matching_grid_is_still_refused(
        tmp_path: Path, capsys) -> None:
    """A 2 mm grid is a real grid; it still gets no invented TemplateFlow URI.

    ``tpl-MNI152NLin2009cSym`` has no ``res-02`` T1w upstream, so the pair is not
    in the verified table even though the reference grid itself is consistent.
    """
    src = make_source(tmp_path / "src" / "atlas-src_space-MNI152NLin2009cSym_dseg.nii",
                      shape=ALT_SHAPE, affine=ALT_AFFINE)
    ref = make_reference(tmp_path / "ref" / "ref_space-MNI152NLin2009cSym_res-02_dseg.nii.gz",
                         shape=ALT_SHAPE, affine=ALT_AFFINE)
    labels = write_labels_tsv(tmp_path / "labels.tsv", [(1, "one"), (2, "two"), (3, "three")])
    argv = [
        "--atlas-id", "SymTwo",
        "--source", str(src),
        "--labels", str(labels),
        "--reference", str(ref),
        "--output-root", str(tmp_path / "out"),
        "--source-space", "MNI152NLin2009cSym",
        "--reference-space", "MNI152NLin2009cSym",
        "--reference-res", "02",
    ] + meta_args()
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "--spatial-reference-uri" in err
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"

    code, err = run(argv + ["--spatial-reference-uri",
                            "https://example.invalid/tpl-MNI152NLin2009cSym_res-02_T1w.nii.gz"],
                    capsys)
    assert code == 0, err


@pytest.mark.parametrize("bad", [
    "/tmp/opencode/longevity-neuconn-remediation/atlases/src.nii",
    "file:///tmp/src.nii",
    "src/atlas.nii",
])
def test_local_source_uri_is_refused(tmp_path: Path, capsys, bad: str) -> None:
    argv = base_args(tmp_path) + ["--source-uri", bad]
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"


def test_upstream_source_uri_is_recorded_after_the_manifest(
        tmp_path: Path, capsys) -> None:
    argv = base_args(tmp_path) + [
        "--source-uri", "https://example.invalid/atlas-source.nii.gz",
        "--source-uri", "https://example.invalid/atlas-source.nii.gz",   # duplicate
        "--source-uri", "doi:10.0000/example",
    ]
    code, err = run(argv, capsys)
    assert code == 0, err
    atlas_dir = tmp_path / "out" / "atlas-TestAtlas"
    sidecar = json.loads(next(atlas_dir.glob("*_dseg.json")).read_text())
    assert sidecar["Sources"] == [
        "packaging_manifest.json",
        "https://example.invalid/atlas-source.nii.gz",
        "doi:10.0000/example",
    ]
    manifest = json.loads((atlas_dir / "packaging_manifest.json").read_text())
    assert manifest["sources"]["pack_relative"] == ["packaging_manifest.json"]
    assert manifest["sources"]["upstream_uris"] == sidecar["Sources"][1:]


def test_sidecar_guard_refuses_a_machine_local_value() -> None:
    sidecar = {
        "SpatialReference": "/srv/atlas-packs/reference.nii.gz",
        "Sources": ["packaging_manifest.json"],
    }
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.require_relocation_safe_sidecar(sidecar, [])
    assert "filesystem path" in str(excinfo.value)

    sidecar = {
        "SpatialReference": TEMPLATEFLOW_URI_6ASYM_RES01,
        "Sources": ["/tmp/source.nii"],
    }
    with pytest.raises(MODULE.PackagingRefused):
        MODULE.require_relocation_safe_sidecar(sidecar, [])

    sidecar = {
        "SpatialReference": TEMPLATEFLOW_URI_6ASYM_RES01,
        "Sources": ["packaging_manifest.json"],
        "Description": "built from /srv/atlas-packs/src.nii",
    }
    with pytest.raises(MODULE.PackagingRefused):
        MODULE.require_relocation_safe_sidecar(sidecar, [])


def test_sidecar_guard_refuses_a_leaked_input_path() -> None:
    """Even a value that is not itself a path is refused when it leaks one."""
    sidecar = {
        "SpatialReference": TEMPLATEFLOW_URI_6ASYM_RES01,
        "Sources": ["packaging_manifest.json"],
        # glued into a word, so only the explicit input-path needle can see it
        "Description": "packagedfrom/data/inputs/src.nii",
    }
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.require_relocation_safe_sidecar(sidecar, ["/data/inputs/src.nii"])
    assert "machine-local path" in str(excinfo.value)


def test_sidecar_guard_refuses_a_path_embedded_in_free_text() -> None:
    sidecar = {
        "SpatialReference": TEMPLATEFLOW_URI_6ASYM_RES01,
        "Sources": ["packaging_manifest.json"],
        "Description": "packaged from /srv/atlas-packs/src.nii",
    }
    with pytest.raises(MODULE.PackagingRefused) as excinfo:
        MODULE.require_relocation_safe_sidecar(sidecar, [])
    assert "embeds a filesystem path" in str(excinfo.value)


def test_sidecar_guard_accepts_uris_that_merely_contain_a_path_like_segment() -> None:
    """A URI is not a local path, even when its path looks like one."""
    sidecar = {
        "SpatialReference": "https://example.org/var/data/T1w.nii.gz",
        "Sources": ["packaging_manifest.json", "https://example.org/var/tmp/atlas.nii.gz"],
        "Description": "Packaged by package_qsirecon_atlas.py from atlas-src_dseg.nii.",
    }
    MODULE.require_relocation_safe_sidecar(sidecar, ["/data/inputs/src.nii"])


def test_home_directory_path_is_refused_as_a_spatial_reference(
        tmp_path: Path, capsys) -> None:
    """The real-world case: a path under the user's home directory."""
    argv = base_args(tmp_path) + [
        "--spatial-reference-uri", str(Path.home() / "derivatives" / "reference.nii.gz"),
    ]
    code, err = run(argv, capsys)
    assert code == MODULE.EXIT_REFUSED
    assert "filesystem path" in err
    assert not (tmp_path / "out").exists(), "a refusal must not create a partial output"


def test_templateflow_table_only_contains_verified_pairs() -> None:
    """The table is a verified allow-list, never a normaliser."""
    assert MODULE.templateflow_t1w_uri("MNI152NLin6Asym", "01") == TEMPLATEFLOW_URI_6ASYM_RES01
    assert MODULE.templateflow_t1w_uri("MNI152NLin2009cAsym", "01") == (
        "https://templateflow.s3.amazonaws.com/tpl-MNI152NLin2009cAsym/"
        "tpl-MNI152NLin2009cAsym_res-01_T1w.nii.gz"
    )
    # a res token is never normalised into another one
    assert MODULE.templateflow_t1w_uri("MNI152NLin2009cSym", "01") is None
    assert MODULE.templateflow_t1w_uri("MNI152NLin6AsymC", "01") is None
    assert MODULE.templateflow_t1w_uri("MNI152NLin6Asym", "9") is None
    assert MODULE.templateflow_t1w_uri("fslr", "01") is None


def test_pack_relocates_to_a_second_unrelated_root(tmp_path: Path, capsys) -> None:
    """Generate, copy to an unrelated root, and re-validate in both locations."""
    code, err = run(base_args(tmp_path), capsys)
    assert code == 0, err

    original_root = tmp_path / "out"
    relocated_root = tmp_path / "unrelated" / "deeper" / "second-root"
    relocated_root.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(original_root, relocated_root)

    # the copy is byte-identical: relocation rewrites nothing
    original_files = sorted(p.relative_to(original_root)
                            for p in original_root.rglob("*") if p.is_file())
    relocated_files = sorted(p.relative_to(relocated_root)
                             for p in relocated_root.rglob("*") if p.is_file())
    assert original_files == relocated_files
    for rel in original_files:
        assert (original_root / rel).read_bytes() == (relocated_root / rel).read_bytes(), rel

    # both locations validate, sidecars, manifest hashes, labels and references
    _assert_pack_is_self_consistent(original_root, built_in=original_root)
    _assert_pack_is_self_consistent(relocated_root, built_in=original_root)

    # and the copy still validates once the original is gone entirely
    shutil.rmtree(original_root)
    assert not original_root.exists()
    _assert_pack_is_self_consistent(relocated_root, built_in=original_root)


def test_relocation_does_not_depend_on_the_input_files(tmp_path: Path, capsys) -> None:
    """A relocated pack keeps reading after its inputs are gone too."""
    code, err = run(base_args(tmp_path), capsys)
    assert code == 0, err

    original_root = tmp_path / "out"
    relocated_root = tmp_path / "elsewhere" / "pack"
    relocated_root.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(original_root, relocated_root)

    for directory in ("src", "ref", "labels"):
        shutil.rmtree(tmp_path / directory)
    shutil.rmtree(original_root)

    atlas_dir = _atlas_dir(relocated_root)
    sidecar = json.loads(next(atlas_dir.glob("*_dseg.json")).read_text())
    manifest = json.loads((atlas_dir / "packaging_manifest.json").read_text())
    assert sidecar["SpatialReference"] == TEMPLATEFLOW_URI_6ASYM_RES01
    assert (atlas_dir / sidecar["Sources"][0]).is_file()
    assert (atlas_dir / sidecar["LabelMap"]).is_file()
    for record in manifest["outputs"]:
        assert sha256(atlas_dir / record["path"]) == record["sha256"]
    assert sha256((atlas_dir / manifest["dataset_description"]["path"]).resolve()) == \
        manifest["dataset_description"]["sha256"]
