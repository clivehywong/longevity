"""Importable helpers and constants for the cerebellar atlas-preparation tests."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import nibabel as nib
import numpy as np

HERE = Path(__file__).resolve().parent          # tests/atlas_preparation/cerebellar
REPO = HERE.parents[2]                          # repo root
SCRIPTS = REPO / "script" / "atlas_preparation" / "cerebellar"
PACK = REPO / "atlases" / "cerebellum"
DOCS = REPO / "docs" / "developer" / "atlas-preparation" / "cerebellar"


def load_module(name: str):
    """Import one of the cerebellar tools by path (they are not a package)."""
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"cerebellar_{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# --- reference grids, copied from the real pack templates -------------------
MNI_C_AFFINE = np.array([[-1.0, 0, 0, 76.0], [0, 1.0, 0, -108.0], [0, 0, 1.0, -72.0], [0, 0, 0, 1.0]])
MNI_C_SHAPE = (153, 103, 84)
MNISYM_C_AFFINE = np.array([[1.0, 0, 0, -76.0], [0, 1.0, 0, -103.0], [0, 0, 1.0, -70.0], [0, 0, 0, 1.0]])
MNISYM_C_SHAPE = (153, 100, 79)
SUIT_AFFINE = np.array([[1.0, 0, 0, -70.0], [0, 1.0, 0, -100.0], [0, 0, 1.0, -75.0], [0, 0, 0, 1.0]])
SUIT_SHAPE = (141, 95, 87)
SUIT_LAS_AFFINE = np.array([[-1.0, 0, 0, 70.0], [0, 1.0, 0, -100.0], [0, 0, 1.0, -75.0], [0, 0, 0, 1.0]])

TARGET_SHAPE = (12, 14, 16)          # stand-in for the QSIRecon 2009cAsym 1 mm grid
TARGET_AFFINE = np.array([[1.0, 0, 0, -6.0], [0, 1.0, 0, -7.0], [0, 0, 1.0, -8.0], [0, 0, 0, 1.0]])


def write_nifti(path: Path, affine, shape, fill: int = 1, dtype=np.uint8) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.full(shape, fill, dtype=dtype)
    nib.save(nib.Nifti1Image(data, affine), str(path))
