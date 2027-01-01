#!/usr/bin/env python
"""A3 UI help registries: discovery, generation and checking.

Discovers every actionable Streamlit control across the A1 canonical scope
(custom routes + NATIVE routes + reviewed shared renderers) by static AST
analysis, classifies high-risk controls with deterministic text rules, and
maintains three committed machine-readable registries under
``neuconn_app/config/ui_help/``:

* ``page_registry.json``       -- exactly the A1 registered pages.
* ``high_risk_actions.json``   -- destructive / admin / gating / side-effect
  controls with exact anchors and required canonical keys.
* ``exception_registry.json``  -- exact anchored exceptions with per-family
  ratchet limits.

Usage
-----
    python script/ui_help_registry.py --write   # regenerate registries
    python script/ui_help_registry.py --check   # verify (CI)
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT / "script"))

BASELINE = REPO_ROOT / "docs" / "developer" / "ui-page-inventory.json"
REGISTRY_DIR = REPO_ROOT / "neuconn_app" / "config" / "ui_help"

PAGE_REGISTRY = REGISTRY_DIR / "page_registry.json"
HIGH_RISK_REGISTRY = REGISTRY_DIR / "high_risk_actions.json"
EXCEPTION_REGISTRY = REGISTRY_DIR / "exception_registry.json"

SCHEMA_VERSION = "1.0.0"
STAGE = "A3"
REVIEWER = "builder-reviewer"

#: Streamlit widgets that are actionable controls.
#: Widgets that provably reject ``help=`` on the installed Streamlit 1.51.0
#: (``DataEditorMixin.data_editor() got an unexpected keyword argument 'help'``).
#: For these, an always-visible canonical ``inline_guidance`` caption immediately
#: preceding the control counts as canonical coverage.
HELP_INCAPABLE_WIDGETS = frozenset({"data_editor"})

ACTIONABLE_WIDGETS = frozenset(
    {
        "button", "form_submit_button", "download_button", "checkbox", "toggle",
        "radio", "selectbox", "multiselect", "text_input", "text_area",
        "number_input", "slider", "select_slider", "file_uploader",
        "date_input", "time_input", "color_picker",
        # Added in the A3 review repair: both are user-actionable controls that
        # were previously invisible to discovery.
        "data_editor", "link_button",
    }
)

#: Calls that return a Streamlit ``DeltaGenerator`` (a container-ish object
#: whose own methods can create widgets).  A widget call is only discovered when
#: its receiver provably resolves to ``st``, ``st.sidebar`` or one of these.
DELTA_GENERATOR_FACTORIES = frozenset(
    {
        "columns", "tabs", "container", "form", "expander",
        "sidebar", "empty", "popover",
    }
)

#: ``with`` blocks whose first argument is a user-visible caption.  Only these
#: contribute context evidence.
WITH_LABEL_FACTORIES = frozenset({"expander", "popover"})

#: Widget-name evidence.  A ``download_button`` is a browser download by
#: definition, even when its label is a dynamic string with no "download" word.
WIDGET_EVIDENCE: dict[str, str] = {
    "download_button": "download",
}

#: Page-internal helper modules that are **explicitly reviewed A3 shared helper
#: sources**.  They are imported by in-scope A1 routes and render their own
#: Streamlit controls, so leaving them out would silently undercount discovery.
#: These are deliberately separate from A1's two app-level shared renderers and
#: A1 is not edited.
A3_SHARED_HELPER_SOURCES: tuple[dict[str, Any], ...] = (
    {
        "id": "shared-helper:matrix_renderer",
        "source_path": "neuconn_app/utils/matrix_renderer.py",
        "role": "page-internal-helper",
        "documentation_key": "page.shared_helper",
        # The only importer was the retired native demo page, which was
        # DELETED in the retired-script cleanup (neuconn_app/legacy_pages no
        # longer exists). It is not retained for redesign.
        "imported_by": [],
        "review": (
            "Renders the correlation-matrix heatmap / network-graph controls "
            "(threshold, colormap, sorting, layout, labels, auto-scale, export "
            "format) plus a browser download button. Reviewed: the only side "
            "effect is a browser download; nothing is written to disk or to the "
            "cluster."
        ),
    },
    {
        "id": "shared-helper:xcpd_qc",
        "source_path": "neuconn_app/utils/xcpd_qc.py",
        "role": "page-internal-helper",
        "documentation_key": "page.shared_helper",
        "imported_by": [
            "neuconn_app/pages_fmri/preprocessing/06_xcpd_pipeline.py",
            "neuconn_app/pages_fmri/preprocessing/07_xcpd_qc_reports.py",
        ],
        "review": (
            "Renders the post-XCP-D QC panel: three cluster-to-local download "
            "buttons (dl_fc_hpc / dl_fc_gsr_hpc / dl_ec_hpc), the QC gate "
            "approval submit and a browser download of the QC HTML report. "
            "Reviewed: this is why the XCP-D QC reports page is not read-only."
        ),
    },
    {
        "id": "shared-helper:papaya_wrapper",
        "source_path": "neuconn_app/utils/papaya_wrapper.py",
        "role": "page-internal-helper",
        "documentation_key": "page.shared_helper",
        "imported_by": [
            "neuconn_app/pages_connectivity/01_fALFF_ReHo.py",
            "neuconn_app/pages_ingest/02_review_commit.py",
            "neuconn_app/pages_ingest/06_verify_identity.py",
        ],
        "review": (
            "Renders the Papaya viewer overlay controls (threshold min/max, "
            "opacity, colormap). Reviewed: display-only; the module reads NIfTI "
            "files and writes nothing."
        ),
    },
    {
        "id": "shared-helper:connectivity_viewer",
        "source_path": "neuconn_app/utils/connectivity_viewer.py",
        "role": "page-internal-helper",
        "documentation_key": "page.shared_helper",
        "imported_by": [
            "neuconn_app/pages_connectivity/01_fALFF_ReHo.py",
            "neuconn_app/pages_connectivity/02_Seed_Connectivity.py",
            "neuconn_app/pages_connectivity/03_Group_Seed_Connectivity.py",
            "neuconn_app/pages_connectivity/04_Group_Results_Summary.py",
            "neuconn_app/pages_connectivity/network_connectivity.py",
        ],
        "review": (
            "Renders the shared pipeline / subject / session pickers used by "
            "every connectivity viewer page. Reviewed: navigation selectors "
            "only; no side effect."
        ),
    },
    {
        "id": "shared-helper:group_voxel_builder_ui",
        "source_path": "neuconn_app/utils/group_voxel_builder_ui.py",
        "role": "page-internal-helper",
        "documentation_key": "page.shared_helper",
        "imported_by": [
            "neuconn_app/pages_connectivity_submit/04_submit_group_stats.py",
        ],
        "review": (
            "Renders the structured custom voxelwise group-model builder: map "
            "family / pipeline / seed selection, participant metadata path, "
            "response unit, estimator, inference, group factor, ordered session "
            "pair, fixed main effects, per-covariate temporal scope and "
            "constancy, baseline covariate, named contrasts, output directory, "
            "read-only allowed derivatives root, mask, non-finite policy, the "
            "'Replace an existing run' checkbox, voxel chunk size, pTFCE "
            "directions, the 'Validate and preview' button and the 'Run "
            "locally' button. Reviewed: 'Replace an existing run' deletes the "
            "run's own known artifacts inside the confined run directory and "
            "'Run locally' writes a run directory and starts the configured "
            "external programs; both are registered as high-risk actions with "
            "an always-visible consequence / recovery caption."
        ),
    },
    {
        "id": "shared-helper:group_custom_run_results",
        "source_path": "neuconn_app/utils/group_custom_run_results.py",
        "role": "page-internal-helper",
        "documentation_key": "page.shared_helper",
        "imported_by": [
            "neuconn_app/pages_connectivity/04_Group_Results_Summary.py",
        ],
        "review": (
            "Renders the read-only custom voxel run panel: a run selector plus "
            "metadata display (statistic, df, cohort counts, failure counts, "
            "correction scope). Reviewed: display-only; the module reads run "
            "metadata and writes nothing."
        ),
    },
    {
        "id": "shared-helper:guide_launcher",
        "source_path": "neuconn_app/utils/guide_launcher.py",
        "role": "page-internal-helper",
        "documentation_key": "page.shared_helper",
        "imported_by": [
            "neuconn_app/pages_connectivity/00_Functional_Analysis_Guide.py",
            "neuconn_app/pages_fmri/preprocessing/08_preprocessing_guide.py",
        ],
        "review": (
            "Renders the read-only launcher for the two published functional "
            "guides: an 'About this helper' expander, a missing-artifact error "
            "and one link_button that opens the static guide in a new browser "
            "tab. Reviewed: the caller passes a guide id that is resolved "
            "through an exact registry, so no path, query parameter or session "
            "value can select an arbitrary file; the module reads no project "
            "data and writes nothing, and the link is built from "
            "st.context.url so a configured baseUrlPath is preserved."
        ),
    },
    {
        "id": "shared-helper:group_stats_ui",
        "source_path": "neuconn_app/utils/group_stats_ui.py",
        "role": "page-internal-helper",
        "documentation_key": "page.shared_helper",
        # The only importer was the retired native demo page, which was
        # DELETED in the retired-script cleanup (neuconn_app/legacy_pages no
        # longer exists). It is not retained for redesign.
        "imported_by": [],
        "review": (
            "Renders the native group-statistics explorer: correction method, "
            "effect direction, voxel / cluster / p / q thresholds, sort order "
            "and two browser export buttons. Reviewed: the exports are browser "
            "downloads; nothing is written to disk or to the cluster."
        ),
    },
)

#: The only reviewed exclusion that may legitimately be **absent** from the
#: working tree.  ``neuconn_app/utils/04_submit_group_stats.py`` is an untracked,
#: local-only legacy duplicate that is deliberately never committed, so a fresh
#: clone (or any exported / committed-intended tree) does not contain it and
#: ``--check`` must not demand it.  Every other exclusion is a tracked page
#: module and stays strictly fail-closed.
#:
#: The allowance is scoped to exactly these paths: the JSON schema refuses
#: ``optional_local_file`` on any other ``source_path``, and ``_check_scope``
#: re-checks both directions (an undeclared path may not carry the flag, and a
#: declared path must carry it), so the allowance can never be widened or
#: dropped silently.
OPTIONAL_LOCAL_EXCLUSION_PATHS: frozenset[str] = frozenset(
    {"neuconn_app/utils/04_submit_group_stats.py"}
)

#: Exact, reviewed exclusions.  Nothing here is a silent omission: every entry
#: names a concrete source, an evidence trail and the number of actionable
#: widget calls it contains, and ``--check`` fails if the widget count or the
#: file's existence drifts.
A3_REVIEWED_EXCLUSIONS: tuple[dict[str, Any], ...] = (
    {
        "source_path": "neuconn_app/utils/04_submit_group_stats.py",
        "actionable_widget_calls": 45,
        # Untracked and never committed: absent from every fresh clone.  When it
        # is present (a developer working tree) the widget count below is still
        # verified exactly; when it is absent the count is simply not claimed.
        "optional_local_file": True,
        "reason": (
            "Legacy untracked duplicate of "
            "neuconn_app/pages_connectivity_submit/04_submit_group_stats.py. "
            "A1 documents it as a duplicate that is never imported and never "
            "dynamically loaded (tests/test_ui_page_inventory.py asserts this)."
        ),
        "evidence": (
            "No importer and no importlib dispatch site references it; the live "
            "route custom/fmri-analysis/group-level/submit-group-statistics "
            "resolves to the pages_connectivity_submit copy."
        ),
    },
    {
        "source_path": "neuconn_app/pages_fmri/connectivity/04_Export_Report.py",
        "actionable_widget_calls": 31,
        "reason": "A1 unreferenced page module: declared sidebar option with no app.py dispatch.",
        "evidence": "docs/developer/ui-page-inventory.json inventory.unreferenced_page_modules",
    },
    {
        "source_path": "neuconn_app/pages_fmri/subject_level/01_local_measures.py",
        "actionable_widget_calls": 1,
        "reason": "A1 unreferenced page module: declared sidebar option with no app.py dispatch.",
        "evidence": "docs/developer/ui-page-inventory.json inventory.unreferenced_page_modules",
    },
    {
        "source_path": "neuconn_app/pages_fmri/subject_level/02_seed_connectivity.py",
        "actionable_widget_calls": 4,
        "reason": "A1 unreferenced page module: declared sidebar option with no app.py dispatch.",
        "evidence": "docs/developer/ui-page-inventory.json inventory.unreferenced_page_modules",
    },
    {
        "source_path": "neuconn_app/pages_general_qc/02_anat_papaya_viewer.py",
        "actionable_widget_calls": 4,
        "reason": "A1 unreferenced page module: declared sidebar option with no app.py dispatch.",
        "evidence": "docs/developer/ui-page-inventory.json inventory.unreferenced_page_modules",
    },
)

#: Reviewed context annotations for controls whose own text carries no origin
#: evidence.  Keyed by ``"<source>::<function>"`` with an optional exact
#: ``label`` filter, so an annotation can never leak onto a neighbouring
#: control in the same function.  Renaming the function or relabelling the
#: control silently drops the annotation, which forces a registry regeneration
#: rather than a silent misclassification.
CONTEXT_ANNOTATIONS: tuple[dict[str, Any], ...] = (
    {
        "source": "neuconn_app/pages_connectivity/04_Group_Results_Summary.py",
        "function": "_render_autorun_section",
        "label": "\U0001F50D Generate missing ( selected)",
        "note": (
            "will run cluster analysis only for rows that have no results yet; "
            "already-computed results are kept"
        ),
        "reason": (
            "The label names only the verb and the selection. The control was "
            "classified external_side_effect, and resolved to "
            "side_effect.run_local_analysis, only because its inline help "
            "string said 'Run cluster analysis ...'. Track B B1 replaces that "
            "noncanonical help with a canonical call, so this reviewed note "
            "keeps the classification and key evidence explicit instead of "
            "letting the control fall back to a generic submit key."
        ),
    },
    {
        "source": "neuconn_app/pages_connectivity/04_Group_Results_Summary.py",
        "function": "_render_autorun_section",
        "label": "\U0001F504 Regenerate all ( selected)",
        "note": (
            "will run cluster analysis for every selected row and overwrite "
            "existing results"
        ),
        "reason": (
            "The label names only the verb and the selection. The control was "
            "classified destructive + external_side_effect only because its "
            "inline help string said 'Re-run cluster analysis for ALL selected "
            "rows, overwriting existing results.' Track B B1 replaces that "
            "noncanonical help with a canonical call, so this reviewed note "
            "keeps both risk families explicit instead of silently demoting a "
            "destructive overwrite to an ordinary control."
        ),
    },
    {
        "source": "neuconn_app/pages_fmri/preprocessing/01_hpc_submit.py",
        "function": "render_monitor",
        "label": "\U0001F310 Scan Local + Remote HPC",
        "note": (
            "scans local outputs and queries the remote HPC for subjects whose "
            "results are ready to download"
        ),
        "reason": (
            "The label is an emoji plus 'Scan Local + Remote HPC', which the "
            "adjacent-word rule \\bscan hpc\\b does not match. The control was "
            "classified external_side_effect only because its inline help "
            "string said 'ready for download'. Track B B1 replaces that "
            "noncanonical help with a canonical call, so this reviewed note "
            "keeps the risk classification evidence explicit instead of "
            "silently demoting a real remote scan to an ordinary control."
        ),
    },
    {
        "source": "neuconn_app/pages_fmri/preprocessing/01_hpc_submit.py",
        "function": "render_download_cleanup",
        "label": "Download Results",
        "note": (
            "transfers completed fMRIPrep results from the remote HPC cluster "
            "to local storage with rsync"
        ),
        "reason": (
            "The label names only the verb, so the transfer origin is the "
            "deciding evidence. It was previously carried by the inline help "
            "string 'Download fMRIPrep outputs from HPC'; Track B B1 replaces "
            "that noncanonical help with a canonical call, so this reviewed "
            "note keeps the cluster-to-local origin explicit instead of "
            "letting the control regress to side_effect.download_to_local."
        ),
    },
    {
        "source": "neuconn_app/pages_connectivity_submit/02_submit_seed_connectivity.py",
        "function": "_render_download_tab",
        "label": "\u2b07\ufe0f Download Results",
        "note": (
            "downloads completed results from the remote HPC cluster to local "
            "storage with rsync"
        ),
        "reason": (
            "The control text is a dynamic key (download_{submission_id}) and a "
            "generic label, and the enclosing container carries no origin "
            "evidence. The page builds an rsync command preview against the "
            "HPC and calls _dl_seed, so the transfer is cluster-to-local."
        ),
    },
    {
        "source": "neuconn_app/pages_connectivity_submit/04_submit_group_stats.py",
        "function": "_render_download_tab",
        "label": "\u2b07\ufe0f Download Results",
        "note": (
            "downloads completed results from the remote HPC cluster to local "
            "storage with rsync"
        ),
        "reason": (
            "Same as the seed page: dynamic key, generic label, rsync command "
            "preview against the HPC, and _dl_group performs the transfer."
        ),
    },
    {
        "source": "neuconn_app/pages_connectivity_submit/02_submit_seed_connectivity.py",
        "function": "_render_monitor_tab",
        "label": "\U0001F6AB Cancel",
        "note": "cancels the submitted scheduler job for this submission",
        "reason": (
            "The label is only an emoji and a bare verb, which the "
            "non-high-risk cancel rule would otherwise exclude, but "
            "manager.cancel() kills the submitted HPC job."
        ),
    },
    {
        "source": "neuconn_app/pages_connectivity_submit/04_submit_group_stats.py",
        "function": "_render_monitor_tab",
        "label": "\U0001F6AB Cancel",
        "note": "cancels the submitted scheduler job for this submission",
        "reason": (
            "The label is only an emoji and a bare verb, which the "
            "non-high-risk cancel rule would otherwise exclude, but "
            "manager.cancel() kills the submitted HPC job."
        ),
    },
    {
        "source": "neuconn_app/pages_fmri/preprocessing/01_hpc_submit.py",
        "function": "render_download_cleanup",
        "label": "BIDS data",
        "note": "selects which remote working files Cleanup Remote will delete",
        "reason": (
            "The label and help text name only a data category. Without this "
            "note the control resolves to destructive.remove_upload, which "
            "describes the wrong action: it scopes a remote cleanup."
        ),
    },
    {
        "source": "neuconn_app/pages_fmri/preprocessing/01_hpc_submit.py",
        "function": "render_download_cleanup",
        "label": "Derivatives",
        "note": "selects which remote working files Cleanup Remote will delete",
        "reason": (
            "The label and help text name only a data category. Without this "
            "note the control resolves to destructive.remove_upload, which "
            "describes the wrong action: it scopes a remote cleanup."
        ),
    },
    {
        "source": "neuconn_app/pages_fmri/preprocessing/01_hpc_submit.py",
        "function": "render_download_cleanup",
        "label": "Work directories",
        "note": "selects which remote working files Cleanup Remote will delete",
        "reason": (
            "The label and help text name only a data category. Without this "
            "note the control resolves to destructive.remove_upload, which "
            "describes the wrong action: it scopes a remote cleanup."
        ),
    },
)

#: Exception families and their committed ratchet limits (counts must match).
FAMILIES = (
    "actionable_control_help",
    "canonical_text",
    "high_risk_documentation",
    "page_documentation",
    "privacy",
)

# ---------------------------------------------------------------------------
# Risk classification rules (deterministic, text based)
# ---------------------------------------------------------------------------

RISK_PATTERNS: dict[str, tuple[str, ...]] = {
    "destructive": (
        r"\bdelete\b",
        r"\bremove\b",
        r"\bclean\b",
        r"\bclear\b",
        r"\bkill\b",
        r"\buncommit\b",
        # "discard" only when it names what is discarded; "volumes to
        # discard" in a help string is not a destructive action.
        r"(?<![\w-])discard\b[^.]{0,40}\b(data|results?|outputs?|files?|scans?|changes?)\b",
        r"\bpurge\b",
        r"\bwipe\b",
        r"\bdestroy\b",
        # ``drop`` only as a verb, never inside "drag-and-drop".
        r"(?<![\w-])drop\b",
        r"\bexcluded\b",
        r"\U0001F5D1",  # wastebasket emoji
        # --- A3 review repair -------------------------------------------
        # "Cleanup Remote" / "Clean up HPC files": the verb is a single word,
        # so \bclean\b never matched.
        r"(?<![\w-])cleanup\b",
        r"(?<![\w-])clean up\b",
        # "Reset Workflow": clears the recorded job/workflow state.
        r"(?<![\w-])reset\b[^.]{0,40}\bworkflow\b",
        # "Stop <label> XCP-D": cancels a running pipeline job.
        r"(?<![\w-])stop\b[^.]{0,40}\bxcp-?d\b",
        # A re-run that overwrites existing outputs destroys them.
        r"(?<![\w-])overwrit(e|es|ing)\b[^.]{0,60}\b(outputs?|results?)\b",
        # --- A3 Stage 3 registration -------------------------------------
        # The custom voxel builder's "Replace an existing run" checkbox
        # deletes the run's own known artifacts inside the confined run
        # directory. Anchored on the exact phrase, which occurs nowhere else
        # in the A3 scope (verified by the registry check).
        r"(?<![\w-])replace an existing run\b",
    ),
    "gating": (
        r"\ballow replacing\b",
        r"\bapprove\b",
        r"\breject\b",
        r"\baccept\b",
        r"(?<![\w-])not[- ]expected\b",
        r"(?<![\w-])not[- ]acquired\b",
        r"\bforce\b",
        r"\boverride\b",
        r"\bunlock\b",
        r"\brevoke\b",
        r"\breason\b",
        r"\bconfirm\b",
        r"\bauto.?exclude",
        # --- A3 review repair -------------------------------------------
        # "Restore expected": clears a not-expected override and re-raises the
        # protocol issue, so it is a gating decision, not a display control.
        r"(?<![\w-])restore\b[^.]{0,40}\bexpected\b",
    ),
    "admin": (
        r"(?<![\w-])sign out\b",
        r"(?<![\w-])sign in\b",
        r"\breset to defaults\b",
        r"\bapply\b.*\bsettings\b",
        r"\bapply\b.*\bconfiguration\b",
        r"\bapply\b.*\bpaths\b",
        r"\bapply\b.*\boverrides\b",
        r"\bsave configuration\b",
        r"\bapply uploaded configuration\b",
        r"\badd roi\b",
        r"\bdelete roi\b",
        r"\bsave roi\b",
        r"\badd profile\b",
        r"\bupdate profile\b",
        r"\bdelete profile\b",
        r"\badd exclusion rule\b",
        r"\bupdate identity key\b",
        r"\bchange my password\b",
        r"\breset user password\b",
        r"\bsave user account\b",
        r"\bcreate user account\b",
    ),
    "external_side_effect": (
        r"\bsubmit\b",
        r"\bupload\b.*\bhpc\b",
        r"\bstart upload\b",
        r"\bstart ingest\b",
        r"\bcommit to bids\b",
        r"\bapply recovery\b",
        r"\bapply migration\b",
        r"\bapply subject swap\b",
        r"\bapply committed migration\b",
        r"\breassign job\b",
        r"\brestart selected\b",
        r"\bproceed with successful only\b",
        r"\bpre-generate all\b",
        r"\bgenerate missing only\b",
        r"\brun cluster analysis\b",
        r"\brun t1 identity check\b",
        r"\bprepare images and run comparison\b",
        r"\bscan hpc\b",
        r"\bapply exclusions\b",
        r"\bapply participant update\b",
        r"\bsave to participants\.tsv\b",
        r"\bsave mapping decisions\b",
        r"\bsave decision\b",
        r"\bsave verification record\b",
        r"\bprepare interactive brain overlay\b",
        r"\bdownload\b",
        r"\bdl\b",
        # --- A3 review repair -------------------------------------------
        # "▶ Start <label> XCP-D" / "↺ Re-run <label> XCP-D": deliberately
        # scoped to XCP-D so that a generic "start" word on a benign control
        # (for example a progress bar or a timer) is never classified.
        r"(?<![\w-])(start|re-?run|launch)\b[^.]{0,40}\bxcp-?d\b",
        # --- A3 Stage 3 registration -------------------------------------
        # The custom voxel builder's "Run locally" button writes a run
        # directory and starts the configured external programs. Anchored on
        # the exact phrase. The seed-connectivity page builds a *dynamic*
        # label "Run locally (serial)" whose evidence never starts with this
        # phrase, so that control keeps its existing classification (verified
        # by the registry check).
        r"(?<![\w-])run locally\b",
        r"^start local\b",
        # --- HPC resource discovery registration -------------------------
        # The Settings "Discover Partitions" button performs a read-only remote
        # scheduler query, so it is an external side effect. Deliberately
        # anchored on the exact opening phrase of that one label: the existing
        # "Fetch Partitions" / "Fetch" controls on the fMRIPrep and XCP-D pages
        # must keep their current classification, and no other control may be
        # swept in. Verified by the registry check and by
        # tests/test_ui_help_registries.py.
        r"^discover partitions\b",
    ),
}

#: Labels that only display, filter, select, confirm-by-typing, or cancel.#: They can incidentally contain a risk keyword but perform no destructive,
#: admin, gating or side-effecting action, so they are excluded
#: deterministically rather than being registered as high-risk.
NON_HIGH_RISK_PATTERNS: tuple[str, ...] = (
    r"^show\b",
    r"^filter\b",
    r"^display\b",
    r"^hide\b",
    r"^include\b",
    r"^select all\b",
    r"^deselect all\b",
    r"^close\b",
    r"^cancel\b",
    r"^type\b.*\bto confirm\b",
    r"^pipeline\b",
    # Execution-target and scope selectors: they choose *where* or *what* an
    # action will run on, they do not perform it.
    r"^run on\b",
    r"^select\b",
)

#: Deterministic escape hatch from ``NON_HIGH_RISK_PATTERNS``.  A control whose
#: *primary* text looks display-only but whose full evidence shows it cancels or
#: kills a real job must not be excluded.  Matched against the full evidence
#: text, never against the primary text alone.
HIGH_RISK_OVERRIDES: tuple[tuple[str, str], ...] = (
    # Cancelling a real job / run / submission is destructive, even though the
    # label begins with "Cancel".
    (
        r"(?<![\w-])cancel\b[^.]{0,60}\b(job|jobs|run|runs|queued|submission)\b",
        "destructive",
    ),
    # A scope selector that names the destructive verb it scopes is a gating
    # confirmation, not a display control.
    (r"^select\b.*\bto (kill|delete|remove)\b", "gating"),
)

#: The reason text ``--write`` used to invent for itself.  It is now rejected so
#: that an increase can never be attributed to a boilerplate string.
BOILERPLATE_RATCHET_REASONS: tuple[str, ...] = (
    "Regenerated by script/ui_help_registry.py --write",
)

#: Minimum length of an accepted ``--ratchet-reason``.
MIN_RATCHET_REASON_LENGTH = 20

#: Attribution recorded next to every ratchet history entry.  This is an
#: **auditable assertion**, not cryptographic proof: it records who claims to
#: have reviewed the change, and ``builder-reviewer`` verifies that claim.  It
#: does not and cannot prove authorship.
ATTRIBUTION_NOTE = (
    "reviewer attribution is an auditable assertion verified by "
    "builder-reviewer, not cryptographic proof of authorship"
)

#: The compiled-rule caches below are keyed on the *identity* of the source
#: tuple, so a test (or a future edit) that replaces ``KEY_RULES`` /
#: ``RISK_PATTERNS`` / ``NON_HIGH_RISK_PATTERNS`` / ``HIGH_RISK_OVERRIDES``
#: takes effect immediately instead of silently reusing stale compiled rules.
_RULE_CACHE: dict[str, Any] = {}


def compiled_risk_patterns() -> dict[str, tuple[re.Pattern[str], ...]]:
    if _RULE_CACHE.get("risk_source") is not RISK_PATTERNS:
        _RULE_CACHE["risk_source"] = RISK_PATTERNS
        _RULE_CACHE["risk"] = {
            family: tuple(re.compile(p, re.IGNORECASE) for p in patterns)
            for family, patterns in RISK_PATTERNS.items()
        }
    return _RULE_CACHE["risk"]


def compiled_non_high_risk() -> tuple[re.Pattern[str], ...]:
    if _RULE_CACHE.get("non_high_risk_source") is not NON_HIGH_RISK_PATTERNS:
        _RULE_CACHE["non_high_risk_source"] = NON_HIGH_RISK_PATTERNS
        _RULE_CACHE["non_high_risk"] = tuple(
            re.compile(p, re.IGNORECASE) for p in NON_HIGH_RISK_PATTERNS
        )
    return _RULE_CACHE["non_high_risk"]


def compiled_high_risk_overrides() -> tuple[tuple[re.Pattern[str], str], ...]:
    if _RULE_CACHE.get("override_source") is not HIGH_RISK_OVERRIDES:
        _RULE_CACHE["override_source"] = HIGH_RISK_OVERRIDES
        _RULE_CACHE["override"] = tuple(
            (re.compile(pattern, re.IGNORECASE), family)
            for pattern, family in HIGH_RISK_OVERRIDES
        )
    return _RULE_CACHE["override"]


def compiled_key_rules() -> tuple[tuple[re.Pattern[str], str], ...]:
    if _RULE_CACHE.get("key_source") is not KEY_RULES:
        _RULE_CACHE["key_source"] = KEY_RULES
        _RULE_CACHE["key"] = tuple(
            (re.compile(pattern, re.IGNORECASE), key) for pattern, key in KEY_RULES
        )
    return _RULE_CACHE["key"]

#: Leading emoji / punctuation stripped before the non-high-risk test so that a
#: label such as "❌ Cancel" is matched by ``^cancel``.
_LEADING_DECORATION_RE = re.compile(r"^[^\w(]+", re.UNICODE)

#: Canonical help key selection, first match wins. Ordered most specific first.
#: Every rule was audited against the concrete control it matches.
#:
#: Rules are evaluated against the control's **full evidence text** (literal
#: label + literal key + resolved dynamic fragments + ``help=`` + enclosing
#: ``with`` labels + enclosing function name + reviewed context annotation), so
#: the ordering is what keeps a specific rule such as the HPC download rule
#: ahead of the generic ``\bdownload\b`` rule.
KEY_RULES: tuple[tuple[str, str], ...] = (
    # --- FastSurfer approval ledger (stage 2b-ii) -----------------------
    # These must precede the generic ``\bapprove\b`` rule below: a FastSurfer
    # approval appends an event to the project's local approval ledger and
    # writes no BIDS or configuration file, so gating.approve_threshold would
    # be untrue. Both rules are anchored at the start of the primary text.
    (r"^approve fastsurfer\b", "gating.approve_fastsurfer_input"),
    (r"^revoke fastsurfer\b", "gating.revoke_fastsurfer_approval"),
    # --- attestation checkboxes -------------------------------------------
    (r"^i (confirm|reviewed|have reviewed)\b", "gating.confirm_attestation"),
    # --- confirmation / reason inputs that gate a destructive action --------
    # A "Confirm delete" *button* performs the deletion; it is not the gate.
    (r"\bconfirm delete\b", "destructive.delete_analysis_result"),
    (r"\byes,?\s*delete\b", "destructive.remove_pipeline_outputs"),
    (r"\breason\b", "gating.provide_decision_reason"),
    (r"\bconfirm\b.*\b(remove|clean|delete)\b", "gating.confirm_destructive_action"),
    (r"^select\b.*\bto (kill|delete|remove)\b", "gating.confirm_destructive_action"),
    # --- A3 Stage 3 registration: the two custom voxel builder controls ----
    # Anchored at the start of the primary text so they cannot leak onto a
    # control whose evidence merely mentions the phrase.
    (r"^replace an existing run\b", "destructive.replace_existing_run"),
    (r"^run locally\b", "side_effect.run_local_voxel_model"),
    (r"^start local\b", "side_effect.run_local_analysis"),
    # Panel-close must win over the "uncommit" keyword in its label.
    (r"\bclose\b.*\bpanel\b", "control.close_panel"),
    # --- destructive, most specific first ----------------------------------
    (r"\buncommit\b", "destructive.uncommit_to_review"),
    (r"\bkill\b", "destructive.kill_hpc_job"),
    (
        r"(?<![\w-])cancel\b[^.]{0,60}\b(job|jobs|run|runs|queued|submission)\b",
        "destructive.cancel_job",
    ),
    (r"(?<![\w-])stop\b[^.]{0,40}\bxcp-?d\b", "destructive.stop_pipeline_run"),
    (r"(?<![\w-])reset\b[^.]{0,40}\bworkflow\b", "destructive.clear_job_state"),
    (r"\bclear\b.*\bjob\b.*\bstate\b", "destructive.clear_job_state"),
    (r"\bclear\b.*\bcache\b", "destructive.clear_cache"),
    (r"\bremove\b.*\bxcp\b|\bremove all xcp\b", "destructive.remove_pipeline_outputs"),
    (r"\b(clean|cleanup)\b.*\b(hpc|remote)\b", "destructive.remove_remote_files"),
    (r"\b(clean|cleanup)\b", "destructive.remove_remote_files"),
    (r"\bremove\b.*\b(hpc|remote)\b", "destructive.remove_remote_files"),
    (
        r"\b(remove|replace)\b.*\b(upload|upload again|prepare new upload)\b",
        "destructive.remove_upload",
    ),
    (r"\bauto.?exclude", "gating.auto_exclude_threshold"),
    (r"\bexcluded\b|\bmove\b.*\bto excluded\b", "destructive.move_to_excluded"),
    (r"\bdelete\b.*\b(analysis|result)\b", "destructive.delete_analysis_result"),
    # --- Settings page: section applies only touch the in-memory config ----
    # These must precede the generic admin rules below. Every one is anchored on
    # the exact control label, and none of these labels occurs outside
    # neuconn_app/pages_settings/settings_page.py (verified by a test), so no
    # other family is affected.
    (r"^save configuration$", "admin.save_configuration_file"),
    (r"^reset to defaults$", "admin.reset_configuration_to_defaults"),
    (r"^apply uploaded configuration$", "admin.apply_uploaded_configuration"),
    (
        r"^apply\b.*\b(settings|paths|overrides)\b",
        "admin.apply_section_settings",
    ),
    # ROI definitions are written to roi_config.json immediately.
    (r"^save roi$", "admin.save_roi_definition"),
    (r"^add roi$", "admin.add_roi_definition"),
    (r"^delete roi$", "admin.delete_roi_definition"),
    # QC profiles are only changed in the in-memory configuration.
    (r"^update profile$", "admin.update_qc_profile"),
    (r"^add profile$", "admin.add_qc_profile"),
    (r"^delete profile$", "admin.delete_qc_profile"),
    # --- admin -------------------------------------------------------------
    (r"\b(delete|remove)\b.*\b(roi|profile)\b", "admin.delete_definition"),
    (r"\breset to defaults\b", "admin.reset_defaults"),
    (r"\bsign out\b", "admin.sign_out"),
    (r"(?<![\w-])sign in\b", "admin.sign_in"),
    (r"\bupdate identity key\b", "admin.update_identity_key"),
    (r"^change my password\b", "admin.change_own_password"),
    (r"^reset user password\b", "admin.reset_user_password"),
    (r"^save user account\b", "admin.update_user_account"),
    (r"^create user account\b", "admin.create_user_account"),
    (r"\badd exclusion rule\b", "admin.add_exclusion_rule"),
    (r"\b(add|save|update)\b.*\b(roi|profile)\b", "admin.save_definition"),
    (
        r"\bapply\b.*\b(settings|configuration|paths|overrides|slurm|design"
        r"|connectivity|group analysis|external tool|ec method|study design)\b",
        "admin.apply_settings",
    ),
    (r"\bsave configuration\b|\bapply uploaded configuration\b", "admin.apply_settings"),
    # --- gating ------------------------------------------------------------
    (r"\ballow replacing\b", "gating.confirm_destructive_action"),
    # The post-XCP-D QC gate is not a threshold approval. Anchored on the exact
    # label so "Approve Thresholds and Proceed" in 06_xcpd_pipeline.py keeps
    # gating.approve_threshold (verified by a test).
    (r"^approve and proceed$", "gating.approve_qc_gate"),
    (r"\bapprove\b", "gating.approve_threshold"),
    (r"(?<![\w-])restore\b[^.]{0,40}\bexpected\b", "gating.restore_expected"),
    # A documented protocol deviation is a different decision from "this series
    # was never acquired": it records a reason and an audit entry against one
    # exact missing-sequence finding and does not mark the session not-expected.
    (
        r"(?<![\w-])accept documented deviation\b",
        "gating.accept_protocol_deviation",
    ),
    (
        r"\baccept as not acquired\b"
        r"|(?<![\w-])not[- ]expected\b|(?<![\w-])not[- ]acquired\b",
        "gating.accept_not_acquired",
    ),
    # A force-enable override is either written to stored state or it is not.
    # The two cases need different recovery text, so they get different keys.
    (
        r"(?<![\w-])force\b[^.]{0,40}\benable\b[^.]{0,40}\bdownload\b",
        "gating.force_enable_persisted",
    ),
    (
        r"(?<![\w-])(administrator|identity reviewer) override\b",
        "gating.force_enable_session",
    ),
    # --- Group results summary: the two autorun buttons -------------------
    # Anchored on the full label shape, including the opening parenthesis, so
    # they cannot leak: "Generate Missing Only" in 00_dataset_overview.py must
    # keep side_effect.generate_local_derivatives (verified by a test).
    (r"^\W*generate missing \(", "side_effect.run_local_analysis"),
    (r"^\W*regenerate all \(", "side_effect.regenerate_analysis_results"),
    # --- side effects ------------------------------------------------------
    # HPC resource discovery: read-only remote scheduler query. Anchored on the
    # exact opening phrase of the Settings "Discover Partitions" label so the
    # fMRIPrep / XCP-D "Fetch Partitions" controls are unaffected.
    (r"^discover partitions\b", "side_effect.query_remote_partitions"),
    # Pipeline start / re-run must beat every generic submit/download rule.
    (
        r"(?<![\w-])(start|re-?run|launch)\b[^.]{0,40}\bxcp-?d\b",
        "side_effect.start_pipeline_run",
    ),
    (r"\bscan\b.*\bhpc\b", "side_effect.scan_hpc"),
    (
        r"\b(download|dl)\b.*\b(hpc|remote)\b|\b(scan|group)\b.*\bdl\b",
        "side_effect.download_from_hpc",
    ),
    (r"\bdownload\b|\bdl\b", "side_effect.download_to_local"),
    (r"\brestart\b", "side_effect.restart_hpc_job"),
    (r"\bre.?upload\b.*\bhpc\b|\bupload\b.*\bhpc\b|\bstart upload\b",
     "side_effect.upload_to_hpc"),
    # Recovery / swap / migration do NOT commit converted files and must not
    # claim the Uncommit recovery that only applies to a real BIDS commit.
    (
        r"(?<![\w-])apply recovery\b",
        "side_effect.apply_bids_recovery",
    ),
    (
        r"(?<![\w-])apply subject swap\b",
        "side_effect.apply_subject_swap",
    ),
    (
        r"(?<![\w-])apply committed migration\b",
        "side_effect.apply_subject_migration",
    ),
    (r"\bcommit to bids\b", "side_effect.commit_to_bids"),
    (r"\bparticipants\.tsv\b|\bparticipant update\b|\bparticipants metadata\b",
     "side_effect.update_participants_metadata"),
    (r"\bapply exclusions\b", "side_effect.apply_exclusions_to_jobs"),
    (r"\breassign\b", "side_effect.reassign_ingest_job"),
    (r"\bstart ingest\b", "side_effect.start_local_ingest"),
    (
        r"\bsave\b.*\b(mapping decisions|decision|verification record)\b",
        "side_effect.save_review_decision",
    ),
    (r"\bprepare interactive brain overlay\b", "side_effect.prepare_brain_overlay"),
    (
        r"\b(run|prepare)\b.*\b(cluster analysis|comparison|t1 identity check)\b",
        "side_effect.run_local_analysis",
    ),
    (r"\bgenerate missing only\b|\bpre.?generate all\b",
     "side_effect.generate_local_derivatives"),
    (r"\bsubmit\b|\bproceed with successful only\b", "side_effect.submit_hpc_job"),
)

#: Origin disambiguation.  These decide **where a transfer comes from or goes
#: to** when the control's own text names only the verb.  They require the verb
#: to be in the control's **primary** text and the origin word to be somewhere in
#: the wider evidence (``help=``, the enclosing ``st.expander`` caption, a
#: reviewed annotation).  That asymmetry is deliberate: requiring both words in
#: the full evidence made "🗑️ Clean up HPC files" resolve to a download because
#: its expander caption mentions downloading.
_ORIGIN_VERB_RE = re.compile(
    r"\b(download|downloads|downloaded|downloading|dl)\b", re.IGNORECASE
)
_ORIGIN_SCAN_DL_RE = re.compile(
    r"\b(scan|group)\b[^.]{0,40}\bdl\b", re.IGNORECASE
)
_ORIGIN_UPLOAD_VERB_RE = re.compile(r"\bupload\b", re.IGNORECASE)
_ORIGIN_DEST_RE = re.compile(r"\b(hpc|remote)\b", re.IGNORECASE)

#: A ``st.download_button`` is a browser download by construction.  Its label can
#: be a dynamic path with no "download" word and its surroundings can mention the
#: cluster, so the widget type decides.
WIDGET_KEY_OVERRIDES: dict[str, str] = {
    "download_button": "side_effect.download_to_local",
}


def _origin_key(control: "Control") -> str | None:
    primary = control.match_text()
    evidence = control.evidence_text()
    if not _ORIGIN_DEST_RE.search(evidence):
        return None
    if _ORIGIN_VERB_RE.search(primary) or _ORIGIN_SCAN_DL_RE.search(primary):
        return "side_effect.download_from_hpc"
    if _ORIGIN_UPLOAD_VERB_RE.search(primary):
        return "side_effect.upload_to_hpc"
    return None

FAMILY_FALLBACK_KEY = {
    "destructive": "destructive.delete_analysis_result",
    "gating": "gating.approve_threshold",
    "admin": "admin.apply_settings",
    "external_side_effect": "side_effect.submit_hpc_job",
}

#: Routes whose curated ``inputs`` / ``outputs`` / ``side_effects`` are a shared
#: family default rather than page-specific text.  ``metadata_scope`` must say so:
#: claiming ``page_specific`` for them was a false claim that no test could
#: detect, because the generator wrote the same constant for every page.
#: Empty after the native-route-privacy retirement: no active route uses
#: family-default metadata any more.
SHARED_METADATA_ROUTE_IDS: frozenset[str] = frozenset()


def _metadata_scope(route_id: str) -> str:
    return "family_default" if route_id in SHARED_METADATA_ROUTE_IDS else "page_specific"


#: Curated per-page metadata. Every entry was reviewed against the page source;
#: nothing here is a label echo or a blanket family default.
#:
#: ``metadata_scope`` is derived by :func:`_metadata_scope`, not written as a
#: constant: a page may only claim ``page_specific`` when its curated metadata
#: really is distinct. Shared values are only reused where they are genuinely
#: accurate for that page.
PAGE_METADATA: dict[str, dict[str, Any]] = {
    # --- Data Ingest ------------------------------------------------------
    "custom/data-ingest/dashboard": {
        "purpose": "Per-subject ingest status, open issues and job actions.",
        "inputs": ["ingest job records", "protocol/identity issue state"],
        "outputs": ["issue list", "job action controls", "CSV issue export"],
        "side_effects": [
            "uncommits committed jobs",
            "removes uploads to allow re-upload",
            "records not-expected decisions and restores expected sessions",
            "accepts documented protocol deviations",
            "retries and cancels ingest jobs",
        ],
        "documentation_key": "page.ingest",
    },
    "custom/data-ingest/participants": {
        "purpose": "Review and edit the participants table.",
        "inputs": ["participants.tsv", "DICOM patient names"],
        "outputs": ["updated participants.tsv", "participants.tsv download"],
        "side_effects": ["rewrites participants.tsv"],
        "documentation_key": "page.ingest",
    },
    "custom/data-ingest/upload-dicom": {
        "purpose": "Upload DICOM series and start the ingest worker.",
        "inputs": ["DICOM files or a session archive"],
        "outputs": ["upload record", "started ingest job"],
        "side_effects": ["writes uploaded files", "starts a local ingest worker"],
        "documentation_key": "page.ingest",
    },
    "custom/data-ingest/review-commit": {
        "purpose": "Review converted series, fix mapping, and commit to BIDS.",
        "inputs": ["converted series", "mapping decisions", "identity results"],
        "outputs": ["committed BIDS files", "saved mapping decisions"],
        "side_effects": [
            "writes into the BIDS tree",
            "applies recovery, migration and subject swap",
            "reassigns jobs",
        ],
        "documentation_key": "page.ingest",
    },
    "custom/data-ingest/verify-identity": {
        "purpose": "Resolve cross-session and within-session identity cases.",
        "inputs": ["identity case queue", "T1w volumes"],
        "outputs": ["verification records", "identity decisions"],
        "side_effects": [
            "writes verification records",
            "runs local comparison and brain-overlay preparation",
        ],
        "documentation_key": "page.ingest",
    },
    "custom/data-ingest/mri-protocol": {
        "purpose": "Define protocol exclusion rules and apply them to jobs.",
        "inputs": ["protocol rules", "pending ingest jobs"],
        "outputs": ["exclusion rules", "protocol CSV download"],
        "side_effects": ["stores rules", "applies exclusions to pending jobs"],
        "documentation_key": "page.ingest",
    },
    "custom/data-ingest/compare-series": {
        "purpose": "Compare two series and record a verification outcome.",
        "inputs": ["two selected series"],
        "outputs": ["verification record"],
        "side_effects": ["runs a local comparison", "writes a verification record"],
        "documentation_key": "page.ingest",
    },
    "custom/data-ingest/jobs-history": {
        "purpose": "List ingest jobs with retry and cancel actions.",
        "inputs": ["ingest job records"],
        "outputs": ["job list", "job navigation"],
        "side_effects": ["retries the conversion worker", "cancels a job"],
        "documentation_key": "page.ingest",
    },
    "custom/data-ingest/ingest-guide": {
        "purpose": "Show the task-first DICOM ingest help guide inside the app.",
        "inputs": ["generated ingest guide HTML artifact"],
        "outputs": ["task index", "workflow walkthroughs", "detailed reference"],
        "side_effects": ["none; read-only"],
        "documentation_key": "page.ingest",
    },
    # --- Data QC ----------------------------------------------------------
    "custom/data-qc/dataset-overview": {
        "purpose": "Summarise the BIDS dataset and manage the QC image cache.",
        "inputs": ["BIDS tree"],
        "outputs": ["dataset summary", "derived QC images"],
        "side_effects": ["generates derived images", "clears the QC image cache"],
        "documentation_key": "page.qc",
    },
    "custom/data-qc/subject-data": {
        "purpose": "Inspect and edit per-subject metadata.",
        "inputs": ["BIDS tree", "participants.tsv"],
        "outputs": ["subject detail view", "updated participants.tsv"],
        "side_effects": ["rewrites participants.tsv", "adds unlabelled subjects"],
        "documentation_key": "page.qc",
    },
    "custom/data-qc/anatomical/visual-check": {
        "purpose": "Visual QC of anatomical images with saved decisions.",
        "inputs": ["anatomical NIfTI"],
        "outputs": ["montage view", "saved QC decision"],
        "side_effects": ["writes a QC decision"],
        "documentation_key": "page.qc",
    },
    "custom/data-qc/anatomical/dimension-table": {
        "purpose": "Check X/Y/Z/T dimension consistency for anatomical scans.",
        "inputs": ["anatomical NIfTI headers"],
        "outputs": ["dimension table", "table download"],
        "side_effects": ["none; read-only"],
        "documentation_key": "page.qc",
    },
    "custom/data-qc/anatomical/mark-exclude": {
        "purpose": "Move anatomical scans to the excluded directory or restore them.",
        "inputs": ["anatomical scans", "exclusion records"],
        "outputs": ["exclusion state"],
        "side_effects": [
            "moves scans out of the BIDS tree",
            "restores previously excluded scans",
        ],
        "documentation_key": "page.qc",
    },
    "custom/data-qc/functional/visual-check": {
        "purpose": "Visual QC of functional images with saved decisions.",
        "inputs": ["functional NIfTI"],
        "outputs": ["montage view", "saved QC decision"],
        "side_effects": ["writes a QC decision"],
        "documentation_key": "page.qc",
    },
    "custom/data-qc/functional/dimension-table": {
        "purpose": "Check X/Y/Z/T dimension consistency for functional scans.",
        "inputs": ["functional NIfTI headers"],
        "outputs": ["dimension table", "table download"],
        "side_effects": ["none; read-only"],
        "documentation_key": "page.qc",
    },
    "custom/data-qc/functional/mark-exclude": {
        "purpose": "Move functional scans to the excluded directory or restore them.",
        "inputs": ["functional scans", "exclusion records"],
        "outputs": ["exclusion state"],
        "side_effects": [
            "moves scans out of the BIDS tree",
            "restores previously excluded scans",
        ],
        "documentation_key": "page.qc",
    },
    "custom/data-qc/diffusion/visual-check": {
        "purpose": "Visual QC of diffusion images.",
        "inputs": ["diffusion NIfTI"],
        "outputs": ["montage view"],
        "side_effects": ["none; read-only"],
        "documentation_key": "page.qc",
    },
    "custom/data-qc/field-maps/visual-check": {
        "purpose": "Visual QC of field-map images with saved decisions.",
        "inputs": ["field-map NIfTI"],
        "outputs": ["montage view", "saved QC decision"],
        "side_effects": ["writes a QC decision to the QC database"],
        "documentation_key": "page.qc",
    },
    # --- fMRI preprocessing ----------------------------------------------
    "custom/fmri-analysis/preprocessing/fmri-dashboard": {
        "purpose": "Per-subject preprocessing completion status.",
        "inputs": ["preprocessing output directories"],
        "outputs": ["completion table"],
        "side_effects": ["none; rescans only"],
        "documentation_key": "page.preprocessing",
    },
    "custom/fmri-analysis/preprocessing/fmriprep-submit": {
        "purpose": "Upload inputs, submit fMRIPrep jobs, retrieve results and "
                   "manage remote state.",
        "inputs": ["BIDS tree", "HPC configuration"],
        "outputs": ["SLURM jobs", "job state", "downloaded fMRIPrep results"],
        "side_effects": [
            "uploads to the cluster",
            "submits, kills and restarts scheduler jobs",
            "downloads fMRIPrep results from the cluster to local storage",
            "removes remote working files",
            "clears recorded job state",
        ],
        "documentation_key": "page.preprocessing",
    },
    "custom/fmri-analysis/preprocessing/fmriprep-qc-reports": {
        "purpose": "Browse fMRIPrep QC reports.",
        "inputs": ["fMRIPrep QC outputs"],
        "outputs": ["report view"],
        "side_effects": ["none; read-only"],
        "documentation_key": "page.preprocessing",
    },
    "custom/fmri-analysis/preprocessing/xcp-d-pipeline": {
        "purpose": "Run XCP-D, manage its gate, retrieve outputs and clean up.",
        "inputs": ["fMRIPrep derivatives", "XCP-D configuration"],
        "outputs": [
            "XCP-D jobs",
            "FD summary",
            "gate approval state",
            "downloaded XCP-D outputs",
        ],
        "side_effects": [
            "uploads to the cluster",
            "submits, stops and cancels pipeline jobs",
            "removes local XCP-D outputs and remote files",
            "approves the thresholds gate",
            "downloads XCP-D outputs and QC reports",
        ],
        "documentation_key": "page.preprocessing",
    },
    "custom/fmri-analysis/preprocessing/xcp-d-qc-reports": {
        "purpose": "Review XCP-D QC, approve the gate and retrieve outputs.",
        "inputs": ["XCP-D QC outputs", "XCP-D pipeline state"],
        "outputs": ["report view", "gate approval state", "downloaded outputs"],
        "side_effects": [
            "approves the post-XCP-D QC gate",
            "downloads XCP-D outputs from the cluster",
            "downloads QC report HTML to the browser",
        ],
        "documentation_key": "page.preprocessing",
    },
    "custom/fmri-analysis/preprocessing/preprocessing-guide": {
        "purpose": "Open the standalone functional preprocessing guide in a new tab.",
        "inputs": ["generated functional preprocessing guide artifact"],
        "outputs": ["link to the published static preprocessing guide"],
        "side_effects": ["none; read-only"],
        "documentation_key": "page.preprocessing",
    },
    # --- fMRI subject level ----------------------------------------------
    "custom/fmri-analysis/subject-level/local-measures-viewer": {
        "purpose": "Browse subject-level local measures (fALFF/ReHo).",
        "inputs": ["local-measure derivatives"],
        "outputs": ["map view"],
        "side_effects": ["none; read-only"],
        "documentation_key": "page.analysis",
    },
    "custom/fmri-analysis/subject-level/seed-connectivity-viewer": {
        "purpose": "Browse subject-level seed connectivity maps.",
        "inputs": ["seed connectivity derivatives"],
        "outputs": ["map view"],
        "side_effects": ["none; read-only"],
        "documentation_key": "page.analysis",
    },
    "custom/fmri-analysis/subject-level/network-viewer": {
        "purpose": "Browse subject-level network connectivity matrices.",
        "inputs": ["network connectivity derivatives"],
        "outputs": ["matrix view"],
        "side_effects": ["none; read-only"],
        "documentation_key": "page.analysis",
    },
    "custom/fmri-analysis/subject-level/local-measures-coverage": {
        "purpose": "Show which subjects have local-measure outputs, with CSV export.",
        "inputs": ["XCP-D outputs"],
        "outputs": ["coverage table", "CSV download"],
        "side_effects": ["none; read-only"],
        "documentation_key": "page.analysis",
    },
    "custom/fmri-analysis/subject-level/submit-seed-connectivity": {
        "purpose": "Build, preview, submit and retrieve seed connectivity jobs.",
        "inputs": ["XCP-D outputs", "seed catalogue", "HPC configuration"],
        "outputs": ["command preview", "scheduler jobs", "downloaded results"],
        "side_effects": [
            "uploads to the cluster",
            "submits scheduler jobs",
            "removes remote files",
            "downloads results",
        ],
        "documentation_key": "page.analysis",
    },
    "custom/fmri-analysis/subject-level/submit-network-connectivity": {
        "purpose": "Build, preview, run, monitor and retrieve network connectivity jobs locally or on the cluster.",
        "inputs": ["XCP-D outputs", "staged volumetric atlases", "atlas selection", "HPC configuration"],
        "outputs": ["command preview", "local connectivity matrices", "scheduler jobs", "downloaded results"],
        "side_effects": [
            "runs local network connectivity computation",
            "uploads to the cluster",
            "submits scheduler jobs",
            "cancels scheduler jobs",
            "downloads results",
            "removes remote files",
        ],
        "documentation_key": "page.analysis",
    },
    "custom/fmri-analysis/subject-level/effective-connectivity": {
        "purpose": "Effective connectivity analysis placeholder page.",
        "inputs": ["none; not implemented"],
        "outputs": ["placeholder message"],
        "side_effects": ["none; not implemented"],
        "documentation_key": "page.analysis",
    },
    "custom/fmri-analysis/subject-level/functional-analysis-guide": {
        "purpose": "Open the standalone functional analysis guide in a new tab.",
        "inputs": ["generated functional analysis guide artifact"],
        "outputs": ["link to the published static analysis guide"],
        "side_effects": ["none; read-only"],
        "documentation_key": "page.analysis",
    },
    # --- fMRI group level -------------------------------------------------
    "custom/fmri-analysis/group-level/submit-group-statistics": {
        "purpose": "Build, validate, run locally or submit, and retrieve group statistics.",
        "inputs": ["subject-level outputs", "design matrices", "participant covariates", "HPC configuration"],
        "outputs": ["command preview", "local group statistics", "scheduler jobs", "downloaded results"],
        "side_effects": [
            "runs local group statistics",
            "submits scheduler jobs",
            "removes remote files",
            "downloads results",
            "auto-excludes subjects above the FD threshold",
        ],
        "documentation_key": "page.analysis",
    },
    "custom/fmri-analysis/group-level/group-results-viewer": {
        "purpose": "View group statistical maps and run cluster analysis.",
        "inputs": ["group statistics outputs", "atlas labels"],
        "outputs": ["map view", "cluster tables"],
        "side_effects": ["runs a local cluster analysis"],
        "documentation_key": "page.analysis",
    },
    "custom/fmri-analysis/group-level/results-summary": {
        "purpose": "Summarise group results, regenerate missing outputs and export reports.",
        "inputs": ["group statistics outputs"],
        "outputs": ["summary view", "HTML report"],
        "side_effects": [
            "deletes analysis results",
            "runs local cluster analysis",
            "generates and downloads an HTML report",
        ],
        "documentation_key": "page.analysis",
    },
    # --- Settings ---------------------------------------------------------
    "custom/settings": {
        "purpose": "Edit project, path, tool, ROI, profile configuration and manage user accounts.",
        "inputs": ["configuration files", "user edits"],
        "outputs": ["updated configuration files", "configuration exports"],
        "side_effects": [
            "rewrites configuration files",
            "resets sections to defaults",
            "adds, updates and deletes ROI and profile definitions",
            "writes user accounts and password hashes to the accounts file",
        ],
        "documentation_key": "page.settings",
    },
    # --- dMRI preprocessing: FastSurfer ACT-HSVS --------------------------
    "custom/dmri-analysis/preprocessing/fastsurfer-dashboard": {
        "purpose": "Per-session FastSurfer completion, identity and approval "
                   "status from a cached local scan.",
        "inputs": ["local BIDS tree", "identity review ledger",
                   "local FastSurfer run state"],
        "outputs": ["completion table", "cohort refusal list",
                    "local run summary"],
        "side_effects": [
            "caches the local completion scan in session state",
            "recomputes that cached scan on an explicit rescan",
        ],
        "documentation_key": "page.fastsurfer",
    },
    "custom/dmri-analysis/preprocessing/fastsurfer-upload-t1-prep": {
        "purpose": "Record FastSurfer input approvals, transfer approved T1w "
                   "runs and drive T1 preparation jobs plus their evidence.",
        "inputs": ["local BIDS tree", "identity review ledger",
                   "approval ledger", "cluster connection"],
        "outputs": ["approval ledger events", "remote source copy",
                    "T1 preparation jobs", "verified T1 bundle"],
        "side_effects": [
            "appends approval and revocation events to the local approval ledger",
            "uploads approved T1w runs to the isolated remote source copy",
            "submits T1 preparation jobs to the remote scheduler",
            "reconciles and voids T1 preparation records",
            "writes local T1 preparation submission state files under the "
            "project .neuconn state",
            "writes the local verified T1 bundle JSON under the project .neuconn "
            "state",
        ],
        "documentation_key": "page.fastsurfer",
    },
    "custom/dmri-analysis/preprocessing/fastsurfer-processing": {
        "purpose": "Record image and pool gates, build the fixed-roster run "
                   "spec and submit approved FastSurfer actions.",
        "inputs": ["verified T1 bundle", "image target", "capability evidence",
                   "pool inventory", "cluster connection"],
        "outputs": ["image target record", "capability evidence record",
                    "pool inventory", "run record", "submitted jobs"],
        "side_effects": [
            "writes the local image-target metadata file and its history",
            "writes the local capability-evidence metadata file and its history",
            "writes the local pool-inventory metadata file and its history",
            "creates the local run record of a spec",
            "submits approved actions to the remote scheduler",
            "appends action audit events to the local run action log",
            "clears a stuck staging-cleanup flag",
        ],
        "documentation_key": "page.fastsurfer",
    },
    "custom/dmri-analysis/preprocessing/fastsurfer-monitoring": {
        "purpose": "Poll the scheduler read-only, reconcile unconfirmed "
                   "submissions and register new attempts.",
        "inputs": ["local run state", "cluster connection"],
        "outputs": ["merged task observations", "reconciliation outcome",
                    "new attempt registration"],
        "side_effects": [
            "updates the local run state JSON with merged scheduler observations",
            "reconciles and voids unconfirmed submission records",
            "registers a new attempt id for one task",
            "appends action audit events to the local run action log",
            "reads and releases the remote run lock",
        ],
        "documentation_key": "page.fastsurfer",
    },
    "custom/dmri-analysis/preprocessing/fastsurfer-download": {
        "purpose": "Evaluate remote task QC and download one completed attempt "
                   "with full hash verification.",
        "inputs": ["local run state", "remote subject outputs",
                   "cluster connection"],
        "outputs": ["QC report", "verified local outputs",
                    "DOWNLOAD_VERIFIED.json marker"],
        "side_effects": [
            "reads remote subject files and statistics",
            "copies verified outputs from the cluster to local storage",
            "writes the local verified-download marker and action log",
        ],
        "documentation_key": "page.fastsurfer",
    },
    "custom/dmri-analysis/preprocessing/fastsurfer-cleanup": {
        "purpose": "Remove remote staging or T1 preparation directories after a "
                   "verified download.",
        "inputs": ["verified download marker", "local run state",
                   "cluster connection"],
        "outputs": ["cleanup audit marker", "removed remote staging"],
        "side_effects": [
            "removes the remote run staging directory or one T1 preparation "
            "directory",
            "writes the local CLEANED audit marker",
            "appends a cleanup action audit event to the local run action log",
            "clears a stuck staging-cleanup flag",
        ],
        "documentation_key": "page.fastsurfer",
    },

}


class RegistryError(RuntimeError):
    """Raised when discovery or a registry check fails."""


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def _preceding_guidance_key(node, parents) -> str | None:
    """Return the key of a canonical inline_guidance caption right before *node*.

    ``parents`` maps a node to its parent. Walk up to the enclosing statement,
    then inspect the immediately preceding sibling statement.
    """
    stmt = node
    while stmt is not None and not isinstance(stmt, ast.stmt):
        stmt = parents.get(stmt) if isinstance(parents, dict) else None
    if stmt is None:
        return None

    container = parents.get(stmt) if isinstance(parents, dict) else None
    body = None
    for attr in ("body", "orelse", "finalbody"):
        candidate = getattr(container, attr, None)
        if isinstance(candidate, list) and stmt in candidate:
            body = candidate
            break
    if body is None:
        return None

    index = body.index(stmt)
    if index == 0:
        return None
    prev = body[index - 1]
    if not (isinstance(prev, ast.Expr) and isinstance(prev.value, ast.Call)):
        return None
    call = prev.value
    func = call.func
    if not (
        isinstance(func, ast.Attribute)
        and func.attr == "caption"
        and isinstance(func.value, ast.Name)
        and func.value.id == "st"
        and call.args
    ):
        return None
    inner = call.args[0]
    if (
        isinstance(inner, ast.Call)
        and isinstance(inner.func, ast.Attribute)
        and inner.func.attr == "inline_guidance"
        and isinstance(inner.func.value, ast.Name)
        and inner.func.value.id == "ui_help"
        and len(inner.args) == 1
        and isinstance(inner.args[0], ast.Constant)
        and isinstance(inner.args[0].value, str)
    ):
        return inner.args[0].value
    return None


def _attached_canonical_key(help_node: ast.AST | None) -> str | None:
    """Return the key of an attached ``help=ui_help.resolve_tooltip("<key>")``.

    Only this exact direct call counts. Anything else (a plain string, a
    variable, a different helper, a dynamic expression) returns ``None`` so the
    control is still treated as lacking canonical help.
    """
    if help_node is None:
        return None
    if not isinstance(help_node, ast.Call):
        return None
    func = help_node.func
    if not (
        isinstance(func, ast.Attribute)
        and func.attr == "resolve_tooltip"
        and isinstance(func.value, ast.Name)
        and func.value.id == "ui_help"
    ):
        return None
    if len(help_node.args) != 1:
        return None
    arg = help_node.args[0]
    if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
        return None
    return arg.value


def _literal(node: ast.AST | None) -> str | None:
    """Literal-only string value, or ``None`` for a dynamic expression.

    This is what goes into the *anchor* (and therefore into ``control_id``), so
    it must stay stable and must never contain invented text.
    """
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = [_literal(value) for value in node.values]
        concrete = [part for part in parts if part]
        return "".join(concrete) if concrete else None
    return None


def _string_fragments(node: ast.AST | None) -> list[str] | None:
    """Deterministic literal fragments of a possibly dynamic string expression.

    Unlike :func:`_literal` this deliberately returns *partial* evidence: an
    f-string contributes its literal pieces and an unresolved name contributes
    nothing.  ``None`` means "unknown", which is different from "empty".
    """
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        out: list[str] = []
        for value in node.values:
            fragments = _string_fragments(value)
            if fragments:
                out.extend(fragments)
        return out
    if isinstance(node, ast.IfExp):
        left = _string_fragments(node.body) or []
        right = _string_fragments(node.orelse) or []
        if not left and not right:
            return None
        return left + right
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _string_fragments(node.left) or []
        right = _string_fragments(node.right) or []
        if not left and not right:
            return None
        return left + right
    return None


def _collect_name_bindings(scope: ast.AST) -> dict[str, list[list[str]]]:
    """Map every name assigned in *scope* to its literal string fragments."""
    bindings: dict[str, list[list[str]]] = {}
    for node in ast.walk(scope):
        if not isinstance(node, ast.Assign):
            continue
        fragments = _string_fragments(node.value)
        if not fragments:
            continue
        for target in node.targets:
            for name in _target_names(target):
                bindings.setdefault(name, []).append(fragments)
    return bindings


def _target_names(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, (ast.Tuple, ast.List)):
        names: list[str] = []
        for element in node.elts:
            names.extend(_target_names(element))
        return names
    return []


def _resolve_string(node: ast.AST | None, bindings: dict[str, list[list[str]]]) -> str | None:
    """Resolve a string expression to reviewable evidence text, or ``None``."""
    if node is None:
        return None
    if isinstance(node, ast.Name):
        fragments = bindings.get(node.id)
        if not fragments:
            return None
        joined = " ".join(" ".join(group) for group in fragments).strip()
        return joined or None
    fragments = _string_fragments(node)
    if fragments is None:
        return None
    joined = " ".join(fragments).strip()
    return joined or None


def _is_st_owner(node: ast.AST) -> bool:
    """True when *node* is ``st`` or ``st.sidebar``.

    Retained for the focused discovery tests; full discovery uses
    :func:`_receiver_kind`, which also follows column / container aliases.
    """
    return _receiver_kind(node, {}) in {"st", "sidebar"}


#: Receiver kinds.  ``st`` and ``sidebar`` accept every widget; ``container``
#: is a ``DeltaGenerator`` returned by one of ``DELTA_GENERATOR_FACTORIES``.
_RECEIVER_KINDS = frozenset({"st", "sidebar", "container"})


def _receiver_kind(node: ast.AST, known: dict[str, set[str]]) -> str | None:
    """Classify a widget receiver expression, or ``None`` if unexplained."""
    if isinstance(node, ast.Name):
        if node.id == "st":
            return "st"
        kinds = known.get(node.id)
        if not kinds or len(kinds) != 1:
            return None
        return next(iter(kinds))
    if isinstance(node, ast.Attribute):
        inner = _receiver_kind(node.value, known)
        if inner is None:
            return None
        if node.attr == "sidebar":
            return "sidebar"
        if node.attr in DELTA_GENERATOR_FACTORIES:
            return "container"
        return None
    if isinstance(node, ast.Subscript):
        return _receiver_kind(node.value, known)
    if isinstance(node, ast.Call):
        func = node.func
        if not isinstance(func, ast.Attribute):
            return None
        if func.attr not in DELTA_GENERATOR_FACTORIES:
            return None
        inner = _receiver_kind(func.value, known)
        if inner is None:
            return None
        return "sidebar" if func.attr == "sidebar" else "container"
    return None


def _collect_receiver_bindings(tree: ast.Module) -> dict[str, set[str]]:
    """Every name bound in *tree*, mapped to the set of receiver kinds it takes.

    A name is only usable as a widget receiver when **every** binding of it in
    the module resolves to a known kind; a single unknown binding makes the name
    unexplained so that a widget call on it fails loudly instead of vanishing.
    Bindings are resolved to a fixpoint so that an alias defined after its first
    use (``sidebar = st.sidebar``) is still resolved.
    """
    assignments: list[tuple[list[str], ast.AST]] = []
    for node in ast.walk(tree):
        value: ast.AST | None = None
        targets: list[ast.AST] = []
        if isinstance(node, ast.Assign):
            value = node.value
            targets = list(node.targets)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            value = node.value
            targets = [node.target]
        if value is None:
            continue
        names: list[str] = []
        for target in targets:
            names.extend(_target_names(target))
        if names:
            assignments.append((names, value))

    kinds: dict[str, set[str]] = {}
    for _ in range(len(assignments) + 2):
        changed = False
        fresh: dict[str, set[str]] = {}
        for names, value in assignments:
            kind = _receiver_kind(value, kinds) or "unknown"
            for name in names:
                fresh.setdefault(name, set()).add(kind)
        if fresh != kinds:
            kinds = fresh
            changed = True
        if not changed:
            break
    return kinds


def _enclosing_context(
    node: ast.AST, parents: dict[ast.AST, ast.AST]
) -> tuple[tuple[str, ...], str | None]:
    """Enclosing ``with`` labels and the innermost enclosing function name.

    A ``with`` item is usually a *call* (``with st.expander("..."):``), so the
    caption has to be read from the call's first argument rather than from the
    context expression itself.
    """
    labels: list[str] = []
    function: str | None = None
    current: ast.AST | None = node
    while current is not None:
        current = parents.get(current)
        if current is None:
            break
        if isinstance(current, ast.With):
            for item in current.items:
                expr = item.context_expr
                if not isinstance(expr, ast.Call) or not expr.args:
                    continue
                func = expr.func
                # Only ``st.expander`` / ``st.popover`` captions are *visible*
                # evidence.  ``with st.form("add_roi_form")`` carries an internal
                # key, and using it classified every field of the ROI form as an
                # admin action.
                if not isinstance(func, ast.Attribute):
                    continue
                if func.attr not in WITH_LABEL_FACTORIES:
                    continue
                fragments = _string_fragments(expr.args[0])
                if fragments:
                    labels.append(" ".join(fragments))
        elif isinstance(current, ast.FunctionDef) and function is None:
            function = current.name
    return tuple(labels), function


def _annotations_for(source: str, function: str | None, label: str | None) -> tuple[str, ...]:
    notes: list[str] = []
    for annotation in CONTEXT_ANNOTATIONS:
        if annotation["source"] != source:
            continue
        if annotation["function"] != function:
            continue
        wanted = annotation["label"]
        if wanted is not None and wanted != label:
            continue
        notes.append(annotation["note"])
    return tuple(notes)


@dataclass
class Control:
    source: str
    line: int
    widget: str
    label: str | None
    key: str | None
    help_text: str | None
    occurrence: int = 1
    #: Resolved evidence for dynamic label / key / help expressions.  Never part
    #: of the anchor, so anchors stay exact and stable.
    resolved_label: str | None = None
    resolved_key: str | None = None
    resolved_help: str | None = None
    #: Enclosing ``with`` labels (expander / form / tab / container captions).
    with_labels: tuple[str, ...] = ()
    #: Innermost enclosing function name, or ``None`` at module level.
    function: str | None = None
    #: Reviewed ``CONTEXT_ANNOTATIONS`` notes that apply to exactly this control.
    annotations: tuple[str, ...] = ()
    risk_families: tuple[str, ...] = field(default_factory=tuple)
    canonical_help_key: str | None = None
    #: Exact canonical key attached as ``help=ui_help.resolve_tooltip('<key>')``.
    #: ``None`` when help is absent or is not a recognised canonical call.
    attached_canonical_key: str | None = None
    #: Key of an always-visible ``st.caption(ui_help.inline_guidance('<key>'))``
    #: immediately preceding this control (used for help-incapable widgets).
    guidance_caption_key: str | None = None

    def anchor(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "line": self.line,
            "widget": self.widget,
            "label": self.label,
            "key": self.key,
            "occurrence": self.occurrence,
        }

    def control_id(self) -> str:
        payload = json.dumps(self.anchor(), sort_keys=True, ensure_ascii=False)
        return "ctl_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _normalise(text: str) -> str:
        """Underscores become spaces; **hyphens are preserved**.

        Preserving hyphens is what keeps ``Band-stop min`` and
        ``drag-and-drop`` from matching the ``stop`` / ``drop`` risk verbs: the
        verb rules use a ``(?<![\\w-])`` guard, which only works while the
        hyphen is still there.
        """
        return text.replace("_", " ")

    def match_text(self) -> str:
        """Primary deterministic text: literal label + literal key.

        Underscores are normalised to spaces so that a widget key such as
        ``submit_seed_scan_clean_all`` matches the same word patterns as an
        equivalent label.  This keeps classification deterministic for
        dynamic-label controls that only carry a key.
        """
        parts = [part for part in (self.label, self.key) if part]
        return self._normalise(" ".join(parts))

    def widget_evidence(self) -> str:
        return WIDGET_EVIDENCE.get(self.widget, "")

    def secondary_evidence(self) -> str:
        """Everything except the primary text; used as classification tier 2."""
        parts = [
            self.resolved_label,
            self.resolved_key,
            self.help_text,
            self.resolved_help,
            self.widget_evidence(),
            *self.with_labels,
            *self.annotations,
        ]
        return self._normalise(" ".join(part for part in parts if part))

    def evidence_text(self) -> str:
        """Full deterministic evidence, used for canonical key selection.

        The enclosing function name is deliberately **not** included: adding it
        made ``Download Results`` inside ``render_download_cleanup`` resolve to
        ``destructive.remove_remote_files``.  Where a function really is the
        only origin evidence, a reviewed ``CONTEXT_ANNOTATIONS`` entry says so
        explicitly instead.
        """
        return self._normalise(
            " ".join(
                part
                for part in (self.match_text(), self.secondary_evidence())
                if part
            )
        )


def _classify(control: Control) -> tuple[str, ...]:
    """Risk families for *control*, first non-empty evidence tier wins.

    Tier 1 is the primary text (literal label + key).  Tier 2 is the ``help=``
    text.  Tier 3 is the enclosing context plus reviewed annotations.  Using
    tiers rather than a union keeps a verbose help string from inflating an
    already-classified control, while still catching controls whose own label
    carries no risk word (for example ``Cleanup Remote``).
    """
    primary = control.match_text()
    stripped = _LEADING_DECORATION_RE.sub("", primary).strip()
    secondary = control.secondary_evidence()
    combined = f"{primary} {secondary}".strip()

    compiled = compiled_risk_patterns()
    excluded = any(
        pattern.search(stripped) for pattern in compiled_non_high_risk()
    )
    override_families = {
        family
        for pattern, family in compiled_high_risk_overrides()
        if pattern.search(combined)
    }
    if excluded and not override_families:
        return ()

    for text in (primary, secondary):
        if not text.strip():
            continue
        families = {
            family
            for family, patterns in compiled.items()
            if any(pattern.search(text) for pattern in patterns)
        }
        if families:
            return tuple(sorted(families | override_families))
    return tuple(sorted(override_families))


def _select_key(control: Control) -> str | None:
    """Canonical help key, chosen by the first matching rule.

    Order of precedence:

    1. ``WIDGET_KEY_OVERRIDES`` — a ``st.download_button`` is always a browser
       download, whatever its label and surroundings say.
    2. :func:`_origin_key` — decides cluster transfer vs browser download when
       the primary text names only the verb.
    3. ``KEY_RULES`` over the **primary** text, then over the **secondary**
       evidence.  Tiering matters: consulting everything at once let an
       enclosing ``st.expander`` caption decide the key for a control whose own
       label said something else — ``Restart Selected`` inside
       "⚡ Kill & Restart Individual Tasks" resolved to
       ``destructive.kill_hpc_job``.
    4. The risk-family fallback.
    """
    override = WIDGET_KEY_OVERRIDES.get(control.widget)
    if override is not None:
        return override

    origin = _origin_key(control)
    if origin is not None:
        return origin

    for text in (control.match_text(), control.secondary_evidence()):
        if not text.strip():
            continue
        for pattern, key in compiled_key_rules():
            if pattern.search(text):
                return key
    if control.risk_families:
        return FAMILY_FALLBACK_KEY[control.risk_families[0]]
    return None


def a3_sources(repo_root: Path) -> list[str]:
    """The A3 discovery scope: A1 canonical sources + reviewed helper modules."""
    baseline = json.loads(
        (repo_root / BASELINE.relative_to(REPO_ROOT)).read_text(encoding="utf-8")
    )
    inventory = baseline["inventory"]
    sources = (
        {route["source_path"] for route in inventory["custom_routes"]}
        | {route["source_path"] for route in inventory["native_routes"]}
        | {entry["defined_in"] for entry in inventory["shared_renderers"]}
        | {entry["source_path"] for entry in A3_SHARED_HELPER_SOURCES}
    )
    return sorted(sources)


def _parse_source(repo_root: Path, rel: str) -> ast.Module:
    path = repo_root / rel
    if not path.is_file():
        raise RegistryError(f"canonical source does not exist: {rel}")
    try:
        raw = path.read_bytes()
        source = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RegistryError(f"cannot read {rel}: {exc}") from exc
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            return ast.parse(source)
    except SyntaxError as exc:
        raise RegistryError(f"cannot parse {rel}: {exc}") from exc


def _widget_calls(tree: ast.Module) -> list[tuple[ast.Call, ast.Attribute]]:
    calls: list[tuple[ast.Call, ast.Attribute]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        if func.attr not in ACTIONABLE_WIDGETS:
            continue
        calls.append((node, func))
    return calls


def _control_from_call(
    rel: str,
    node: ast.Call,
    func: ast.Attribute,
    bindings: dict[str, list[list[str]]],
    parents: dict[ast.AST, ast.AST],
    seen: dict[tuple[str, str | None, str | None], int],
) -> Control:
    label_node = node.args[0] if node.args else None
    label = _literal(label_node)
    key_node: ast.AST | None = None
    help_node: ast.AST | None = None
    for keyword in node.keywords:
        if keyword.arg == "key":
            key_node = keyword.value
        elif keyword.arg == "help":
            help_node = keyword.value
    key = _literal(key_node)

    signature = (func.attr, label, key)
    seen[signature] = seen.get(signature, 0) + 1

    with_labels, function = _enclosing_context(node, parents)

    attached_key = _attached_canonical_key(help_node)
    caption_key = _preceding_guidance_key(node, parents)

    control = Control(
        source=rel,
        line=node.lineno,
        widget=func.attr,
        label=label,
        key=key,
        help_text=_literal(help_node),
        occurrence=seen[signature],
        resolved_label=_resolve_string(label_node, bindings),
        resolved_key=_resolve_string(key_node, bindings),
        resolved_help=_resolve_string(help_node, bindings),
        with_labels=with_labels,
        function=function,
        annotations=_annotations_for(rel, function, label),
    )
    control.risk_families = _classify(control)
    control.canonical_help_key = _select_key(control)
    control.attached_canonical_key = attached_key
    control.guidance_caption_key = caption_key
    return control


def discover_controls(repo_root: Path) -> list[Control]:
    """Discover every actionable Streamlit control in the A3 scope.

    Raises :class:`RegistryError` when any actionable widget call in scope has a
    receiver that cannot be proven to be ``st``, ``st.sidebar`` or a
    ``DeltaGenerator`` produced by one of ``DELTA_GENERATOR_FACTORIES``.
    """
    controls: list[Control] = []
    for rel in a3_sources(repo_root):
        tree = _parse_source(repo_root, rel)
        parents: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        bindings = _collect_name_bindings(tree)
        kinds = _collect_receiver_bindings(tree)

        seen: dict[tuple[str, str | None, str | None], int] = {}
        for node, func in _widget_calls(tree):
            if _receiver_kind(func.value, kinds) is None:
                raise RegistryError(
                    "unexplained Streamlit widget receiver: "
                    f"{rel}:{node.lineno}: {ast.unparse(func.value)}.{func.attr}"
                )
            controls.append(
                _control_from_call(rel, node, func, bindings, parents, seen)
            )

    controls.sort(key=lambda c: (c.source, c.line, c.widget, c.occurrence))
    return controls


def widget_call_audit(repo_root: Path) -> dict[str, Any]:
    """Reconcile every actionable widget call in scope against discovery.

    Returns the total number of actionable widget calls, the number discovered
    and the list of calls whose receiver could not be explained.  ``--check``
    and ``--write`` both fail when ``unexplained`` is non-empty or when the two
    counts disagree.
    """
    total = 0
    discovered = 0
    unexplained: list[str] = []
    for rel in a3_sources(repo_root):
        tree = _parse_source(repo_root, rel)
        kinds = _collect_receiver_bindings(tree)
        for node, func in _widget_calls(tree):
            total += 1
            if _receiver_kind(func.value, kinds) is None:
                unexplained.append(
                    f"{rel}:{node.lineno}: {ast.unparse(func.value)}.{func.attr}"
                )
            else:
                discovered += 1
    return {
        "total_calls": total,
        "discovered": discovered,
        "unexplained": unexplained,
    }


# ---------------------------------------------------------------------------
# Registry construction
# ---------------------------------------------------------------------------


def _detail_hash(detail: str) -> str:
    return hashlib.sha256(detail.encode("utf-8")).hexdigest()[:32]


RATCHET_BASELINE = REGISTRY_DIR / "ratchet_baseline.json"


def _exception_id_digest(exceptions: list[dict[str, Any]]) -> str:
    ids = sorted(entry["id"] for entry in exceptions)
    return hashlib.sha256(
        json.dumps(ids, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def validate_ratchet_reason(reason: str | None) -> str:
    """Return an acceptable ``--ratchet-reason`` or raise.

    A boilerplate reason is rejected: an increase must be attributable to a
    specific, reviewed decision, not to "the script regenerated the file".
    """
    text = (reason or "").strip()
    if not text:
        raise RegistryError(
            "a per-family exception increase requires --ratchet-reason; "
            "a boilerplate or empty reason is refused"
        )
    if text in BOILERPLATE_RATCHET_REASONS:
        raise RegistryError(
            f"refusing boilerplate --ratchet-reason {text!r}; name the specific "
            "reviewed change that justifies the increase"
        )
    if len(text) < MIN_RATCHET_REASON_LENGTH:
        raise RegistryError(
            f"--ratchet-reason is too short ({len(text)} < "
            f"{MIN_RATCHET_REASON_LENGTH}); name the specific reviewed change"
        )
    return text


def ratchet_increases(
    counts: dict[str, int], previous: dict[str, Any] | None
) -> list[str]:
    """Families whose count grew relative to the committed baseline."""
    if previous is None:
        return []
    current = previous.get("current", {})
    return sorted(
        family
        for family in FAMILIES
        if counts.get(family, 0) > current.get(family, 0)
    )


def _baseline_needs_migration(previous: dict[str, Any] | None) -> bool:
    """True when *previous* predates the attribution requirement."""
    if previous is None:
        return True
    if previous.get("attribution_note") != ATTRIBUTION_NOTE:
        return True
    return any(
        not str(entry.get("attribution", "")).strip()
        for entry in previous.get("history", [])
    )


def build_ratchet_baseline(
    exception_registry: dict[str, Any],
    previous: dict[str, Any] | None,
    reason: str | None,
    reviewer: str,
) -> dict[str, Any]:
    """Build the ratchet baseline, appending an auditable history entry.

    The baseline is what makes the ratchet real. ``exception_registry.json``
    alone allows silent inflation (raise ``ratchet_limits`` and the equality
    check passes), so the committed baseline pins the counts AND a digest of the
    exception id set, and records every change in an append-only history that
    must carry a reviewer, a reason and an attribution note.

    * A write that changes nothing appends **no** history entry and leaves the
      file byte-identical, so a no-op regeneration cannot be used to launder a
      later increase.
    * Any appended revision requires a validated ``reason``: empty and
      boilerplate reasons are refused, and a reason that merely repeats the
      previous revision is refused, so a decrease followed by a re-inflation
      still needs a *new* reason.
    * ``reviewer`` must be supplied explicitly by the caller; it is never
      stamped silently.
    """
    counts = dict(exception_registry["ratchet_limits"])
    digest = _exception_id_digest(exception_registry["exceptions"])

    history: list[dict[str, Any]] = []
    if previous is not None:
        history = [dict(entry) for entry in previous.get("history", [])]

    unchanged = (
        previous is not None
        and previous.get("current") == counts
        and previous.get("exception_id_digest") == digest
        and not _baseline_needs_migration(previous)
    )
    if unchanged:
        # No-op write: keep the file byte-identical, append nothing.
        return previous  # type: ignore[return-value]

    accepted = validate_ratchet_reason(reason)
    if history and history[-1].get("reason") == accepted:
        raise RegistryError(
            "--ratchet-reason repeats the previous revision's reason; an "
            "increase (including a decrease followed by a re-inflation) "
            "requires a new reason"
        )

    # One-time migration of pre-attribution history entries. The entries keep
    # their revision numbers, counts and digests; only the attribution note is
    # backfilled so the whole file satisfies the current invariant.
    for entry in history:
        entry.setdefault("attribution", ATTRIBUTION_NOTE)

    revision = (history[-1]["revision"] + 1) if history else 1
    history.append(
        {
            "revision": revision,
            "reviewer": reviewer,
            "reason": accepted,
            "attribution": ATTRIBUTION_NOTE,
            "counts": counts,
            "exception_id_digest": digest,
        }
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "stage": STAGE,
        "owner": REVIEWER,
        "attribution_note": ATTRIBUTION_NOTE,
        "current": counts,
        "exception_id_digest": digest,
        "history": history,
    }


def _check_ratchet(
    exception_registry: dict[str, Any], baseline: dict[str, Any]
) -> list[str]:
    """Verify the ratchet baseline against the exception registry."""
    problems: list[str] = []

    limits = exception_registry["ratchet_limits"]
    actual: dict[str, int] = {family: 0 for family in FAMILIES}
    for entry in exception_registry["exceptions"]:
        actual[entry["family"]] = actual.get(entry["family"], 0) + 1

    # 1. Equality: actual counts must equal the committed limits.
    for family in FAMILIES:
        if actual[family] != limits.get(family):
            problems.append(
                f"ratchet mismatch for {family}: actual={actual[family]} "
                f"limit={limits.get(family)}"
            )

    # 2. Limits must equal the pinned baseline. Raising a limit in
    #    exception_registry.json without updating the baseline is unauthorised.
    for family in FAMILIES:
        if limits.get(family) != baseline.get("current", {}).get(family):
            problems.append(
                f"unauthorised ratchet limit change for {family}: "
                f"limit={limits.get(family)} baseline={baseline.get('current', {}).get(family)}"
            )

    # 3. The exception id set must match the pinned digest.
    digest = _exception_id_digest(exception_registry["exceptions"])
    if digest != baseline.get("exception_id_digest"):
        problems.append(
            "exception id set does not match the ratchet baseline digest; "
            "regenerate the baseline deliberately"
        )

    # 4. History must be append-only and fully attributed.
    history = baseline.get("history", [])
    if not history:
        problems.append("ratchet baseline has no history entries")
    for entry in history:
        if entry.get("reviewer") != REVIEWER:
            problems.append(
                f"ratchet history revision {entry.get('revision')} has wrong reviewer"
            )
        if not str(entry.get("reason", "")).strip():
            problems.append(
                f"ratchet history revision {entry.get('revision')} has no reason"
            )
        if not str(entry.get("attribution", "")).strip():
            problems.append(
                f"ratchet history revision {entry.get('revision')} has no "
                "attribution note"
            )
    if history:
        latest = history[-1]
        if latest.get("counts") != baseline.get("current"):
            problems.append(
                "latest ratchet history entry does not match baseline current counts"
            )
        # The latest history entry must describe the *current* exception set,
        # not merely the current counts.
        if latest.get("exception_id_digest") != baseline.get("exception_id_digest"):
            problems.append(
                "latest ratchet history digest does not match the baseline digest"
            )
    revisions = [entry.get("revision") for entry in history]
    if revisions != sorted(revisions) or len(revisions) != len(set(revisions)):
        problems.append("ratchet history revisions are not strictly increasing")

    if baseline.get("attribution_note") != ATTRIBUTION_NOTE:
        problems.append(
            "ratchet baseline is missing the attribution note; attribution is an "
            "auditable assertion, not cryptographic proof"
        )

    return problems


def _page_family(route_id: str) -> str:
    if route_id.startswith("native:"):
        return "native"
    parts = route_id.split("/")
    if len(parts) < 2:
        return "settings"
    category = parts[1]
    if category == "data-ingest":
        return "data-ingest"
    if category == "data-qc":
        return "data-qc"
    if category == "settings":
        return "settings"
    if category == "fmri-analysis":
        return "fmri-analysis"
    if category == "dmri-analysis":
        return "dmri-analysis"
    return "settings"


def build_page_registry(repo_root: Path) -> dict[str, Any]:
    baseline = json.loads(
        (repo_root / BASELINE.relative_to(REPO_ROOT)).read_text(encoding="utf-8")
    )
    inventory = baseline["inventory"]

    route_ids = [route["id"] for route in inventory["custom_routes"]]
    route_ids += [route["id"] for route in inventory["native_routes"]]

    missing = sorted(set(route_ids) - set(PAGE_METADATA))
    extra = sorted(set(PAGE_METADATA) - set(route_ids))
    if missing:
        raise RegistryError(f"page metadata missing for A1 routes: {missing}")
    if extra:
        raise RegistryError(f"page metadata for unknown routes: {extra}")

    pages: list[dict[str, Any]] = []
    for route in inventory["custom_routes"]:
        meta = PAGE_METADATA[route["id"]]
        pages.append(
            {
                "id": route["id"],
                "kind": "custom",
                "source_path": route["source_path"],
                "family": _page_family(route["id"]),
                "labels": route["labels"],
                "purpose": meta["purpose"],
                "inputs": meta["inputs"],
                "outputs": meta["outputs"],
                "side_effects": meta["side_effects"],
                "metadata_scope": _metadata_scope(route["id"]),
                "documentation_key": meta["documentation_key"],
            }
        )
    shared = [
        {
            "id": entry["id"],
            "source_path": entry["defined_in"],
            "role": entry["role"],
            "documentation_key": "page.shared_renderer",
        }
        for entry in inventory["shared_renderers"]
    ]

    helpers = [
        {
            "id": entry["id"],
            "source_path": entry["source_path"],
            "role": entry["role"],
            "documentation_key": entry["documentation_key"],
            "imported_by": list(entry["imported_by"]),
            "review": entry["review"],
        }
        for entry in A3_SHARED_HELPER_SOURCES
    ]

    return {
        "schema_version": SCHEMA_VERSION,
        "stage": STAGE,
        "owner": REVIEWER,
        "source_of_truth": "docs/developer/ui-page-inventory.json",
        "counts": {
            "pages": len(pages),
            "shared_renderers": len(shared),
            "shared_helpers": len(helpers),
            "reviewed_exclusions": len(A3_REVIEWED_EXCLUSIONS),
        },
        "pages": sorted(pages, key=lambda item: item["id"]),
        "shared_renderers": sorted(shared, key=lambda item: item["id"]),
        "shared_helpers": sorted(helpers, key=lambda item: item["id"]),
        "reviewed_exclusions": [
            dict(entry) for entry in A3_REVIEWED_EXCLUSIONS
        ],
    }


def build_high_risk_registry(controls: list[Control]) -> dict[str, Any]:
    actions = []
    for control in controls:
        if not control.risk_families:
            continue
        key = control.canonical_help_key
        if key is None:
            raise RegistryError(
                f"high-risk control without canonical key: {control.anchor()}"
            )
        actions.append(
            {
                "control_id": control.control_id(),
                "anchor": control.anchor(),
                "risk_families": list(control.risk_families),
                "canonical_help_key": key,
                "required_consequence_key": key,
                "required_recovery_key": key,
                "required_documentation_key": key,
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "stage": STAGE,
        "owner": REVIEWER,
        "classification_rules": {
            family: list(patterns) for family, patterns in RISK_PATTERNS.items()
        },
        "non_high_risk_rules": list(NON_HIGH_RISK_PATTERNS),
        "high_risk_overrides": [
            {"pattern": pattern, "risk_family": family}
            for pattern, family in HIGH_RISK_OVERRIDES
        ],
        "widget_key_overrides": dict(WIDGET_KEY_OVERRIDES),
        "widget_evidence": dict(WIDGET_EVIDENCE),
        "with_label_factories": sorted(WITH_LABEL_FACTORIES),
        "key_rules": [{"pattern": p, "canonical_help_key": k} for p, k in KEY_RULES],
        "context_annotations": [dict(entry) for entry in CONTEXT_ANNOTATIONS],
        "counts": {"high_risk_actions": len(actions)},
        "actions": sorted(actions, key=lambda item: item["control_id"]),
    }


def build_exception_registry(
    controls: list[Control], privacy_findings: list[dict[str, Any]]
) -> dict[str, Any]:
    from utils import ui_help

    exceptions: list[dict[str, Any]] = []

    for control in controls:
        # A control with an attached canonical help call needs no coverage
        # exception. The key must be a real canonical key.
        has_attached_canonical = (
            control.attached_canonical_key is not None
            and ui_help.has(control.attached_canonical_key)
        ) or (
            control.widget in HELP_INCAPABLE_WIDGETS
            and control.guidance_caption_key is not None
            and ui_help.has(control.guidance_caption_key)
        )
        if has_attached_canonical:
            continue

        # Family: actionable_control_help -- no canonical help attached yet.
        exceptions.append(
            {
                "id": f"exc_help_{control.control_id()}",
                "family": "actionable_control_help",
                "anchor": {
                    "kind": "control",
                    "control_id": control.control_id(),
                    **control.anchor(),
                },
                "reason": (
                    "App-level navigation selector or login field without attached "
                    "help; retained as an exact reviewed exception."
                ),
                "reviewer": REVIEWER,
            }
        )
        # Family: canonical_text -- existing inline help= is not canonical.
        if control.help_text is not None and not ui_help.is_canonical_text(
            control.help_text
        ):
            exceptions.append(
                {
                    "id": f"exc_text_{control.control_id()}",
                    "family": "canonical_text",
                    "anchor": {
                        "kind": "control_help",
                        "control_id": control.control_id(),
                        **control.anchor(),
                    },
                    "reason": (
                        "Existing inline help text was reviewed and intentionally "
                        "retained as an exact canonical-text exception."
                    ),
                    "reviewer": REVIEWER,
                }
            )

    for finding in privacy_findings:
        exceptions.append(
            {
                "id": "exc_privacy_"
                + hashlib.sha256(
                    json.dumps(
                        {
                            "path": finding["path"],
                            "line": finding["line"],
                            "rule": finding["rule"],
                            "detail_sha256": _detail_hash(finding["detail"]),
                        },
                        sort_keys=True,
                        ensure_ascii=False,
                    ).encode("utf-8")
                ).hexdigest()[:16],
                "family": "privacy",
                "anchor": {
                    "kind": "user_facing_string",
                    "path": finding["path"],
                    "line": finding["line"],
                    "rule": finding["rule"],
                    # The raw detail is deliberately NOT stored: it can contain
                    # the offending value (e.g. a real subject id), and the
                    # registry itself must stay privacy-clean. The hash keeps
                    # the anchor exact.
                    "detail_sha256": _detail_hash(finding["detail"]),
                },
                "reason": (
                    "Pre-existing user-facing string finding; A3 must not edit "
                    "production text. Registered exactly for the A3 gate."
                ),
                "reviewer": REVIEWER,
            }
        )

    counts = {family: 0 for family in FAMILIES}
    for exception in exceptions:
        counts[exception["family"]] += 1

    return {
        "schema_version": SCHEMA_VERSION,
        "stage": STAGE,
        "owner": REVIEWER,
        "reviewer": REVIEWER,
        "ratchet_limits": counts,
        "counts": dict(counts),
        "exceptions": sorted(exceptions, key=lambda item: item["id"]),
    }


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def _check_scope(repo_root: Path) -> list[str]:
    """The A3 scope itself: helper sources, exclusions and annotations."""
    problems: list[str] = []

    for entry in A3_SHARED_HELPER_SOURCES:
        rel = entry["source_path"]
        if not (repo_root / rel).is_file():
            problems.append(f"A3 shared helper source does not exist: {rel}")
            continue
        for importer in entry["imported_by"]:
            if not (repo_root / importer).is_file():
                problems.append(
                    f"A3 shared helper {rel} names a missing importer: {importer}"
                )
            else:
                source = (repo_root / importer).read_text(encoding="utf-8")
                if Path(rel).stem not in source:
                    problems.append(
                        f"A3 shared helper {rel} is no longer imported by {importer}"
                    )

    # The optional-local allowance is scoped to exactly the declared paths, in
    # both directions, so it can neither leak onto another exclusion nor be
    # dropped from the declared one without failing closed.
    flagged_optional = {
        entry["source_path"]
        for entry in A3_REVIEWED_EXCLUSIONS
        if entry.get("optional_local_file") is True
    }
    for rel in sorted(flagged_optional - OPTIONAL_LOCAL_EXCLUSION_PATHS):
        problems.append(
            "optional_local_file is only permitted for the declared local-only "
            f"exclusion(s) {sorted(OPTIONAL_LOCAL_EXCLUSION_PATHS)}: {rel}"
        )
    for rel in sorted(OPTIONAL_LOCAL_EXCLUSION_PATHS - flagged_optional):
        problems.append(
            f"declared local-only exclusion is not flagged optional_local_file: {rel}"
        )

    for entry in A3_REVIEWED_EXCLUSIONS:
        rel = entry["source_path"]
        path = repo_root / rel
        if not path.is_file():
            if entry.get("optional_local_file") is True:
                # A local-only legacy file is absent from every fresh clone, so
                # its widget count cannot be re-derived there and is not claimed.
                continue
            problems.append(f"reviewed exclusion no longer exists: {rel}")
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            problems.append(f"cannot parse reviewed exclusion {rel}: {exc}")
            continue
        actual = len(_widget_calls(tree))
        if actual != entry["actionable_widget_calls"]:
            problems.append(
                f"reviewed exclusion {rel} declares "
                f"{entry['actionable_widget_calls']} actionable widget calls but "
                f"has {actual}; re-review the exclusion"
            )

    # Annotations must still address a real function in a real source.
    functions: dict[str, set[str]] = {}
    for annotation in CONTEXT_ANNOTATIONS:
        rel = annotation["source"]
        path = repo_root / rel
        if not path.is_file():
            problems.append(f"context annotation names a missing source: {rel}")
            continue
        if rel not in functions:
            try:
                tree = _parse_source(repo_root, rel)
            except RegistryError as exc:
                problems.append(str(exc))
                continue
            functions[rel] = {
                node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
            }
        if annotation["function"] not in functions[rel]:
            problems.append(
                f"context annotation targets a missing function: "
                f"{rel}::{annotation['function']}"
            )

    return problems


def check(repo_root: Path) -> list[str]:
    from utils import ui_help

    problems: list[str] = []

    for path in (PAGE_REGISTRY, HIGH_RISK_REGISTRY, EXCEPTION_REGISTRY):
        if not path.is_file():
            problems.append(f"missing registry: {path.relative_to(repo_root)}")
    if problems:
        return problems

    problems.extend(_check_scope(repo_root))

    # --- discovery reconciliation ------------------------------------------
    audit = widget_call_audit(repo_root)
    for unexplained in audit["unexplained"]:
        problems.append(f"unexplained Streamlit widget receiver: {unexplained}")
    if audit["total_calls"] != audit["discovered"]:
        problems.append(
            f"widget call reconciliation failed: {audit['total_calls']} actionable "
            f"widget calls in scope but {audit['discovered']} discovered"
        )

    try:
        controls = discover_controls(repo_root)
    except RegistryError as exc:
        problems.append(str(exc))
        return problems

    by_id = {control.control_id(): control for control in controls}
    baseline = json.loads(
        (repo_root / BASELINE.relative_to(REPO_ROOT)).read_text(encoding="utf-8")
    )
    inventory = baseline["inventory"]

    # --- page registry reconciliation -------------------------------------
    expected_ids = {route["id"] for route in inventory["custom_routes"]}
    expected_ids |= {route["id"] for route in inventory["native_routes"]}
    page_registry = json.loads(PAGE_REGISTRY.read_text(encoding="utf-8"))
    actual_ids = [page["id"] for page in page_registry["pages"]]

    if len(actual_ids) != len(set(actual_ids)):
        problems.append("page registry contains duplicate ids")
    for missing in sorted(expected_ids - set(actual_ids)):
        problems.append(f"page registry missing A1 route: {missing}")
    for extra in sorted(set(actual_ids) - expected_ids):
        problems.append(f"page registry has id not in A1 inventory: {extra}")

    expected_paths = {route["source_path"] for route in inventory["custom_routes"]}
    expected_paths |= {route["source_path"] for route in inventory["native_routes"]}
    for page in page_registry["pages"]:
        if page["source_path"] not in expected_paths:
            problems.append(
                f"page registry source_path not in A1 inventory: {page['id']}"
            )
        if not ui_help.has(page["documentation_key"]):
            problems.append(
                f"page {page['id']} references unknown documentation key "
                f"{page['documentation_key']!r}"
            )

    for entry in page_registry.get("shared_renderers", []):
        if not ui_help.has(entry["documentation_key"]):
            problems.append(
                f"shared renderer {entry['id']} references unknown documentation "
                f"key {entry['documentation_key']!r}"
            )
    for entry in page_registry.get("shared_helpers", []):
        if not ui_help.has(entry["documentation_key"]):
            problems.append(
                f"shared helper {entry['id']} references unknown documentation "
                f"key {entry['documentation_key']!r}"
            )

    registered_helpers = {
        entry["source_path"] for entry in page_registry.get("shared_helpers", [])
    }
    expected_helpers = {entry["source_path"] for entry in A3_SHARED_HELPER_SOURCES}
    for missing in sorted(expected_helpers - registered_helpers):
        problems.append(f"page registry missing A3 shared helper: {missing}")
    for extra in sorted(registered_helpers - expected_helpers):
        problems.append(f"page registry has unknown A3 shared helper: {extra}")

    registered_exclusions = {
        entry["source_path"] for entry in page_registry.get("reviewed_exclusions", [])
    }
    expected_exclusions = {entry["source_path"] for entry in A3_REVIEWED_EXCLUSIONS}
    for missing in sorted(expected_exclusions - registered_exclusions):
        problems.append(f"page registry missing reviewed exclusion: {missing}")
    for extra in sorted(registered_exclusions - expected_exclusions):
        problems.append(f"page registry has unknown reviewed exclusion: {extra}")

    # --- actionable control coverage --------------------------------------
    exception_registry = json.loads(EXCEPTION_REGISTRY.read_text(encoding="utf-8"))
    exceptions = exception_registry["exceptions"]

    help_exception_ids = {
        entry["anchor"]["control_id"]
        for entry in exceptions
        if entry["family"] == "actionable_control_help"
    }
    canonical_ids = {
        control.control_id()
        for control in controls
        if control.help_text is not None
        and ui_help.is_canonical_text(control.help_text)
    }
    # A control whose help is an attached canonical resolve_tooltip call is also
    # covered, provided the key really exists.
    canonical_ids |= {
        control.control_id()
        for control in controls
        if control.attached_canonical_key is not None
        and ui_help.has(control.attached_canonical_key)
    }
    canonical_ids |= {
        control.control_id()
        for control in controls
        if control.widget in HELP_INCAPABLE_WIDGETS
        and control.guidance_caption_key is not None
        and ui_help.has(control.guidance_caption_key)
    }
    discovered_ids = set(by_id)

    for control in controls:
        cid = control.control_id()
        if cid in canonical_ids:
            continue
        if cid not in help_exception_ids:
            problems.append(
                f"uncovered actionable control (no canonical help, no exception): "
                f"{control.anchor()}"
            )

    for extra in sorted(help_exception_ids - discovered_ids):
        problems.append(f"stale actionable_control_help exception: {extra}")

    # --- canonical text ---------------------------------------------------
    text_exception_ids = {
        entry["anchor"]["control_id"]
        for entry in exceptions
        if entry["family"] == "canonical_text"
    }
    for control in controls:
        if control.help_text is None:
            continue
        if ui_help.is_canonical_text(control.help_text):
            continue
        if control.control_id() not in text_exception_ids:
            problems.append(
                f"non-canonical inline help without canonical_text exception: "
                f"{control.anchor()}"
            )
    for extra in sorted(text_exception_ids - discovered_ids):
        problems.append(f"stale canonical_text exception: {extra}")

    # --- high risk coverage ----------------------------------------------
    high_risk = json.loads(HIGH_RISK_REGISTRY.read_text(encoding="utf-8"))
    registered = {action["control_id"] for action in high_risk["actions"]}
    expected_high_risk = {
        control.control_id() for control in controls if control.risk_families
    }
    for missing in sorted(expected_high_risk - registered):
        problems.append(f"unregistered high-risk control: {missing}")
    for extra in sorted(registered - expected_high_risk):
        problems.append(f"high-risk registry entry is not high-risk: {extra}")

    # The committed rules must still be the rules in the source, otherwise the
    # registry was generated against different classification logic.
    if high_risk.get("classification_rules") != {
        family: list(patterns) for family, patterns in RISK_PATTERNS.items()
    }:
        problems.append(
            "committed classification_rules do not match the current source rules"
        )
    if high_risk.get("non_high_risk_rules") != list(NON_HIGH_RISK_PATTERNS):
        problems.append(
            "committed non_high_risk_rules do not match the current source rules"
        )
    if high_risk.get("high_risk_overrides") != [
        {"pattern": pattern, "risk_family": family}
        for pattern, family in HIGH_RISK_OVERRIDES
    ]:
        problems.append(
            "committed high_risk_overrides do not match the current source rules"
        )
    if high_risk.get("key_rules") != [
        {"pattern": p, "canonical_help_key": k} for p, k in KEY_RULES
    ]:
        problems.append("committed key_rules do not match the current source rules")
    if high_risk.get("widget_key_overrides") != dict(WIDGET_KEY_OVERRIDES):
        problems.append(
            "committed widget_key_overrides do not match the current source rules"
        )
    if high_risk.get("context_annotations") != [
        dict(entry) for entry in CONTEXT_ANNOTATIONS
    ]:
        problems.append(
            "committed context_annotations do not match the current source rules"
        )

    # Every registered action must still re-derive to the committed mapping.
    # Checking only that the key exists lets a stale mapping survive a rule
    # change, which is exactly the defect this stage is repairing.
    for action in high_risk["actions"]:
        cid = action["control_id"]
        for field_name in (
            "canonical_help_key",
            "required_consequence_key",
            "required_recovery_key",
            "required_documentation_key",
        ):
            if not ui_help.has(action[field_name]):
                problems.append(
                    f"high-risk action {cid} has unknown "
                    f"{field_name}: {action[field_name]!r}"
                )
        control = by_id.get(cid)
        if control is None:
            problems.append(
                f"high-risk action {cid} is not present in current discovery"
            )
            continue
        if list(control.risk_families) != action["risk_families"]:
            problems.append(
                f"stale risk families for {cid}: committed="
                f"{action['risk_families']} re-derived={list(control.risk_families)}"
            )
        if control.canonical_help_key != action["canonical_help_key"]:
            problems.append(
                f"stale canonical_help_key for {cid}: committed="
                f"{action['canonical_help_key']!r} re-derived="
                f"{control.canonical_help_key!r}"
            )

    # --- exception registry integrity ------------------------------------
    for exception in exceptions:
        if exception.get("reviewer") != REVIEWER:
            problems.append(f"exception {exception['id']} has wrong reviewer")
        if exception["family"] not in FAMILIES:
            problems.append(f"exception {exception['id']} has unknown family")
        anchor = exception["anchor"]
        if "source" in anchor and "*" in str(anchor["source"]):
            problems.append(f"exception {exception['id']} uses a wildcard source")

    # --- ratchet ----------------------------------------------------------
    if not RATCHET_BASELINE.is_file():
        problems.append(
            f"missing ratchet baseline: {RATCHET_BASELINE.relative_to(repo_root)}"
        )
    else:
        ratchet = json.loads(RATCHET_BASELINE.read_text(encoding="utf-8"))
        problems.extend(_check_ratchet(exception_registry, ratchet))

    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--ratchet-reason",
        default=None,
        help=(
            "reason recorded in the ratchet baseline history entry; REQUIRED "
            "whenever any exception family count increases, and refused when "
            "empty or boilerplate"
        ),
    )
    parser.add_argument(
        "--reviewer",
        default=None,
        choices=[REVIEWER],
        help=(
            "intentional reviewer attribution for --write. Required: the script "
            "does not stamp attribution silently. This is an auditable assertion "
            "verified by builder-reviewer, not cryptographic proof of authorship."
        ),
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="regenerate registries")
    group.add_argument("--check", action="store_true", help="verify registries")
    args = parser.parse_args(argv)

    if args.write:
        if args.reviewer is None:
            print(
                "REFUSED: --write requires an explicit --reviewer "
                f"{REVIEWER}; attribution is never stamped silently.",
                file=sys.stderr,
            )
            return 2

        import scan_user_facing_strings

        audit = widget_call_audit(REPO_ROOT)
        if audit["unexplained"]:
            print("REFUSED: unexplained Streamlit widget receivers", file=sys.stderr)
            for item in audit["unexplained"]:
                print(f"  - {item}", file=sys.stderr)
            return 2

        controls = discover_controls(REPO_ROOT)
        report = scan_user_facing_strings.build_report(REPO_ROOT)
        exception_registry = build_exception_registry(controls, report["findings"])

        previous = None
        if RATCHET_BASELINE.is_file():
            previous = json.loads(RATCHET_BASELINE.read_text(encoding="utf-8"))

        counts = dict(exception_registry["ratchet_limits"])
        increases = ratchet_increases(counts, previous)
        # Decide first, write second: a refusal must leave the committed files
        # completely untouched.
        try:
            baseline = build_ratchet_baseline(
                exception_registry,
                previous,
                reason=args.ratchet_reason,
                reviewer=args.reviewer,
            )
        except RegistryError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            if increases:
                print(
                    "  increasing families: " + ", ".join(increases), file=sys.stderr
                )
            return 2

        REGISTRY_DIR.mkdir(parents=True, exist_ok=True)
        for path, document in (
            (PAGE_REGISTRY, build_page_registry(REPO_ROOT)),
            (HIGH_RISK_REGISTRY, build_high_risk_registry(controls)),
            (EXCEPTION_REGISTRY, exception_registry),
        ):
            path.write_text(
                json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False)
                + "\n",
                encoding="utf-8",
            )
            print(f"wrote {path.relative_to(REPO_ROOT)}")

        if baseline is previous:
            print(
                f"ratchet baseline unchanged: {RATCHET_BASELINE.relative_to(REPO_ROOT)}"
                " (no history entry appended)"
            )
        else:
            RATCHET_BASELINE.write_text(
                json.dumps(baseline, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            print(f"wrote {RATCHET_BASELINE.relative_to(REPO_ROOT)}")
            print(
                f"  ratchet history revisions: {len(baseline['history'])} "
                f"(latest reason: {baseline['history'][-1]['reason']})"
            )

        print(f"  actionable controls: {len(controls)}")
        print(
            "  high-risk actions:   "
            f"{sum(1 for c in controls if c.risk_families)}"
        )
        return 0

    problems = check(REPO_ROOT)
    if problems:
        print(f"REGISTRY CHECK FAILED: {len(problems)} problem(s)", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    print("REGISTRY CHECK OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
