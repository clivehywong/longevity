"""
Papaya Viewer Streamlit Wrapper

Interactive NIfTI viewer component using Papaya.js, served via a lightweight
background HTTP file server so Papaya can load files with standard XHR instead
of unreliable base64 data URIs.

Usage::

    from utils.papaya_wrapper import render_papaya_viewer_streamlit

    render_papaya_viewer_streamlit(
        brain_map_path="/abs/path/to/T1w.nii.gz",
        overlays=["/abs/path/to/alff.nii.gz"],
        colormap="Grayscale",
        overlay_colormaps=["Overlay (Positives)"],
    )
"""

import base64
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import nibabel as nib
import numpy as np
import streamlit as st

from utils import ui_help

logger = logging.getLogger(__name__)

# Built-in Papaya color table names
PAPAYA_LUTS = [
    "Grayscale",
    "Spectrum",
    "Overlay (Positives)",
    "Overlay (Negatives)",
    "Hot-and-Cold",
    "Gold",
    "Red Overlay",
    "Green Overlay",
    "Blue Overlay",
]

# ============================================================================
# Pinned Papaya assets (Track A, stage A4)
# ============================================================================
#
# These URLs were previously ``@master``, which is mutable: the viewer could
# change under us without any code change. They are now pinned to an immutable
# upstream commit so the served library is reproducible.
#
# Evidence for this pin (recorded for reviewers, not re-derived at runtime):
#   * upstream commit c371318f9c1447abfc8a3f1a597b15e0dcd8e71a
#   * that build reports PAPAYA_BUILD_NUM = 1455
#   * the locally vendored assets used for offline/CI interception match it:
#       tests/e2e/fixtures/papaya.js
#         sha256 d675557ad9d9ce47d3d11a60c6e6f12cab2809c7be881d5b0fa1b549bc10b692
#       tests/e2e/fixtures/papaya.css
#         sha256 71517f2cb9a3f55c2c7220b9b68aec6baf5255f15422b994bff0a569b6c2c704
#
# ``@master`` must never be reintroduced; tests/test_a4_static.py enforces this.
PAPAYA_PINNED_COMMIT = "c371318f9c1447abfc8a3f1a597b15e0dcd8e71a"
PAPAYA_PINNED_BUILD_NUM = "1455"
PAPAYA_ASSET_BASE = (
    f"https://cdn.jsdelivr.net/gh/rii-mango/Papaya@{PAPAYA_PINNED_COMMIT}"
    "/release/current/standard"
)
PAPAYA_JS_URL = f"{PAPAYA_ASSET_BASE}/papaya.js"
PAPAYA_CSS_URL = f"{PAPAYA_ASSET_BASE}/papaya.css"


# ============================================================================
# NIfTI stats (for info display only — no longer used for image loading)
# ============================================================================

@st.cache_data
def get_nifti_stats(
    file_path: str,
    file_size: int | None = None,
    file_mtime_ns: int | None = None,
) -> Dict[str, Any]:
    """Return NIfTI statistics, with optional rebuild-aware cache identity."""

    del file_size, file_mtime_ns
    try:
        img = nib.load(file_path)
        data = img.get_fdata()
        valid = data[np.isfinite(data)]
        if len(valid) == 0:
            return {"shape": data.shape, "min": 0, "max": 1, "mean": 0, "nonzero_voxels": 0}
        return {
            "shape": data.shape,
            "min": float(np.min(valid)),
            "max": float(np.max(valid)),
            "mean": float(np.mean(valid)),
            "nonzero_voxels": int(np.count_nonzero(valid)),
        }
    except Exception as exc:
        logger.error("Error reading NIfTI stats for %s: %s", file_path, exc)
        return {"shape": (0, 0, 0), "min": 0, "max": 1, "mean": 0, "nonzero_voxels": 0}


# ============================================================================
# HTML generation — proper Papaya JS array params API
# ============================================================================


