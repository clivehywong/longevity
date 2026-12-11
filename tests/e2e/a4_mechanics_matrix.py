"""A4 mechanics sample matrix (plain data, no Streamlit import).

Kept separate from ``a4_mechanics_fixture.py`` so tests can import the matrix
without executing a Streamlit script module.
"""

from __future__ import annotations

#: Three representative A3 page families.
FAMILIES: tuple[str, ...] = ("data-ingest", "data-qc", "fmri-preprocessing")

#: Page-family documentation keys (rendered as caption/expander text).
FAMILY_DOC_KEYS: dict[str, str] = {
    "data-ingest": "page.ingest",
    "data-qc": "page.qc",
    "fmri-preprocessing": "page.preprocessing",
}

#: (control type, canonical help key, widget label).
#: Each canonical key was chosen because its tooltip genuinely describes the
#: interaction that widget performs.
WIDGET_SPECS: tuple[tuple[str, str, str], ...] = (
    ("button", "control.rescan", "Rescan"),
    ("text_input", "gating.provide_decision_reason", "Reason (required)"),
    ("selectbox", "admin.reset_defaults", "Reset mode"),
    ("slider", "gating.auto_exclude_threshold", "Auto-exclude threshold"),
)

RESET_MODES: tuple[str, ...] = ("Keep current values", "Reset to defaults")
