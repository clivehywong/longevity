"""A4 synthetic mechanics fixture (Track A, stage A4).

A SMALL control-type x page-family sample matrix used to record actual
Streamlit 1.51.0 widget mechanics. It is deliberately small: three
representative page families x four control types, plus one disabled variant
per family.

All help text comes from ``neuconn_app/utils/ui_help.py`` (the A3 canonical
source). Nothing here is production content and nothing here is a rollout.

Rules this fixture encodes (and the tests assert):

* Canonical ``tooltip`` text is passed as the native ``help=`` argument.
* Consequence and recovery text are rendered **inline and always visible**
  (``st.caption``), so a disabled control still explains itself even if the
  native tooltip is unavailable.
* Documentation links live in a caption/expander, never in tooltip Markdown.
"""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))

from utils import ui_help  # noqa: E402

from tests.e2e.a4_mechanics_matrix import (  # noqa: E402
    FAMILIES,
    FAMILY_DOC_KEYS,
    RESET_MODES,
    WIDGET_SPECS,
)

st.set_page_config(page_title="A4 mechanics fixture", layout="wide")

#: Incremented once per Streamlit script run. A live-control interaction that
#: does not rerun the outer script must leave this unchanged.
st.session_state["a4_outer_reruns"] = st.session_state.get("a4_outer_reruns", 0) + 1

st.title("A4 mechanics fixture")
st.caption(
    "Synthetic Streamlit mechanics matrix. Not production content; no rollout."
)


def _render_widget(
    widget: str, label: str, help_key: str, state_key: str, disabled: bool
) -> None:
    help_text = ui_help.resolve_tooltip(help_key)
    if widget == "button":
        st.button(label, help=help_text, key=f"{state_key}_btn", disabled=disabled)
    elif widget == "text_input":
        st.text_input(label, help=help_text, key=f"{state_key}_txt", disabled=disabled)
    elif widget == "selectbox":
        st.selectbox(
            label,
            RESET_MODES,
            help=help_text,
            key=f"{state_key}_sel",
            disabled=disabled,
        )
    elif widget == "slider":
        st.slider(
            label,
            min_value=0.0,
            max_value=10.0,
            value=2.0,
            step=0.5,
            help=help_text,
            key=f"{state_key}_sld",
            disabled=disabled,
        )
    else:  # pragma: no cover - guarded by WIDGET_SPECS
        raise ValueError(f"unsupported widget type: {widget}")


for family in FAMILIES:
    doc_key = FAMILY_DOC_KEYS[family]
    with st.expander(f"Family: {family}", expanded=True):
        st.caption(f"page family: {family}")

        for widget, help_key, label in WIDGET_SPECS:
            st.markdown(f"#### {family} / {widget}")
            _render_widget(
                widget,
                label,
                help_key,
                f"{family}_{widget}",
                disabled=False,
            )

            # Always-visible inline consequence + recovery. This must remain
            # readable even when the control above is disabled.
            st.caption(
                f"Consequence: {ui_help.resolve_consequence(help_key)} "
                f"Recovery: {ui_help.resolve_recovery(help_key)}"
            )

        # Disabled variant: the inline explanation must still be visible.
        st.markdown(f"#### {family} / disabled button")
        _render_widget(
            "button",
            "Rescan",
            "control.rescan",
            f"{family}_disabled",
            disabled=True,
        )
        st.caption(
            f"Consequence: {ui_help.resolve_consequence('control.rescan')} "
            f"Recovery: {ui_help.resolve_recovery('control.rescan')}"
        )

        # Documentation link: caption/expander text only, never tooltip Markdown.
        st.caption(ui_help.resolve_documentation(doc_key))

st.caption(f"outer_reruns={st.session_state['a4_outer_reruns']}")