def _live_controls_markup(container_id: str, controls: Dict[str, Any]) -> Tuple[str, str]:
    """Build iframe-local controls that redraw Papaya without a Streamlit rerun."""

    specs = [
        ("background_min", "Background min", 0.0, controls["background_data_max"]),
        ("background_max", "Background max", 0.0, controls["background_data_max"]),
        ("overlay_min", "Overlay min", 0.0, controls["overlay_data_max"]),
        ("overlay_max", "Overlay max", 0.0, controls["overlay_data_max"]),
        ("overlay_alpha", "Overlay opacity", 0.0, 1.0),
    ]
    fields = []
    ids = {}
    for key, label, minimum, maximum in specs:
        element_id = f"{container_id}_{key}"
        ids[key] = element_id
        value = float(controls[key])
        step = 0.05 if key == "overlay_alpha" else max(float(maximum) / 100, 0.01)
        fields.append(
            f"<label for='{element_id}'>{label}</label>"
            f"<input id='{element_id}' type='range' min='{minimum:g}' "
            f"max='{float(maximum):g}' step='{step:g}' value='{value:g}' />"
            f"<output id='{element_id}_value'>{value:.2f}</output>"
        )
    lut_options = "".join(
        f"<option value='{json.dumps(lut)[1:-1]}'{' selected' if lut == controls['background_lut'] else ''}>{lut}</option>"
        for lut in controls["background_lut_options"]
    )
    lut_id = f"{container_id}_background_lut"
    toggle_id = f"{container_id}_overlay_visible"
    html = f"""
<div class='papaya-live-controls'>
  <div class='papaya-live-grid'>{''.join(fields)}</div>
  <label for='{lut_id}'>Background colormap</label>
  <select id='{lut_id}'>{lut_options}</select>
  <label for='{toggle_id}'><input id='{toggle_id}' type='checkbox' checked /> Show overlay</label>
  <span class='papaya-live-note'>Changes redraw in place; no image reload.</span>
</div>
"""
    ids["background_lut"] = lut_id
    ids["overlay_visible"] = toggle_id
    script = """
(function() {
  var ids = __CONTROL_IDS__;
  function currentViewer() {
    if (typeof papayaContainers === 'undefined' || !papayaContainers.length) return null;
    var viewer = papayaContainers[0].viewer;
    return viewer && viewer.initialized ? viewer : null;
  }
  function value(key) {
    return Number(document.getElementById(ids[key]).value);
  }
  function output(key) {
    document.getElementById(ids[key] + '_value').textContent = value(key).toFixed(2);
  }
  function redraw() {
    var viewer = currentViewer();
    if (!viewer) return;
    var background = viewer.screenVolumes[0];
    var overlay = viewer.screenVolumes[1];
    var bgMin = value('background_min');
    var bgMax = value('background_max');
    var ovMin = value('overlay_min');
    var ovMax = value('overlay_max');
    if (bgMin > bgMax) {
      bgMin = bgMax;
      document.getElementById(ids.background_min).value = bgMin;
    }
    if (ovMin > ovMax) {
      ovMin = ovMax;
      document.getElementById(ids.overlay_min).value = ovMin;
    }
    background.setScreenRange(bgMin, bgMax);
    if (overlay) {
      overlay.setScreenRange(ovMin, ovMax);
      overlay.alpha = value('overlay_alpha');
      overlay.hidden = !document.getElementById(ids.overlay_visible).checked;
    }
    ['background_min', 'background_max', 'overlay_min', 'overlay_max', 'overlay_alpha'].forEach(output);
    viewer.drawViewer(true, false);
  }
  ['background_min', 'background_max', 'overlay_min', 'overlay_max', 'overlay_alpha'].forEach(function(key) {
    document.getElementById(ids[key]).addEventListener('input', redraw);
  });
  document.getElementById(ids.overlay_visible).addEventListener('change', redraw);
  document.getElementById(ids.background_lut).addEventListener('change', function() {
    var viewer = currentViewer();
    if (viewer) viewer.screenVolumes[0].changeColorTable(viewer, this.value);
  });
})();
""".replace("__CONTROL_IDS__", json.dumps(ids))
    return html, script


