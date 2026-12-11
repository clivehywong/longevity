"""Papaya help rollout fixture page.

Renders the **real** ``render_papaya_viewer_streamlit`` with
``live_controls=False`` and an overlay, which is the only configuration in which
the four Streamlit viewer controls (threshold min, threshold max, opacity,
background colormap) are drawn. Tiny synthetic volumes only.

This page is deliberately separate from ``a4_papaya_fixture.py`` so the existing
live-controls no-reload, local-interception and no-escaped-request assertions
keep observing exactly one viewer.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import numpy as np
import streamlit as st

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.papaya_wrapper import render_papaya_viewer_streamlit  # noqa: E402


@st.cache_data
def _synthetic_volumes() -> tuple[str, str]:
    """Create tiny synthetic background + overlay NIfTI files."""
    import nibabel as nib

    directory = Path(tempfile.mkdtemp(prefix="b1_papaya_"))
    rng = np.random.default_rng(seed=1455)

    background = directory / "synthetic_background.nii.gz"
    overlay = directory / "synthetic_overlay.nii.gz"

    nib.save(
        nib.Nifti1Image(
            rng.random((12, 12, 12), dtype=np.float32) * 10.0, np.eye(4)
        ),
        str(background),
    )
    nib.save(
        nib.Nifti1Image(
            rng.random((12, 12, 12), dtype=np.float32) * 5.0, np.eye(4)
        ),
        str(overlay),
    )
    return str(background), str(overlay)


background_path, overlay_path = _synthetic_volumes()

st.title("B1 Papaya help rollout")
st.caption(
    "Synthetic volumes only. Production wrapper, live_controls=False."
)

render_papaya_viewer_streamlit(
    brain_map_path=background_path,
    title="Synthetic Streamlit-controls viewer",
    overlays=[overlay_path],
    colormap="Grayscale",
    overlay_colormaps=["Overlay (Positives)"],
    overlay_alpha=0.7,
    height=320,
    key="b1papaya",
    live_controls=False,
)
