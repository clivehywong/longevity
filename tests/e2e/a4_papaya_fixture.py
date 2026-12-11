"""A4 production Papaya spike fixture (Track A, stage A4).

Calls the **real** ``render_papaya_viewer_streamlit`` from
``neuconn_app/utils/papaya_wrapper.py`` with tiny synthetic background and
overlay NIfTIs and ``live_controls=True``. It does **not** reimplement any
wrapper markup: the iframe HTML, the live-control markup and the redraw script
all come from production code.

Only the identity viewer uses live mode in production
(``neuconn_app/pages_ingest/06_verify_identity.py``); ``tests/test_a4_static.py``
asserts that scope.

The synthetic volumes are generated into a temporary directory at import time
and contain no real subject data.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import numpy as np
import streamlit as st

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))

from utils.papaya_wrapper import render_papaya_viewer_streamlit  # noqa: E402

st.set_page_config(page_title="A4 Papaya live-controls spike", layout="wide")

#: Incremented once per Streamlit script run. Live-control interactions happen
#: inside the iframe and must NOT increment this.
st.session_state["a4_outer_reruns"] = st.session_state.get("a4_outer_reruns", 0) + 1

#: A deliberate outer-rerun trigger. Whether an outer rerun rebuilds the iframe
#: (and therefore resets iframe-local state) is NON-DETERMINISTIC on Streamlit
#: 1.51.0; the test records the observed outcome rather than asserting one.
if st.button("Force outer rerun", key="a4_force_rerun"):
    st.session_state["a4_forced_reruns"] = (
        st.session_state.get("a4_forced_reruns", 0) + 1
    )


@st.cache_data
def _synthetic_volumes() -> tuple[str, str]:
    """Create tiny synthetic background + overlay NIfTI files."""
    import nibabel as nib

    directory = Path(tempfile.mkdtemp(prefix="a4_papaya_"))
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

st.title("A4 Papaya live-controls spike")
st.caption(
    "Synthetic volumes only. Production wrapper, live_controls=True."
)

render_papaya_viewer_streamlit(
    brain_map_path=background_path,
    title="Synthetic live-controls viewer",
    overlays=[overlay_path],
    colormap="Grayscale",
    overlay_colormaps=["Overlay (Positives)"],
    overlay_alpha=0.7,
    height=480,
    key="a4spike",
    live_controls=True,
)

st.caption(f"outer_reruns={st.session_state['a4_outer_reruns']}")
st.caption(f"forced_reruns={st.session_state.get('a4_forced_reruns', 0)}")
