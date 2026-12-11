"""Papaya must not reuse stale image bytes after an overlay is rebuilt."""

from __future__ import annotations

import base64
import os

from utils.papaya_wrapper import load_nifti_as_base64


def test_same_path_rewrite_invalidates_cached_image(tmp_path):
    path = tmp_path / "overlay.nii.gz"
    path.write_bytes(b"first image")
    first = load_nifti_as_base64(str(path))

    path.write_bytes(b"a newer and larger image")
    second = load_nifti_as_base64(str(path))

    assert base64.b64decode(first) == b"first image"
    assert base64.b64decode(second) == b"a newer and larger image"
    assert first != second


def test_same_size_rewrite_with_new_mtime_invalidates_cached_image(tmp_path):
    path = tmp_path / "overlay.nii.gz"
    path.write_bytes(b"first")
    first = load_nifti_as_base64(str(path))

    path.write_bytes(b"other")
    current = path.stat().st_mtime_ns
    os.utime(path, ns=(current + 1_000_000, current + 1_000_000))
    second = load_nifti_as_base64(str(path))

    assert base64.b64decode(first) == b"first"
    assert base64.b64decode(second) == b"other"
    assert first != second