def _create_papaya_html(
    images: List[str],
    image_options: Optional[Dict[str, Dict]] = None,
    global_options: Optional[Dict] = None,
    height: int = 600,
    container_id: str = "papayaViewer",
    encoded_images: Optional[List[Tuple[str, str]]] = None,
    controls: Optional[Dict[str, Any]] = None,
) -> str:
    """Generate Papaya viewer HTML using the official JavaScript array params API.

    Args:
        images: Ordered list of image filenames (used as keys in params).
            When *encoded_images* is supplied these are "virtual" filenames
            that do not need to be real URLs — Papaya matches them by position
            to the JS variable names in ``params["encodedImages"]``.
        image_options: ``{filename: {lut, alpha, minPercent, …}}``.
        global_options: Papaya global params such as ``showOrientation``.
        height: Viewer height in pixels.
        container_id: HTML element ID for the Papaya container.
        encoded_images: List of ``(js_varname, base64_data)`` tuples.
            If provided, the data is embedded directly in the page as JS
            variables — no XHR/file-server required (works over SSH tunnels).
    """
    lines: List[str] = [
        "    var params = [];",
    ]

    if encoded_images:
        # encodedImages API: list of variable NAME strings — Papaya reads window[name]
        # IMPORTANT: do NOT also set params["images"] — loadNextImage checks images FIRST
        # and never reaches encodedImages if images is present (even as empty array).
        varnames = [vn for vn, _ in encoded_images]
        lines.append(f"    params[\"encodedImages\"] = {json.dumps(varnames)};")
        for fname, opts in (image_options or {}).items():
            lines.append(f"    params[{json.dumps(fname)}] = {json.dumps(opts)};")
    else:
        lines.append(f"    params[\"images\"] = {json.dumps(images)};")
        for fname, opts in (image_options or {}).items():
            lines.append(f"    params[{json.dumps(fname)}] = {json.dumps(opts)};")

    for key, val in (global_options or {}).items():
        lines.append(f"    params[{json.dumps(key)}] = {json.dumps(val)};")
    # No explicit addViewer() — Papaya auto-initializes from the global `params`
    # variable when its script loads and finds the .papaya div.

    params_block = "\n".join(lines)

    # Declare base64 JS variables before the params block
    var_decls = ""
    if encoded_images:
        var_decls = "\n".join(
            f'var {vn} = "{data}";' for vn, data in encoded_images
        ) + "\n"
    controls_html = ""
    controls_script = ""
    if controls:
        controls_html, controls_script = _live_controls_markup(container_id, controls)

    return f"""<!DOCTYPE html>
<html>
<head>
<script src="{PAPAYA_JS_URL}"></script>
<link rel="stylesheet" href="{PAPAYA_CSS_URL}">
<style>
  body {{ margin: 0; padding: 0; background: #000; }}
  .papaya {{ width: 100%; height: {height}px; }}
  .papaya-live-controls {{ background: #111; color: #eee; padding: 8px; font: 12px sans-serif; }}
  .papaya-live-grid {{ display: grid; grid-template-columns: 110px minmax(100px, 1fr) 55px; gap: 4px 8px; align-items: center; }}
  .papaya-live-controls input[type='range'] {{ width: 100%; }}
  .papaya-live-controls select {{ margin: 4px 8px 0 0; max-width: 220px; }}
  .papaya-live-note {{ color: #aaa; }}
</style>
</head>
<body>
{controls_html}
<div id="{container_id}" class="papaya" data-params="params"></div>
<script>
{var_decls}{params_block}
</script>
<script>{controls_script}</script>
</body>
</html>"""


# ============================================================================
# File encoding (replaces file server — works over SSH tunnels)
# ============================================================================

@st.cache_data(max_entries=20, ttl=3600)
def _load_nifti_b64(file_path: str, file_size: int, file_mtime_ns: int) -> str:
    """Base64-encode a NIfTI file, invalidating cache entries after rebuilds."""

    # Size/mtime are cache identity inputs even though the bytes are not read here.
    del file_size, file_mtime_ns
    with open(file_path, "rb") as fh:
        return base64.b64encode(fh.read()).decode("ascii")


# ============================================================================
# Session-state helpers
# ============================================================================

