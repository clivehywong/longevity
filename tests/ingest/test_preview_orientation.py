"""Preview montages must respect NIfTI affine orientation."""

from __future__ import annotations

import nibabel as nib
import numpy as np

from utils.dicom_ingest import _canonical_montage_inputs, montage_png


def test_canonical_preview_preserves_world_space_geometry(tmp_path):
    data = np.zeros((5, 6, 7), dtype=np.float32)
    data[1, 2, 3] = 10.0
    # Deliberately non-canonical (left-handed) input orientation.
    affine = np.diag([-1.0, 1.0, 1.0, 1.0])
    image = nib.Nifti1Image(data, affine)
    canonical, cut_coords, vmin, vmax = _canonical_montage_inputs(image)

    orientation = "".join(nib.aff2axcodes(canonical.affine))
    assert orientation == "RAS"
    marker = np.argwhere(np.asarray(canonical.dataobj) == 10.0)[0]
    original_world = nib.affines.apply_affine(affine, [1, 2, 3])
    canonical_world = nib.affines.apply_affine(canonical.affine, marker)
    assert np.allclose(original_world, canonical_world)
    assert cut_coords.shape == (3,)
    assert vmax > vmin


def test_montage_writes_png_for_noncanonical_3d_image(tmp_path):
    data = np.arange(5 * 6 * 7, dtype=np.float32).reshape(5, 6, 7)
    affine = np.array(
        [
            [0.0, -1.0, 0.0, 20.0],
            [1.0, 0.0, 0.0, -10.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ]
    )
    image = nib.Nifti1Image(data, affine)
    source = tmp_path / "noncanonical.nii.gz"
    output = tmp_path / "preview.png"
    nib.save(image, source)

    result = montage_png(source, output)
    assert result == output
    assert output.stat().st_size > 1000


def test_montage_writes_3d_mean_preview_for_4d_image(tmp_path):
    data = np.arange(4 * 5 * 6 * 8, dtype=np.float32).reshape(4, 5, 6, 8)
    affine = np.array(
        [
            [-1.0, 0.0, 0.0, 20.0],
            [0.0, 1.0, 0.0, -10.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ]
    )
    source = tmp_path / "four_dimensional.nii.gz"
    output = tmp_path / "preview_4d.png"
    nib.save(nib.Nifti1Image(data, affine), source)

    result = montage_png(source, output)
    assert result == output
    assert output.stat().st_size > 1000