def _init_state(prefix: str, colormap: str, ov_alpha: float,
                ov_min: float, ov_max: float) -> None:
    # Keys use _val suffix to avoid collision with old int-based keys
    defaults = {
        f"{prefix}_colormap": colormap,
        f"{prefix}_ov_alpha": ov_alpha,
        f"{prefix}_ov_min_val": ov_min,
        f"{prefix}_ov_max_val": ov_max,
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


# ============================================================================
# Main component
# ============================================================================

def render_papaya_viewer_streamlit(
    brain_map_path: str,
    title: str = "",
    overlays: Optional[List[str]] = None,
    colormap: str = "Grayscale",
    overlay_colormaps: Optional[List[str]] = None,
    overlay_alpha: float = 0.7,
    overlay_min: Optional[float] = None,   # actual value; None → auto (20% of imageMax)
    overlay_max: Optional[float] = None,   # actual value; None → auto (imageMax)
    overlay_mode: str = "positive",        # "positive" | "bidirectional" (future)
    height: int = 600,
    key: Optional[str] = None,
    enable_export: bool = False,
    show_info: bool = False,
    serve_dir: Optional[str] = None,
    background_min: Optional[float] = None,
    background_max: Optional[float] = None,
    live_controls: bool = False,
    **_kwargs,  # absorb deprecated overlay_min_pct/overlay_max_pct
) -> Dict[str, Any]:
    """Render a Papaya NIfTI viewer in Streamlit.

    NIfTI files are base64-encoded and embedded directly in the HTML page
    via Papaya's ``encodedImages`` API.  This avoids the need for an
    auxiliary file server and works over SSH tunnels.

    Args:
        brain_map_path: Background NIfTI image (local path).
        title: Optional section heading.
        overlays: Overlay NIfTI images (local paths).
        colormap: Papaya LUT name for the background image.
        overlay_colormaps: Per-overlay Papaya LUT names.
        overlay_alpha: Initial opacity for overlays (0–1).
        overlay_min: Initial lower threshold in actual image units (None → 20% of imageMax).
        overlay_max: Initial upper threshold in actual image units (None → imageMax).
        background_min: Optional initial background window minimum in image units.
        background_max: Optional initial background window maximum in image units.
        overlay_mode: ``"positive"`` (default) for ALFF/ReHo-style maps; ``"bidirectional"``
            for z-scores/t-stats with both positive and negative values (future).
        height: Viewer height in pixels.
        key: Streamlit component key / session-state prefix.
        enable_export: Unused; kept for API compatibility.
        show_info: Show NIfTI stats beneath the controls.
        serve_dir: Unused; kept for API compatibility.
    """
    if title:
        st.markdown(f"### {title}")

    prefix = key or "papaya"

    # Read overlay image stats upfront so slider range and defaults are data-driven.
    # get_nifti_stats is cached, so this is cheap after the first call.
    img_max = 1.0
    img_min = 0.0
    if overlays:
        overlay_path = Path(overlays[0])
        stat = overlay_path.stat()
        ov_stats = get_nifti_stats(
            str(overlay_path), stat.st_size, stat.st_mtime_ns
        )
        img_max = max(float(ov_stats.get("max", 1.0)), 1e-6)
        img_min = float(ov_stats.get("min", 0.0))

    default_ov_min = overlay_min if overlay_min is not None else round(img_max * 0.2, 2)
    default_ov_max = overlay_max if overlay_max is not None else img_max
    control_max = max(
        img_max, float(default_ov_min), float(default_ov_max), 1e-6
    )

    _init_state(prefix, colormap, overlay_alpha, default_ov_min, default_ov_max)
    control_max = max(
        control_max,
        float(st.session_state[f"{prefix}_ov_min_val"]),
        float(st.session_state[f"{prefix}_ov_max_val"]),
    )

    with st.expander("About this helper", expanded=False):
        st.caption(
            "The threshold, opacity and colormap widgets below are Streamlit "
            "controls: they belong to the app, and their values are held in "
            "Streamlit session state."
        )
        st.caption(
            "When live controls are enabled, the threshold and opacity sliders "
            "are drawn inside the viewer iframe instead. Those iframe-local "
            "values are not held in Streamlit session state and are not "
            "guaranteed to persist across a Streamlit rerun."
        )
        st.caption(
            "An outer Streamlit rerun is never evidence of no-reload "
            "behaviour inside the iframe; only an observation made inside the "
            "iframe itself can show that."
        )

    col_main, col_ctrl = st.columns([3, 1])

    # ── Controls ──────────────────────────────────────────────────────────
    with col_ctrl:
        if live_controls:
            st.caption("Use the controls inside the viewer; they redraw without reloading.")
        else:
            st.markdown("**⚙️ Controls**")

        if overlays and not live_controls:
            step = max(round(control_max / 100, 2), 0.01)

            st.markdown("**🌡️ Stat Map**")
            st.session_state[f"{prefix}_ov_min_val"] = st.slider(
                "Threshold Min", 0.0, float(control_max),
                float(st.session_state[f"{prefix}_ov_min_val"]),
                step, format="%.2f",
                key=f"{prefix}_ov_min_sl",
                help=ui_help.resolve_tooltip("control.set_overlay_threshold_min"),
            )
            st.session_state[f"{prefix}_ov_max_val"] = st.slider(
                "Threshold Max", 0.0, float(control_max),
                float(st.session_state[f"{prefix}_ov_max_val"]),
                step, format="%.2f",
                key=f"{prefix}_ov_max_sl",
                help=ui_help.resolve_tooltip("control.set_overlay_threshold_max"),
            )
            st.session_state[f"{prefix}_ov_alpha"] = st.slider(
                "Opacity", 0.0, 1.0,
                st.session_state[f"{prefix}_ov_alpha"], 0.05,
                key=f"{prefix}_ov_alpha_sl",
                help=ui_help.resolve_tooltip("control.set_overlay_opacity"),
            )
            st.markdown("**🧠 Background**")

        cur_cmap = st.session_state[f"{prefix}_colormap"]
        if cur_cmap not in PAPAYA_LUTS:
            cur_cmap = PAPAYA_LUTS[0]
        if not live_controls:
            st.session_state[f"{prefix}_colormap"] = st.selectbox(
                "Colormap",
                PAPAYA_LUTS,
                index=PAPAYA_LUTS.index(cur_cmap),
                key=f"{prefix}_cmap_sel",
                help=ui_help.resolve_tooltip("control.set_background_colormap"),
            )

        if show_info and brain_map_path:
            try:
                stats = get_nifti_stats(brain_map_path)
                st.markdown("**ℹ️ File Info**")
                st.caption(f"Shape: {stats['shape']}")
                st.caption(f"Min: {stats['min']:.2f}")
                st.caption(f"Max: {stats['max']:.2f}")
                st.caption(f"Nonzero: {stats['nonzero_voxels']}")
            except Exception:
                pass

    # ── Viewer ────────────────────────────────────────────────────────────
    with col_main:
        all_paths = [brain_map_path] + (overlays or [])
        encoded_images: List[Tuple[str, str]] = []
        varnames: List[str] = []
        for i, p in enumerate(all_paths):
            vn = f"nii_{prefix.replace('-', '_').replace('.', '_')}_{i}"
            try:
                stat = Path(p).stat()
                data = _load_nifti_b64(str(p), stat.st_size, stat.st_mtime_ns)
            except Exception as exc:
                logger.error("Cannot encode %s: %s", p, exc)
                st.error(f"Cannot load image: {Path(p).name}")
                return {}
            encoded_images.append((vn, data))
            varnames.append(vn)

        image_options: Dict[str, Dict] = {
            varnames[0]: {
                "lut": st.session_state[f"{prefix}_colormap"],
            }
        }
        if live_controls or background_min is not None or background_max is not None:
            background_path = Path(brain_map_path)
            stat = background_path.stat()
            background_stats = get_nifti_stats(
                str(background_path), stat.st_size, stat.st_mtime_ns
            )
            background_data_max = max(
                float(background_stats.get("max", 1.0)), 1e-6
            )
            if background_min is not None:
                image_options[varnames[0]]["minPercent"] = (
                    float(background_min) / background_data_max
                )
            if background_max is not None:
                image_options[varnames[0]]["maxPercent"] = (
                    float(background_max) / background_data_max
                )

        ov_cmaps = overlay_colormaps or (["Overlay (Positives)"] * len(overlays or []))
        for idx, (ov_path, ov_lut) in enumerate(zip(overlays or [], ov_cmaps)):
            vn = varnames[1 + idx]
            ov_min_val = float(st.session_state[f"{prefix}_ov_min_val"])
            ov_max_val = float(st.session_state[f"{prefix}_ov_max_val"])
            # Papaya's minPercent/maxPercent are FRACTIONS (0–1), not percentages:
            #   screenMin = imageMax * minPercent
            #   screenMax = imageMax * maxPercent
            image_options[vn] = {
                "lut": ov_lut,
                "alpha": float(st.session_state[f"{prefix}_ov_alpha"]),
                "minPercent": ov_min_val / img_max,
                "maxPercent": ov_max_val / img_max,
            }

        container_id = prefix.replace("-", "_").replace(".", "_")
        controls = None
        if live_controls and overlays:
            controls = {
                "background_min": (
                    float(background_min) if background_min is not None else 0.0
                ),
                "background_max": (
                    float(background_max)
                    if background_max is not None
                    else background_data_max
                ),
                "overlay_min": float(st.session_state[f"{prefix}_ov_min_val"]),
                "overlay_max": float(st.session_state[f"{prefix}_ov_max_val"]),
                "overlay_alpha": float(st.session_state[f"{prefix}_ov_alpha"]),
                "background_data_max": background_data_max,
                "overlay_data_max": control_max,
                "background_lut": st.session_state[f"{prefix}_colormap"],
                "background_lut_options": PAPAYA_LUTS,
            }
        html = _create_papaya_html(
            images=[],
            image_options=image_options,
            global_options={
                "showOrientation": True,
                **({"kioskMode": True} if controls else {}),
            },
            height=height,
            container_id=container_id,
            encoded_images=encoded_images,
            controls=controls,
        )
        st.components.v1.html(
            html,
            height=height + (320 if controls else 30),
            scrolling=controls is not None,
        )

    return {
        "colormap": st.session_state[f"{prefix}_colormap"],
        "overlay_alpha": st.session_state[f"{prefix}_ov_alpha"],
        "overlay_min": st.session_state[f"{prefix}_ov_min_val"],
        "overlay_max": st.session_state[f"{prefix}_ov_max_val"],
    }


# ============================================================================
# Convenience helpers (kept for backward compatibility)
# ============================================================================

def load_nifti_as_base64(file_path: str) -> str:
    """Load NIfTI bytes as base64, including rebuild metadata in cache identity."""

    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"NIfTI file not found: {file_path}")
    stat = path.stat()
    return _load_nifti_b64(str(path), stat.st_size, stat.st_mtime_ns)


def render_atlas_comparison(
    atlases: Dict[str, str],
    brain_template_path: Optional[str] = None,
    height: int = 600,
) -> None:
    """Render multiple atlases in tabs (kept for backward compatibility)."""
    tabs = st.tabs(list(atlases.keys()))
    for tab, (atlas_name, atlas_path) in zip(tabs, atlases.items()):
        with tab:
            render_papaya_viewer_streamlit(
                brain_map_path=brain_template_path or atlas_path,
                overlays=[atlas_path] if brain_template_path else None,
                title=atlas_name,
                height=height,
                key=f"atlas_{atlas_name.replace(' ', '_')}",
            )


def get_available_atlases() -> Dict[str, str]:
    """Get dictionary of available atlases in the project."""
    atlas_base = Path(__file__).resolve().parents[2] / "atlases"
    atlases: Dict[str, str] = {}
    if (atlas_base / "difumo256.nii").exists():
        atlases["DiFuMo 256"] = str(atlas_base / "difumo256.nii")
    schaefer = atlas_base / "schaefer200_7net.nii"
    if schaefer.exists():
        atlases["Schaefer 200"] = str(schaefer)
    return atlases


