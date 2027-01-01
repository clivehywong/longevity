"""
Settings Page Implementation

Comprehensive configuration editor for NeuConn app:
- Project settings (name, description)
- Path settings with validation
- HPC settings (collapsible)
- Analysis parameters
- QC profiles editor
- Import/Export functionality

Implementation: Phase 1
"""

import streamlit as st
from pathlib import Path
from typing import Dict, Any, Tuple, List, Optional
import json
import matplotlib.pyplot as plt
import yaml
import copy
import os

from utils import ui_help


#: Bounded wait for the per-file configuration lock, in seconds.
SETTINGS_LOCK_TIMEOUT = 10.0

#: Word the administrator must type to replace the session configuration with
#: the shipped defaults.
RESET_CONFIRM_WORD = "RESET"

#: Word the administrator must type to adopt an uploaded configuration.
IMPORT_CONFIRM_WORD = "IMPORT"

#: Session keys that hold a keyed Settings widget value. After a Reset or an
#: Import the configuration under those widgets changes, so their stored values
#: must be dropped or a stale form value could be reapplied on the next Apply.
_SETTINGS_WIDGET_KEY_PREFIXES = (
    "remote_",
    "local_simg_",
    "hpc_simg_",
    "local_bind_mounts",
    "settings_xcpd_",
    "settings_fs_",
    "settings_discover_partitions",
    "profile_",
    "settings_reset_confirmation",
    "settings_import_confirmation",
    "settings_import_uploader",
)

#: Session keys that look like widget keys but must survive a widget reset.
_SETTINGS_WIDGET_KEY_KEEP = ("settings_discovered_partitions",)

#: Configuration paths that identify the active project and must never be
#: changed by Reset to Defaults.
_PROJECT_IDENTITY_PATHS = (
    "project_root",
    "project.name",
    "project.description",
)


def _active_config_path():
    """Return the runtime configuration file for the active project.

    The project registry is the single source of truth for which file the app
    actually loads, so Settings must edit and write exactly that file. A
    disconnected per-user override would silently discard every edit.
    """
    project = st.session_state.get("active_project_obj")
    config_path = getattr(project, "config_path", None)
    if not config_path:
        return None
    return Path(config_path)


def _clear_settings_widget_state() -> None:
    """Drop every keyed Settings widget value from the session state.

    Must run before any widget is instantiated (the page calls it at the top of
    ``render``), because Streamlit refuses to modify a widget's key after the
    widget has been created in the same script run.
    """

    for key in list(st.session_state.keys()):
        if key in _SETTINGS_WIDGET_KEY_KEEP:
            continue
        if key.startswith(_SETTINGS_WIDGET_KEY_PREFIXES):
            del st.session_state[key]


def _invalidate_widget_state() -> None:
    """Request a widget-state reset on the next render.

    This covers the typed confirmations and the import uploader: after a
    successful Import or Reset the next run deletes their keys, so the
    confirmation is disarmed and the uploader starts empty.
    """

    st.session_state["settings_widget_state_dirty"] = True


def _apply_document(document) -> None:
    """Store a loaded document as the Settings editing baseline."""

    st.session_state.settings_config = copy.deepcopy(document.hydrated)
    st.session_state.settings_baseline = copy.deepcopy(document.hydrated)
    st.session_state.settings_raw = copy.deepcopy(document.raw)
    st.session_state.settings_sha256 = document.sha256
    st.session_state.settings_config_path = str(document.path)
    st.session_state.settings_imported = False
    st.session_state.settings_conflict = False
    st.session_state.settings_explicit_bind_mounts = None


def _init_settings_state(config_path):
    """Load the active file and remember its raw mapping, hash and baseline."""

    from utils.config import load_config_document

    document = load_config_document(config_path)
    _apply_document(document)
    return document


def _settings_state_is_current(config_path) -> bool:
    return (
        st.session_state.get("settings_config_path") == str(config_path)
        and "settings_baseline" in st.session_state
        and "settings_sha256" in st.session_state
        and "settings_config" in st.session_state
    )


def _effective_raw_document() -> Dict[str, Any]:
    """Return the raw document a save patches.

    Save always patches the file that was loaded from disk, never an imported
    candidate, so this is the on-disk raw mapping.
    """

    return st.session_state.get("settings_raw") or {}


def _raw_value(document: Any, parts) -> Any:
    """Return the value at *parts* in a raw document, or ``None`` when absent."""

    node = document
    for part in parts:
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _require_fresh_disk(config_path) -> bool:
    """Return True when the file still matches the hash loaded into the session.

    A mismatch is reported and flagged so the explicit Reload control appears;
    nothing is written and no session value is changed.
    """

    from utils.config import load_config_document

    try:
        document = load_config_document(config_path)
    except Exception as exc:
        st.error(f"Could not read {config_path}: {exc}")
        return False
    if document.sha256 != st.session_state.get("settings_sha256"):
        st.session_state.settings_conflict = True
        st.error(
            f"{config_path} changed on disk after this page loaded it. "
            "Nothing was applied. Use the reload control below to discard "
            "this session copy and read the file again."
        )
        return False
    return True


def _explicit_updates() -> Dict[str, Any]:
    """Return the widget edits that bypass the hydrated diff."""

    from utils.settings_config import strip_generated_bind_mounts

    explicit = st.session_state.get("settings_explicit_bind_mounts")
    if explicit is None:
        return {}
    current = st.session_state.get("settings_config") or {}
    baseline = st.session_state.get("settings_baseline") or {}
    # Strip the mounts generated for BOTH roots: after a project-root edit the
    # submitted list can still carry entries generated for the previous root,
    # and persisting those would leave stale paths in the file.
    return {
        "software.singularity_bind_mounts": strip_generated_bind_mounts(
            explicit, current, baseline
        )
    }


def _staged_import_notice() -> str:
    """Return the visible notice shown while an upload is staged and unsaved.

    This is the only reader of ``settings_imported``: without it an adopted
    upload is indistinguishable from the file on disk, and an administrator
    cannot tell that Save Configuration still has something to write.

    Returns an empty string when no upload is staged. Every path that stops
    holding a staged upload — a successful Save, a Save with nothing editable
    to write, Reset to Defaults and the explicit reload from disk — clears the
    flag, so the notice is never shown for a candidate that no longer exists.
    """

    if not st.session_state.get("settings_imported"):
        return ""
    return (
        "An uploaded configuration is staged in this session and has not been "
        "saved. Save Configuration writes only the values this page can edit "
        "that differ from the project file; every other key in the upload is "
        "ignored. Reset to Defaults or the reload control below discards it."
    )


def _save_configuration(config_path) -> None:
    """Write the edited allowlisted values to the active configuration file.

    Save always patches the ORIGINAL on-disk document: the allowlisted
    differences between the hydrated baseline loaded from that file and the
    candidate held in this session (edited widgets, an imported document, or
    both) are applied with ``patch_config`` under the expected original hash.
    No whole-document replacement exists on this page, so an imported file can
    never inject keys this page does not edit.

    The write goes through the conflict-safe helpers: one bounded file lock,
    a re-read and hash check inside that lock, in-memory hydration and
    validation of the candidate, one timestamped backup, and an atomic
    replacement. The document returned by the writer was read inside that same
    lock, so the new baseline cannot race a concurrent writer.
    """

    from utils.config import ConfigConflictError, ConfigError, patch_config
    from utils.settings_config import compute_settings_updates

    expected = st.session_state.get("settings_sha256")
    baseline = st.session_state.get("settings_baseline") or {}
    current = st.session_state.get("settings_config") or {}

    try:
        updates = compute_settings_updates(baseline, current, _explicit_updates())
        if not updates:
            # Nothing from the staged upload is writable, so it can no longer
            # contribute to any later save: stop advertising it as staged.
            was_staged = bool(st.session_state.get("settings_imported"))
            st.session_state.settings_imported = False
            st.info(
                "No editable configuration value changed. Nothing was "
                "written and no backup was created."
                + (
                    " The staged upload contributes no value this page can "
                    "write, so it is no longer marked as staged."
                    if was_staged
                    else ""
                )
            )
            return
        document = patch_config(
            str(config_path),
            updates,
            expected,
            timeout=SETTINGS_LOCK_TIMEOUT,
        )
    except ConfigConflictError as exc:
        st.session_state.settings_conflict = True
        st.error(
            f"{exc} Your edits are still held in this session; use the reload "
            "control below to discard them."
        )
        return
    except (ConfigError, OSError, TimeoutError, ValueError) as exc:
        st.error(f"Error saving configuration: {exc}")
        return

    _apply_document(document)
    st.session_state.config = copy.deepcopy(document.hydrated)
    st.success(f"Configuration saved to {config_path}")


def _reset_to_defaults(config_path, default_config_path, typed_word) -> None:
    """Replace the session configuration with the shipped defaults.

    Nothing is written to the active file: the candidate is only read, type
    checked, hydrated and validated in memory. Save Configuration performs the
    single conflict-safe write afterwards.

    Reset always applies to the configuration file on disk: an imported
    document still held in this session is discarded and the on-disk raw
    mapping, hash and hydrated baseline are restored first, so the later Save
    diffs against the real file rather than against the import.

    The active project's root path and project name/description are preserved
    explicitly, so a Reset can never repoint this project at the shipped
    default root or overwrite its identity.
    """

    from utils.config import (
        ConfigError,
        hydrate_config,
        load_config_document,
        read_raw_config,
    )

    if (typed_word or "").strip() != RESET_CONFIRM_WORD:
        st.error(
            f"Type {RESET_CONFIRM_WORD} in the confirmation field to replace "
            "the configuration held in this session with the defaults."
        )
        return

    if not _require_fresh_disk(config_path):
        return

    try:
        # Restore the on-disk baseline: this discards any imported candidate
        # and makes the diff below relative to the file that will be written.
        _apply_document(load_config_document(config_path))

        default_raw, _sha = read_raw_config(default_config_path)
        previous = st.session_state.get("settings_config") or {}
        raw_active = st.session_state.get("settings_raw") or {}
        candidate_raw = copy.deepcopy(default_raw)

        root_value = raw_active.get("project_root") or previous.get("project_root")
        if root_value:
            candidate_raw["project_root"] = root_value

        raw_project = raw_active.get("project")
        previous_project = previous.get("project") or {}
        project_section = candidate_raw.setdefault("project", {})
        for key in ("name", "description"):
            if isinstance(raw_project, dict) and key in raw_project:
                project_section[key] = raw_project[key]
            elif key in previous_project:
                project_section[key] = previous_project[key]

        hydrated = hydrate_config(candidate_raw)
    except (ConfigError, OSError, ValueError) as exc:
        st.error(f"Could not load the default configuration: {exc}")
        return

    st.session_state.settings_config = hydrated
    st.session_state.settings_imported = False
    st.session_state.settings_explicit_bind_mounts = None
    _invalidate_widget_state()
    st.rerun()


def render():
    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.settings"))

    """Main settings page render function."""
    from utils.roi_config import atlas_label_names, load_roi_config, save_roi_config

    st.title("Settings")

    # Determine config file path
    config_path = _active_config_path()
    default_config_path = Path(__file__).parent.parent / "config" / "default_config.yaml"

    if config_path is None:
        st.error(
            "No active project configuration is available to edit. Open a "
            "project first; Settings edits and saves that project's own "
            "configuration file."
        )
        return

    # Show current config file being edited
    st.info(f"Editing: {config_path}")

    # Drop stale keyed widget values before any widget is created. A Reset or
    # an Import in the previous run set the dirty flag; without this a stale
    # form value could be reapplied on the next Apply.
    if st.session_state.get("settings_widget_state_dirty"):
        _clear_settings_widget_state()
        st.session_state["settings_widget_state_dirty"] = False

    # Load the raw document, its hash and the hydrated baseline once per file.
    if not _settings_state_is_current(config_path):
        try:
            _init_settings_state(config_path)
        except Exception as exc:
            st.error(f"Could not load {config_path}: {exc}")
            return

    config = st.session_state.settings_config

    # Slot for the visible staged-import indicator, reserved above the tabs.
    # It is filled at the very END of this run, because Save Configuration
    # below can clear the flag: rendering it here instead would leave a
    # "has not been saved" banner on screen next to "Configuration saved to".
    staged_slot = st.container()

    # Create tabs for organization
    tab_project, tab_paths, tab_hpc, tab_software, tab_analysis, tab_roi, tab_qc, tab_actions, tab_users = st.tabs([
        "Project",
        "Paths",
        "HPC Settings",
        "Software / Images",
        "Analysis Parameters",
        "ROI Config",
        "QC Profiles",
        "Import/Export",
        "Users",
    ])

    # Track if any changes were made
    changes_made = False

    with tab_project:
        changes_made |= render_project_settings(config)

    with tab_paths:
        changes_made |= render_path_settings(config)

    with tab_hpc:
        changes_made |= render_hpc_settings(config)

    with tab_software:
        changes_made |= render_software_settings(config)

    with tab_analysis:
        changes_made |= render_analysis_settings(config)

    with tab_roi:
        changes_made |= render_roi_configuration(config)

    with tab_qc:
        changes_made |= render_qc_profiles(config)

    with tab_actions:
        render_import_export(config, config_path, default_config_path)

    with tab_users:
        render_user_management()

    # Save button (always visible at bottom)
    st.markdown("---")
    col1, col2, col3 = st.columns([1, 1, 2])

    with col1:
        st.caption(ui_help.inline_guidance("admin.save_configuration_file"))
        if st.button("Save Configuration", type="primary", width="stretch", help=ui_help.resolve_tooltip("admin.save_configuration_file")):
            _save_configuration(config_path)

    with col2:
        st.caption(
            "Reset returns every editable value to the shipped defaults but "
            "keeps this project's root path and its project name and "
            "description. Nothing is written until Save Configuration."
        )
        reset_confirmation = st.text_input(
            "Type RESET to confirm",
            key="settings_reset_confirmation",
            help=ui_help.resolve_tooltip("control.type_confirmation"),
        )
        st.caption(ui_help.inline_guidance("admin.reset_configuration_to_defaults"))
        if st.button("Reset to Defaults", width="stretch", help=ui_help.resolve_tooltip("admin.reset_configuration_to_defaults")):
            _reset_to_defaults(config_path, default_config_path, reset_confirmation)

    if st.session_state.get("settings_conflict"):
        st.warning(
            "The configuration file changed on disk after this page loaded it. "
            "Nothing was written and your edits are still held in this session."
        )
        if st.button(
            "Reload from disk and discard my unsaved edits",
            key="settings_reload_from_disk",
            help=ui_help.resolve_tooltip("control.refresh"),
        ):
            try:
                _init_settings_state(config_path)
            except Exception as exc:
                st.error(f"Could not reload {config_path}: {exc}")
            else:
                _invalidate_widget_state()
                st.session_state.config = copy.deepcopy(
                    st.session_state.settings_config
                )
                st.rerun()

    # Fill the reserved slot last: it now reflects every transition this run
    # made, so it is shown exactly while an adopted upload is still held in
    # this session and has not been written.
    staged_notice = _staged_import_notice()
    if staged_notice:
        staged_slot.warning(staged_notice)


def render_project_settings(config: Dict) -> bool:
    """Render project settings section."""
    st.subheader("Project Settings")

    changes = False

    # Ensure project section exists
    if 'project' not in config:
        config['project'] = {}

    with st.form("project_settings_form"):
        new_name = st.text_input(
            "Project Name",
            value=config['project'].get('name', 'My BIDS Project'),
            help=ui_help.resolve_tooltip("control.set_config_option")
        )

        new_desc = st.text_area(
            "Description",
            value=config['project'].get('description', ''),
            help=ui_help.resolve_tooltip("control.set_config_option"),
            height=100
        )

        st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
        if st.form_submit_button("Apply Project Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
            if new_name != config['project'].get('name'):
                config['project']['name'] = new_name
                changes = True
            if new_desc != config['project'].get('description'):
                config['project']['description'] = new_desc
                changes = True
            if changes:
                st.success("Project settings updated (remember to save)")

    return changes


def validate_path(path_str: str) -> Tuple[bool, str]:
    """Validate a path exists."""
    if not path_str:
        return False, "Path is empty"

    # Expand user home directory
    expanded = os.path.expanduser(path_str)

    # Handle ${variable} placeholders - can't validate these
    if '${' in expanded:
        return True, "Contains variable reference (cannot validate)"

    path = Path(expanded)
    if path.exists():
        return True, "Path exists"
    else:
        return False, "Path does not exist"


def render_path_settings(config: Dict) -> bool:
    """Render path settings with validation."""
    st.subheader("Path Settings")

    changes = False

    # Ensure paths section exists
    if 'paths' not in config:
        config['paths'] = {}

    paths = config['paths']
    current_project_root = config.get('project_root', paths.get('project_root', ''))

    with st.form("path_settings_form"):
        new_project_root = st.text_input(
            "Project Root",
            value=current_project_root,
            help=ui_help.resolve_tooltip("control.enter_path")
        )
        st.caption("Derived directories are regenerated from Project Root by the config facade.")

        derived_keys = [
            ('bids_dir', 'BIDS Directory'),
            ('derivatives_dir', 'Derivatives Directory'),
            # fMRI preprocessing
            ('func_preprocessing_dir', 'fMRI Preprocessing Root'),
            ('fmriprep_dir', 'fMRIPrep Directory'),
            ('xcpd_fc_dir', 'XCP-D FC Directory'),
            ('xcpd_fc_gsr_dir', 'XCP-D FC+GSR Directory'),
            ('xcpd_ec_dir', 'XCP-D EC Directory'),
            # dMRI preprocessing
            ('dwi_preprocessing_dir', 'dMRI Preprocessing Root'),
            ('qsiprep_dir', 'QSIPrep Directory'),
            ('qsirecon_dir', 'QSIRecon Directory'),
            # Downstream
            ('subject_level_dir', 'Subject-Level Derivatives'),
            ('group_level_dir', 'Group-Level Derivatives'),
            # Reports & run artifacts
            ('qc_dir', 'QC Reports Directory'),
            ('pipeline_runs_dir', 'Pipeline Run Artifacts Directory'),
            ('excluded_dir', 'Excluded Scans Directory'),
            ('atlases_dir', 'Atlases Directory'),
            ('roi_config_path', 'ROI Config'),
            ('atlas_label_file', 'Combined Atlas Label File'),
        ]

        for key, label in derived_keys:
            st.text_input(label, value=paths.get(key, ''), disabled=True, help=ui_help.resolve_tooltip("control.display_derived_path"))

        st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
        if st.form_submit_button("Apply Path Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
            if new_project_root != current_project_root:
                config['project_root'] = new_project_root
                rehydrate_project_paths(config)
                changes = True
            if changes:
                st.success("Project root updated and derived paths refreshed. Save configuration to persist the new layout.")

    # Validate BIDS directory
    st.markdown("---")
    st.markdown("**Path Validation**")

    bids_path = paths.get('bids_dir', '')
    if bids_path and '${' not in bids_path:
        expanded_bids = os.path.expanduser(bids_path)
        if Path(expanded_bids).exists():
            # Check if it looks like a BIDS directory
            has_participants = (Path(expanded_bids) / "participants.tsv").exists()
            has_dataset_desc = (Path(expanded_bids) / "dataset_description.json").exists()
            has_subjects = any((Path(expanded_bids)).glob("sub-*"))

            col1, col2, col3 = st.columns(3)
            with col1:
                if has_subjects:
                    st.success("Subject directories found")
                else:
                    st.warning("No sub-* directories found")
            with col2:
                if has_dataset_desc:
                    st.success("dataset_description.json found")
                else:
                    st.warning("Missing dataset_description.json")
            with col3:
                if has_participants:
                    st.success("participants.tsv found")
                else:
                    st.info("No participants.tsv (optional)")
        else:
            st.error(f"BIDS directory does not exist: {expanded_bids}")

    return changes


def rehydrate_project_paths(config: Dict) -> None:
    """Recompute derived path defaults after project-root edits."""
    from utils.config import project_config

    hydrated = project_config.ensure_project_defaults(config)
    config.clear()
    config.update(hydrated)


def render_hpc_settings(config: Dict) -> bool:
    """Render HPC settings in collapsible sections."""
    st.subheader("HPC Settings")

    changes = False

    # Ensure HPC section exists
    if 'hpc' not in config:
        config['hpc'] = {'enabled': False}

    hpc = config['hpc']

    # Main HPC enable toggle
    hpc_enabled = st.checkbox(
        "Enable HPC Processing",
        value=hpc.get('enabled', False),
        help=ui_help.resolve_tooltip("control.set_config_option")
    )

    if hpc_enabled != hpc.get('enabled'):
        hpc['enabled'] = hpc_enabled
        changes = True

    if not hpc_enabled:
        st.info("HPC processing is disabled. Enable to configure remote processing settings.")
        return changes

    # Connection settings
    with st.expander("Connection Settings", expanded=True):
        with st.form("hpc_connection_form"):
            col1, col2 = st.columns(2)

            with col1:
                new_host = st.text_input(
                    "HPC Host",
                    value=hpc.get('host', ''),
                    help=ui_help.resolve_tooltip("control.set_config_option")
                )
                new_user = st.text_input(
                    "Username",
                    value=hpc.get('user', ''),
                    help=ui_help.resolve_tooltip("control.set_config_option")
                )

            with col2:
                new_port = st.number_input(
                    "Port",
                    min_value=1,
                    max_value=65535,
                    value=int(hpc.get('port', 22)),
                    step=1,
                    help=ui_help.resolve_tooltip("control.enter_number")
                )
                new_ssh_key = st.text_input(
                    "SSH Key Path (optional)",
                    value=hpc.get('ssh_key') or '',
                    help=ui_help.resolve_tooltip("control.enter_path")
                )

            st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
            if st.form_submit_button("Apply Connection Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                if new_host != hpc.get('host'):
                    hpc['host'] = new_host
                    changes = True
                if new_user != hpc.get('user'):
                    hpc['user'] = new_user
                    changes = True
                if int(new_port) != int(hpc.get('port', 22)):
                    hpc['port'] = int(new_port)
                    changes = True
                ssh_key_val = new_ssh_key if new_ssh_key else None
                if ssh_key_val != hpc.get('ssh_key'):
                    hpc['ssh_key'] = ssh_key_val
                    changes = True
                if changes:
                    st.success("Connection settings updated")

        # Test connection button
        if st.button("Test Connection", help=ui_help.resolve_tooltip("side_effect.test_remote_connection")):
            test_hpc_connection(hpc)

    # Remote paths
    with st.expander("Remote Paths"):
        if 'remote_paths' not in hpc:
            hpc['remote_paths'] = {}
        remote = hpc['remote_paths']

        with st.form("hpc_remote_paths_form"):
            remote_fields = [
                ('base', 'Base Path', 'Root directory on HPC'),
                ('bids', 'BIDS Path', 'Remote BIDS directory (can use ${base})'),
                ('fmriprep', 'fMRIPrep Output', 'Remote fMRIPrep output directory'),
                ('work', 'Work Directory', 'Temporary work directory on HPC'),
            ]

            new_remote = {}
            for key, label, help_text in remote_fields:
                new_remote[key] = st.text_input(
                    label,
                    value=remote.get(key, ''),
                    help=ui_help.resolve_tooltip("control.enter_path"),
                    key=f"remote_{key}"
                )

            st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
            if st.form_submit_button("Apply Remote Paths", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                for key, _, _ in remote_fields:
                    if new_remote[key] != remote.get(key, ''):
                        remote[key] = new_remote[key]
                        changes = True
                if changes:
                    st.success("Remote paths updated")

    # Singularity images are now managed in the "Software / Images" tab.

    # SLURM settings
    with st.expander("SLURM Settings"):
        if 'slurm' not in hpc:
            hpc['slurm'] = {}
        slurm = hpc['slurm']

        with st.form("hpc_slurm_form"):
            col1, col2 = st.columns(2)

            with col1:
                new_partition = st.text_input(
                    "Partition",
                    value=slurm.get('partition', 'shared_cpu'),
                    help=ui_help.resolve_tooltip("control.set_config_option")
                )
                new_cpus = st.number_input(
                    "CPUs per Job",
                    min_value=1,
                    max_value=64,
                    value=slurm.get('default_cpus', 8),
                    help=ui_help.resolve_tooltip("control.enter_number")
                )
                new_memory = st.text_input(
                    "Memory per Job",
                    value=slurm.get('default_memory', '32GB'),
                    help=ui_help.resolve_tooltip("control.set_config_option")
                )

            with col2:
                new_time = st.text_input(
                    "Time Limit",
                    value=slurm.get('default_time', '24:00:00'),
                    help=ui_help.resolve_tooltip("control.set_config_option")
                )
                new_max_jobs = st.number_input(
                    "Max Concurrent Jobs",
                    min_value=1,
                    max_value=20,
                    value=slurm.get('max_concurrent_jobs', 4),
                    help=ui_help.resolve_tooltip("control.enter_number")
                )
                new_batch_size = st.number_input(
                    "Batch Size",
                    min_value=1,
                    max_value=20,
                    value=slurm.get('batch_size', 4),
                    help=ui_help.resolve_tooltip("control.enter_number")
                )

            st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
            if st.form_submit_button("Apply SLURM Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                updates = {
                    'partition': new_partition,
                    'default_cpus': new_cpus,
                    'default_memory': new_memory,
                    'default_time': new_time,
                    'max_concurrent_jobs': new_max_jobs,
                    'batch_size': new_batch_size,
                }
                for key, val in updates.items():
                    if val != slurm.get(key):
                        slurm[key] = val
                        changes = True
                if changes:
                    st.success("SLURM settings updated")

        st.markdown("**XCP-D Overrides** — leave at 0 / blank to use defaults above")
        with st.form("hpc_slurm_xcpd_form"):
            col1, col2, col3 = st.columns(3)
            with col1:
                new_xcpd_cpus = st.number_input(
                    "XCP-D CPUs",
                    min_value=0,
                    max_value=64,
                    value=int(slurm.get('xcpd_cpus', 0)),
                    help=ui_help.resolve_tooltip("control.enter_number"),
                )
            with col2:
                new_xcpd_mem = st.text_input(
                    "XCP-D Memory",
                    value=slurm.get('xcpd_memory', ''),
                    help=ui_help.resolve_tooltip("control.set_config_option"),
                )
            with col3:
                new_xcpd_time = st.text_input(
                    "XCP-D Time Limit",
                    value=slurm.get('xcpd_time', ''),
                    help=ui_help.resolve_tooltip("control.set_config_option"),
                )
            st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
            if st.form_submit_button("Apply XCP-D Overrides", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                xcpd_updates = {
                    'xcpd_cpus': new_xcpd_cpus,
                    'xcpd_memory': new_xcpd_mem,
                    'xcpd_time': new_xcpd_time,
                }
                for key, val in xcpd_updates.items():
                    if val != slurm.get(key):
                        slurm[key] = val
                        changes = True
                if changes:
                    st.success("XCP-D SLURM overrides updated")

    # Resource discovery and planning (administrator-only)
    with st.expander("Resource Discovery and Planning"):
        changes |= render_resource_settings(config)

    # Validation warnings
    if hpc_enabled:
        warnings = []
        if not hpc.get('host'):
            warnings.append("HPC host is not configured")
        if not hpc.get('user'):
            warnings.append("HPC username is not configured")
        if not hpc.get('singularity_images', {}).get('fmriprep'):
            warnings.append("fMRIPrep Singularity image path is not set")

        if warnings:
            st.warning("**Configuration Warnings:**\n- " + "\n- ".join(warnings))

    return changes


#: Workload key the resource section edits.
_RESOURCE_WORKLOAD = "fastsurfer_seg"

#: Session key holding the last successful read-only discovery result.
_DISCOVERY_KEY = "settings_discovered_partitions"


def _resource_options(configured, discovered):
    """Deterministic option order: configured priority first, then the rest."""

    options = list(configured)
    for name in sorted(discovered):
        if name not in options:
            options.append(name)
    return options


def render_resource_settings(config: Dict) -> bool:
    """Render the administrator-only resource discovery and planning section.

    Discovery is explicit: nothing runs on render. The discovered table is
    read-only and cached in session state. Applying the form only changes the
    configuration held in this session; Save Configuration writes it to the
    active project's own configuration file.

    No planner runs on this page and no FastSurfer workflow is started here:
    this section only records which partitions this project may ask for.
    """
    from utils.auth import current_user, is_admin

    if not is_admin(current_user()):
        st.info(
            "Resource discovery and planning is administrator-only. Nothing is "
            "queried and nothing is changed."
        )
        return False

    from utils.hpc import HPCConfig, HPCConnection
    from utils.hpc_resources import discover_partitions

    hpc = config.setdefault('hpc', {})
    resources = hpc.setdefault('resources', {})
    if not isinstance(resources, dict):
        resources = {}
        hpc['resources'] = resources
    workloads = resources.setdefault('workloads', {})
    if not isinstance(workloads, dict):
        workloads = {}
        resources['workloads'] = workloads

    changes = False

    st.markdown(
        "Query the scheduler for its partitions, then choose which of them this "
        "project may use. The query is read-only and runs only when you press "
        "the button."
    )
    st.caption(
        "This page does not plan and does not submit: no planner runs here and "
        "there is no active FastSurfer workflow on this page. Editing the pools "
        "below only records which partitions this project may ask for."
    )

    st.caption(ui_help.inline_guidance("side_effect.query_remote_partitions"))
    if st.button(
        "Discover Partitions",
        key="settings_discover_partitions",
        help=ui_help.resolve_tooltip("side_effect.query_remote_partitions"),
    ):
        try:
            with st.spinner("Querying the scheduler..."):
                hpc_cfg_obj = HPCConfig.from_config(config)
                conn = HPCConnection(hpc_cfg_obj)
                conn.connect()
                try:
                    partitions = discover_partitions(conn, timeout=30)
                finally:
                    conn.disconnect()
            st.session_state[_DISCOVERY_KEY] = [info.to_dict() for info in partitions]
            st.success(f"Found {len(partitions)} partitions")
        except Exception as e:
            st.error(f"Could not query partitions: {e}")

    discovered_rows = st.session_state.get(_DISCOVERY_KEY) or []
    if discovered_rows:
        st.caption(
            "Read-only result of the last successful query. It reports partition "
            "metadata only: it is not proof that a resource is free, it does not "
            "show that your account or QOS may use a partition, and it does not "
            "show that a job would be accepted. The requested walltime is not "
            "checked against the partition time limit."
        )
        st.dataframe(discovered_rows, width="stretch", hide_index=True)
    else:
        st.caption("No discovery result yet. Press Discover Partitions to query.")

    discovered_names = [row.get("name", "") for row in discovered_rows if row.get("name")]

    configured_gpu = list(resources.get('gpu_partitions', []) or [])
    configured_cpu = list(resources.get('cpu_partitions', []) or [])
    workload = workloads.get(_RESOURCE_WORKLOAD)
    if not isinstance(workload, dict):
        workload = {}

    current_mode = str(workload.get('device', 'gpu')).strip().lower()
    if current_mode not in ("gpu", "cpu", "auto"):
        current_mode = "gpu"

    with st.form("hpc_resources_form"):
        new_gpu = st.multiselect(
            "FastSurfer GPU partitions",
            options=_resource_options(configured_gpu, discovered_names),
            default=[name for name in configured_gpu if name in _resource_options(configured_gpu, discovered_names)],
            key="settings_fs_gpu_partitions",
            help=ui_help.resolve_tooltip("control.set_config_option"),
        )
        new_cpu = st.multiselect(
            "FastSurfer CPU partitions",
            options=_resource_options(configured_cpu, discovered_names),
            default=[name for name in configured_cpu if name in _resource_options(configured_cpu, discovered_names)],
            key="settings_fs_cpu_partitions",
            help=ui_help.resolve_tooltip("control.set_config_option"),
        )
        new_mode = st.selectbox(
            "FastSurfer device mode",
            options=["gpu", "cpu", "auto"],
            index=["gpu", "cpu", "auto"].index(current_mode),
            key="settings_fs_device_mode",
            help=ui_help.resolve_tooltip("control.set_config_option"),
        )
        new_fallback = st.checkbox(
            "Allow CPU fallback",
            value=bool(workload.get('allow_cpu_fallback', False)),
            key="settings_fs_allow_cpu_fallback",
            help=ui_help.resolve_tooltip("control.set_config_option"),
        )

        st.caption(
            "The order you select is the order this project lists partitions in "
            "when it builds a request. It is not a SLURM priority and it does "
            "not change how the scheduler orders, places or accepts jobs. A CPU "
            "plan is only produced in auto mode when a successful discovery "
            "proves that no configured GPU partition is usable. A failed or "
            "unknown query never triggers a fallback, and there is no runtime "
            "GPU-failure rerun."
        )

        st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
        if st.form_submit_button("Apply Resource Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
            if new_gpu != configured_gpu:
                resources['gpu_partitions'] = list(new_gpu)
                changes = True
            if new_cpu != configured_cpu:
                resources['cpu_partitions'] = list(new_cpu)
                changes = True

            if _RESOURCE_WORKLOAD in workloads:
                if workload.get('device') != new_mode:
                    workload['device'] = new_mode
                    changes = True
                if bool(workload.get('allow_cpu_fallback', False)) != bool(new_fallback):
                    workload['allow_cpu_fallback'] = bool(new_fallback)
                    changes = True
            else:
                st.warning(
                    f"No '{_RESOURCE_WORKLOAD}' workload is configured under "
                    "hpc.resources.workloads, so only the partition pools were "
                    "updated."
                )

            # Keep the declarative mirror in step with the workload entry.
            fastsurfer = config.setdefault('fastsurfer', {})
            if fastsurfer.get('mode') != new_mode:
                fastsurfer['mode'] = new_mode
                changes = True
            if bool(fastsurfer.get('allow_cpu_fallback', False)) != bool(new_fallback):
                fastsurfer['allow_cpu_fallback'] = bool(new_fallback)
                changes = True

            if changes:
                st.success("Resource settings updated")

    allowed = resources.get('allowed_partitions') or []
    if allowed:
        outside = [
            name for name in list(new_gpu) + list(new_cpu) if name not in allowed
        ]
        st.caption(
            "Allowlist in force: " + ", ".join(allowed)
            + (
                ". Not in the allowlist and therefore ignored when a plan is "
                "built elsewhere: "
                + ", ".join(outside)
                if outside
                else "."
            )
            + " Planning runs outside this page; nothing is planned here."
        )

    return changes


def render_software_settings(config: Dict) -> bool:
    """Render local and HPC Singularity image path settings for all tools."""
    st.subheader("Software / Singularity Images")
    st.markdown(
        "Configure Singularity image paths for local execution and for the HPC cluster. "
        "Local paths are used when running pipelines on this machine. "
        "HPC paths are used when submitting jobs to the configured HPC cluster."
    )

    changes = False

    tool_fields = [
        ('fmriprep', 'fMRIPrep', 'Path to fMRIPrep .simg/.sif'),
        ('xcp_d', 'XCP-D', 'Path to XCP-D .sif'),
        ('fmripost_aroma', 'fMRIPost-AROMA', 'Path to fMRIPost-AROMA .sif (leave blank if not used)'),
        ('qsiprep', 'QSIPrep', 'Path to QSIPrep .sif (DWI; leave blank if not used)'),
        ('qsirecon', 'QSIRecon', 'Path to QSIRecon .sif (DWI; leave blank if not used)'),
        ('freesurfer_license', 'FreeSurfer License', 'Path to FreeSurfer license.txt'),
    ]

    col_local, col_hpc = st.columns(2)

    with col_local:
        with st.expander("Local Singularity Images", expanded=True):
            if 'software' not in config:
                config['software'] = {}
            software = config['software']
            simg = software.setdefault('singularity_images', {})

            with st.form("local_singularity_form"):
                new_local = {}
                for key, label, help_text in tool_fields:
                    new_local[key] = st.text_input(
                        label,
                        value=simg.get(key, ''),
                        help=ui_help.resolve_tooltip("control.enter_path"),
                        key=f"local_simg_{key}",
                    )

                bind_mounts_text = st.text_area(
                    "Bind Mounts (one per line)",
                    value="\n".join(software.get('singularity_bind_mounts', [])),
                    height=80,
                    help=ui_help.resolve_tooltip("control.set_config_option"),
                    key="local_bind_mounts",
                )

                st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
                if st.form_submit_button("Apply Local Image Paths", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                    for key, _, _ in tool_fields:
                        if new_local[key] != simg.get(key, ''):
                            simg[key] = new_local[key]
                            changes = True
                    new_mounts = [m.strip() for m in bind_mounts_text.splitlines() if m.strip()]
                    if new_mounts != software.get('singularity_bind_mounts', []):
                        software['singularity_bind_mounts'] = new_mounts
                        # Recorded as an explicit edit: the hydrated list also
                        # carries the mounts the facade generates for the
                        # current project root, so it must never reach the file
                        # through a plain baseline -> current comparison.
                        st.session_state.settings_explicit_bind_mounts = list(
                            new_mounts
                        )
                        changes = True
                    if changes:
                        st.success("Local image paths updated")

    with col_hpc:
        with st.expander("HPC / Remote Singularity Images", expanded=True):
            if 'hpc' not in config:
                config['hpc'] = {}
            hpc_simg = config['hpc'].setdefault('singularity_images', {})

            with st.form("hpc_singularity_form"):
                new_hpc = {}
                for key, label, help_text in tool_fields:
                    new_hpc[key] = st.text_input(
                        label,
                        value=hpc_simg.get(key, ''),
                        help=ui_help.resolve_tooltip("control.enter_path"),
                        key=f"hpc_simg_{key}",
                    )

                st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
                if st.form_submit_button("Apply HPC Image Paths", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                    for key, _, _ in tool_fields:
                        if new_hpc[key] != hpc_simg.get(key, ''):
                            hpc_simg[key] = new_hpc[key]
                            changes = True
                    if changes:
                        st.success("HPC image paths updated")

    return changes


def test_hpc_connection(hpc_config: Dict) -> None:
    """Test HPC SSH connection."""
    host = hpc_config.get('host')
    user = hpc_config.get('user')

    if not host or not user:
        st.error("Host and username are required to test connection")
        return

    st.info(f"Testing connection to {user}@{host}...")

    try:
        import paramiko

        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        # Connection parameters
        connect_kwargs = {
            'hostname': host,
            'username': user,
            'timeout': 10,
        }

        ssh_key = hpc_config.get('ssh_key')
        if ssh_key:
            connect_kwargs['key_filename'] = os.path.expanduser(ssh_key)

        ssh.connect(**connect_kwargs)

        # Test a simple command
        stdin, stdout, stderr = ssh.exec_command('hostname')
        remote_hostname = stdout.read().decode().strip()

        ssh.close()

        st.success(f"Connection successful! Connected to: {remote_hostname}")

    except paramiko.AuthenticationException:
        st.error("Authentication failed. Check your username and SSH key/agent.")
    except paramiko.SSHException as e:
        st.error(f"SSH error: {e}")
    except Exception as e:
        st.error(f"Connection failed: {e}")


def _validate_auto_or_int(value: str, field_name: str) -> Optional[str]:
    """Validate that value is either 'auto' or a valid integer string."""
    if value != "auto":
        try:
            int(value)
        except ValueError:
            st.error(f"{field_name} must be 'auto' or an integer, got: {value!r}")
            return None
    return value


def render_analysis_settings(config: Dict) -> bool:
    """Render analysis parameter settings."""
    st.subheader("Analysis Parameters")

    changes = False

    # fMRIPrep settings
    with st.expander("fMRIPrep Settings", expanded=True):
        if 'fmriprep' not in config:
            config['fmriprep'] = {}
        fmriprep = config['fmriprep']

        with st.form("fmriprep_form"):
            new_version = st.text_input(
                "fMRIPrep Version",
                value=fmriprep.get('version', '25.2.5'),
                help=ui_help.resolve_tooltip("control.set_config_option")
            )

            # Output spaces as multiselect
            available_spaces = [
                "MNI152NLin2009cAsym:res-2",
                "MNI152NLin6Asym:res-2",
                "MNI152NLin2009cAsym:res-native",
                "T1w",
                "fsnative",
                "fsaverage",
                "fsaverage5",
                "fsaverage6",
            ]
            current_spaces = fmriprep.get('output_spaces', [])
            new_spaces = st.multiselect(
                "Output Spaces",
                options=available_spaces,
                default=[s for s in current_spaces if s in available_spaces],
                help=ui_help.resolve_tooltip("control.set_config_option")
            )

            # Custom spaces
            custom_spaces = st.text_input(
                "Additional Custom Spaces (comma-separated)",
                value=",".join([s for s in current_spaces if s not in available_spaces]),
                help=ui_help.resolve_tooltip("control.set_config_option")
            )

            # Flags
            current_flags = fmriprep.get('flags', [])
            new_flags = st.text_area(
                "fMRIPrep Flags (one per line)",
                value="\n".join(current_flags),
                help=ui_help.resolve_tooltip("control.set_config_option"),
                height=100
            )

            st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
            if st.form_submit_button("Apply fMRIPrep Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                if new_version != fmriprep.get('version'):
                    fmriprep['version'] = new_version
                    changes = True

                # Combine standard and custom spaces
                all_spaces = new_spaces.copy()
                if custom_spaces.strip():
                    all_spaces.extend([s.strip() for s in custom_spaces.split(',') if s.strip()])

                if all_spaces != current_spaces:
                    fmriprep['output_spaces'] = all_spaces
                    changes = True

                new_flags_list = [f.strip() for f in new_flags.split('\n') if f.strip()]
                if new_flags_list != current_flags:
                    fmriprep['flags'] = new_flags_list
                    changes = True

                if changes:
                    st.success("fMRIPrep settings updated")

    # XCP-D pipeline settings (must run before connectivity analysis)
    with st.expander("XCP-D Pipeline Settings"):
        from utils.xcpd_atlases import (
            atlas_option_ids,
            format_xcpd_atlas_label,
            normalize_xcpd_atlas_selection,
            recommended_xcpd_atlases,
        )

        if 'xcpd' not in config:
            config['xcpd'] = {}
        xcpd = config['xcpd']

        st.markdown("""
**Confound Pipeline Reference**

| Pipeline | Motion (6P) | WM | CSF | Global Signal | aCompCor | AROMA |
|---|---|---|---|---|---|---|
| `24P` | X, X², ΔX, ΔX² | | | | | |
| `27P` | X, X², ΔX, ΔX² | X | X | X | | |
| `36P` | X, X², ΔX, ΔX² | X, X², ΔX, ΔX² | X, X², ΔX, ΔX² | X, X², ΔX, ΔX² | | |
| `acompcor` | X, ΔX | | | | 5 WM + 5 CSF | |
| `acompcor_gsr` | X, ΔX | | | X | 5 WM + 5 CSF | |
| `aroma` | X, ΔX | X | X | | | X |
| `aroma_gsr` | X, ΔX | X | X | X | | X |
| `gsr_only` | | | | X | | |
| `none` | | | | | | |

> **FC default (`fc`):** `acompcor` — no global signal regression (conservative; GSR is controversial).
> **FC + GSR (`fc_gsr`):** `36P` — includes GSR for comparison. Use alongside `fc` to assess GSR impact.
> **Effective Connectivity (`ec`):** `acompcor` — no smoothing, wider bandpass, stricter min-time for temporal precision.

**Motion filter:** `notch` = band-stop filter (removes respiratory artifact ~12–18 BPM); `lp` = low-pass; `none` = disabled.
**Bandpass filter:** enabled by default. Disable only if you need unfiltered residuals.
""")

        for pipeline_name in ('fc', 'fc_gsr', 'ec'):
            pipeline = xcpd.setdefault(pipeline_name, {})
            with st.form(f"xcpd_{pipeline_name}_form"):
                label = {"fc": "FC (no GSR)", "fc_gsr": "FC + GSR", "ec": "Effective Connectivity"}[pipeline_name]
                st.markdown(f"**{label} pipeline (`{pipeline_name}`)**")

                _mode_options = ["linc", "abcd", "hbcd", "nichart", "none"]
                _current_mode = pipeline.get("mode", "linc")
                _mode_index = _mode_options.index(_current_mode) if _current_mode in _mode_options else 0
                new_mode = st.selectbox(
                    "Pipeline mode",
                    options=_mode_options,
                    index=_mode_index,
                    help=ui_help.resolve_tooltip("control.set_config_option"),
                    key=f"settings_xcpd_{pipeline_name}_mode",
                )
                if new_mode == "none":
                    st.warning(
                        "⚠️ `none` mode requires many additional flags (`--abcc-qc`, `--combine-runs`, etc.) "
                        "that are not configured here. Use `linc` unless you know what you're doing."
                    )

                col1, col2, col3 = st.columns(3)

                # --- Column 1: Motion / censoring ---
                with col1:
                    st.markdown("**Motion & censoring**")
                    _nuisance_opts = ["24P", "27P", "36P", "acompcor", "acompcor_gsr", "aroma", "aroma_gsr", "gsr_only", "none"]
                    new_nuisance = st.selectbox(
                        "Nuisance regressors",
                        options=_nuisance_opts,
                        index=_nuisance_opts.index(
                            pipeline.get("nuisance_regressors", "36P" if pipeline_name == "fc_gsr" else "acompcor")
                        ),
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                        key=f"settings_xcpd_{pipeline_name}_nuisance",
                    )
                    new_fd = st.number_input(
                        "FD threshold (mm)",
                        min_value=0.0, max_value=2.0,
                        value=float(pipeline.get("fd_thresh", 0.3 if pipeline_name in ("fc", "fc_gsr") else 0.5)),
                        step=0.05,
                        key=f"settings_xcpd_{pipeline_name}_fd",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                    new_filter_type = st.selectbox(
                        "Motion filter type",
                        options=["notch", "lp", "none"],
                        index=["notch", "lp", "none"].index(pipeline.get("motion_filter_type", "notch") if pipeline.get("motion_filter_type", "notch") in ["notch", "lp", "none"] else "notch"),
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                        key=f"settings_xcpd_{pipeline_name}_filter_type",
                    )
                    new_band_min = st.number_input(
                        "Band-stop min (BPM)",
                        min_value=0, max_value=60,
                        value=int(pipeline.get("band_stop_min", 12)),
                        step=1,
                        key=f"settings_xcpd_{pipeline_name}_band_min",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                    new_band_max = st.number_input(
                        "Band-stop max (BPM)",
                        min_value=0, max_value=60,
                        value=int(pipeline.get("band_stop_max", 18)),
                        step=1,
                        key=f"settings_xcpd_{pipeline_name}_band_max",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )

                # --- Column 2: Denoising / signal ---
                with col2:
                    st.markdown("**Denoising & signal**")
                    new_dummy = st.text_input(
                        "Dummy scans",
                        value=str(pipeline.get("dummy_scans", "auto")),
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                        key=f"settings_xcpd_{pipeline_name}_dummy",
                    )
                    new_despike = st.checkbox(
                        "Despike",
                        value=bool(pipeline.get("despike", True)),
                        key=f"settings_xcpd_{pipeline_name}_despike",
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                    )
                    new_smoothing = st.number_input(
                        "Smoothing FWHM (mm)",
                        min_value=0.0, max_value=20.0,
                        value=float(pipeline.get("smoothing", 0.0 if pipeline_name == "ec" else 6.0)),
                        step=0.5,
                        key=f"settings_xcpd_{pipeline_name}_smoothing",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                    new_bpf = st.checkbox(
                        "Bandpass filter",
                        value=bool(pipeline.get("bandpass_filter", True)),
                        key=f"settings_xcpd_{pipeline_name}_bpf",
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                    )
                    new_high_pass = st.number_input(
                        "High-pass (Hz)",
                        min_value=0.0, max_value=1.0,
                        value=float(pipeline.get("high_pass", pipeline.get("lower_bpf", 0.01))),
                        step=0.005, format="%.3f",
                        key=f"settings_xcpd_{pipeline_name}_high_pass",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                    new_low_pass = st.number_input(
                        "Low-pass (Hz)",
                        min_value=0.0, max_value=1.0,
                        value=float(pipeline.get("low_pass", pipeline.get("upper_bpf", 0.1 if pipeline_name == "ec" else 0.08))),
                        step=0.005, format="%.3f",
                        key=f"settings_xcpd_{pipeline_name}_low_pass",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )

                # --- Column 3: Quality / output ---
                with col3:
                    st.markdown("**Quality & output**")
                    new_head_radius = st.text_input(
                        "Head radius",
                        value=str(pipeline.get("head_radius", "auto")),
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                        key=f"settings_xcpd_{pipeline_name}_head_radius",
                    )
                    new_min_coverage = st.number_input(
                        "Min parcel coverage",
                        min_value=0.0, max_value=1.0,
                        value=float(pipeline.get("min_coverage", 0.5)),
                        step=0.05, format="%.2f",
                        key=f"settings_xcpd_{pipeline_name}_min_coverage",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                    new_min_time = st.number_input(
                        "Minimum time (s)",
                        min_value=0, max_value=2000,
                        value=int(pipeline.get("min_time", 300 if pipeline_name == "ec" else 240)),
                        step=10,
                        key=f"settings_xcpd_{pipeline_name}_min_time",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                    new_output_type = st.selectbox(
                        "Output type",
                        options=["censored", "interpolated", "auto"],
                        index=["censored", "interpolated", "auto"].index(pipeline.get("output_type", "censored")),
                        key=f"settings_xcpd_{pipeline_name}_output_type",
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                    )
                    new_file_format = st.selectbox(
                        "File format",
                        options=["cifti", "nifti"],
                        index=["cifti", "nifti"].index(pipeline.get("file_format", "cifti")),
                        key=f"settings_xcpd_{pipeline_name}_file_format",
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                    )

                current_atlases = normalize_xcpd_atlas_selection(pipeline.get('atlases', [])) or recommended_xcpd_atlases()
                atlas_options = atlas_option_ids(config, current_atlases)
                new_atlases = st.multiselect(
                    f"Atlases",
                    options=atlas_options,
                    default=[atlas for atlas in current_atlases if atlas in atlas_options],
                    format_func=lambda atlas_id: format_xcpd_atlas_label(config, atlas_id),
                    key=f"settings_xcpd_{pipeline_name}_atlases",
                    help=ui_help.resolve_tooltip("control.set_config_option"),
                )

                st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
                if st.form_submit_button(f"Apply {label} XCP-D Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                    new_dummy = _validate_auto_or_int(new_dummy, "Dummy scans")
                    new_head_radius = _validate_auto_or_int(new_head_radius, "Head radius")
                    if new_dummy is not None and new_head_radius is not None:
                        updates = {
                            'mode': new_mode,
                            'nuisance_regressors': new_nuisance,
                            'fd_thresh': new_fd,
                            'motion_filter_type': new_filter_type,
                            'band_stop_min': new_band_min,
                            'band_stop_max': new_band_max,
                            'dummy_scans': new_dummy,
                            'despike': new_despike,
                            'smoothing': new_smoothing,
                            'bandpass_filter': new_bpf,
                            'high_pass': new_high_pass,
                            'low_pass': new_low_pass,
                            'head_radius': new_head_radius,
                            'min_coverage': new_min_coverage,
                            'min_time': new_min_time,
                            'output_type': new_output_type,
                            'file_format': new_file_format,
                            'atlases': normalize_xcpd_atlas_selection(new_atlases),
                        }
                        for key, value in updates.items():
                            if value != pipeline.get(key):
                                pipeline[key] = value
                                changes = True
                        if changes:
                            st.warning("Changing this parameter will require re-running XCP-D. Proceed?")
                            st.success(f"{label} XCP-D settings updated")

    # Connectivity settings
    with st.expander("Connectivity Analysis Settings"):
        if 'connectivity' not in config:
            config['connectivity'] = {}
        conn = config['connectivity']

        if 'local_measures' not in conn:
            conn['local_measures'] = {}
        local = conn['local_measures']

        with st.form("connectivity_form"):
            col1, col2 = st.columns(2)

            with col1:
                # TR setting with auto-detect toggle
                auto_tr = st.checkbox(
                    "Auto-detect TR from BIDS",
                    value=local.get('tr') is None,
                    help=ui_help.resolve_tooltip("control.set_config_option")
                )

                if auto_tr:
                    new_tr = None
                    st.info("TR will be auto-detected from BIDS sidecar files")
                else:
                    new_tr = st.number_input(
                        "TR (seconds)",
                        min_value=0.1,
                        max_value=10.0,
                        value=float(local.get('tr', 2.0)) if local.get('tr') else 2.0,
                        step=0.1,
                        help=ui_help.resolve_tooltip("control.enter_number")
                    )

                new_smoothing = st.number_input(
                    "Smoothing FWHM (mm)",
                    min_value=0.0,
                    max_value=20.0,
                    value=float(local.get('smoothing_fwhm', 6)),
                    step=0.5,
                    help=ui_help.resolve_tooltip("control.enter_number")
                )

            with col2:
                # Bandpass filter
                current_bp = local.get('bandpass', [0.01, 0.1])
                new_bp_low = st.number_input(
                    "Bandpass Low (Hz)",
                    min_value=0.001,
                    max_value=0.1,
                    value=float(current_bp[0]) if current_bp else 0.01,
                    step=0.005,
                    format="%.3f",
                    help=ui_help.resolve_tooltip("control.enter_number")
                )
                new_bp_high = st.number_input(
                    "Bandpass High (Hz)",
                    min_value=0.05,
                    max_value=0.5,
                    value=float(current_bp[1]) if current_bp else 0.1,
                    step=0.01,
                    format="%.2f",
                    help=ui_help.resolve_tooltip("control.enter_number")
                )

            st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
            if st.form_submit_button("Apply Connectivity Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                if new_tr != local.get('tr'):
                    local['tr'] = new_tr
                    changes = True
                if new_smoothing != local.get('smoothing_fwhm'):
                    local['smoothing_fwhm'] = new_smoothing
                    changes = True
                new_bp = [new_bp_low, new_bp_high]
                if new_bp != local.get('bandpass'):
                    local['bandpass'] = new_bp
                    changes = True

                if changes:
                    st.success("Connectivity settings updated")

    # Group analysis settings
    with st.expander("Group Analysis Settings"):
        if 'group_analysis' not in config:
            config['group_analysis'] = {}
        group = config['group_analysis']

        with st.form("group_analysis_form"):
            new_model = st.text_input(
                "Statistical Model",
                value=group.get('statistical_model', 'value ~ Group * Time + Age + Sex + MeanFD + (1|Subject)'),
                help=ui_help.resolve_tooltip("control.set_config_option")
            )

            col1, col2 = st.columns(2)

            with col1:
                available_corrections = ["FWE", "FDR", "uncorrected"]
                current_corrections = group.get('correction_methods', ['FWE', 'FDR', 'uncorrected'])
                new_corrections = st.multiselect(
                    "Correction Methods",
                    options=available_corrections,
                    default=current_corrections,
                    help=ui_help.resolve_tooltip("control.set_config_option")
                )

                new_cluster_thresh = st.number_input(
                    "Cluster Threshold (voxels)",
                    min_value=1,
                    max_value=500,
                    value=group.get('cluster_threshold', 50),
                    help=ui_help.resolve_tooltip("control.enter_number")
                )

            with col2:
                new_perms = st.number_input(
                    "Permutations",
                    min_value=100,
                    max_value=50000,
                    value=group.get('permutations', 5000),
                    step=100,
                    help=ui_help.resolve_tooltip("control.enter_number")
                )

            st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
            if st.form_submit_button("Apply Group Analysis Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                if new_model != group.get('statistical_model'):
                    group['statistical_model'] = new_model
                    changes = True
                if new_corrections != group.get('correction_methods'):
                    group['correction_methods'] = new_corrections
                    changes = True
                if new_cluster_thresh != group.get('cluster_threshold'):
                    group['cluster_threshold'] = new_cluster_thresh
                    changes = True
                if new_perms != group.get('permutations'):
                    group['permutations'] = new_perms
                    changes = True

                if changes:
                    st.success("Group analysis settings updated")

    with st.expander("External Tools"):
        tools = config.setdefault('external_tools', {})
        with st.form("external_tools_form"):
            julia_exec = st.text_input("Julia executable", value=tools.get('julia_executable', 'julia'), help=ui_help.resolve_tooltip("control.enter_path"))
            matlab_exec = st.text_input("MATLAB executable", value=tools.get('matlab_executable', 'matlab'), help=ui_help.resolve_tooltip("control.enter_path"))
            jgranger_root = st.text_input("JGranger_ncvx toolbox root", value=tools.get('jgranger_toolbox_root', ''), help=ui_help.resolve_tooltip("control.enter_path"))
            rdcm_pkg = st.text_input("rDCM Julia package", value=tools.get('rdcm_package', 'RegressionDynamicCausalModeling'), help=ui_help.resolve_tooltip("control.enter_path"))
            sdcm_pkg = st.text_input("Spectral DCM Julia package", value=tools.get('sdcm_package', 'SpectralDynamicCausalModeling'), help=ui_help.resolve_tooltip("control.enter_path"))

            st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
            if st.form_submit_button("Apply External Tool Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                updates = {
                    'julia_executable': julia_exec,
                    'matlab_executable': matlab_exec,
                    'jgranger_toolbox_root': jgranger_root,
                    'rdcm_package': rdcm_pkg,
                    'sdcm_package': sdcm_pkg,
                }
                for key, value in updates.items():
                    if value != tools.get(key):
                        tools[key] = value
                        changes = True
                if changes:
                    st.success("External tool settings updated")

    with st.expander("Effective Connectivity Methods"):
        ec_methods = config.setdefault('ec_methods', {})
        with st.form("ec_methods_form"):
            pairwise = st.checkbox("Enable pairwise Granger", value=ec_methods.get('pairwise_granger', True), help=ui_help.resolve_tooltip("control.set_config_option"))
            joint = st.checkbox("Enable joint Granger (MATLAB)", value=ec_methods.get('joint_granger', True), help=ui_help.resolve_tooltip("control.set_config_option"))
            rdcm = st.checkbox("Enable rDCM (Julia)", value=ec_methods.get('rdcm', True), help=ui_help.resolve_tooltip("control.set_config_option"))
            sdcm = st.checkbox("Enable spectral DCM (Julia)", value=ec_methods.get('spectral_dcm', True), help=ui_help.resolve_tooltip("control.set_config_option"))
            full_matrix = st.checkbox("Enable full parcel-wise Granger matrix", value=ec_methods.get('full_granger_matrix', False), help=ui_help.resolve_tooltip("control.set_config_option"))
            lag_order = st.number_input("Granger lag order", min_value=1, max_value=10, value=int(ec_methods.get('granger_lag_order', 1)), help=ui_help.resolve_tooltip("control.enter_number"))

            st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
            if st.form_submit_button("Apply EC Method Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                updates = {
                    'pairwise_granger': pairwise,
                    'joint_granger': joint,
                    'rdcm': rdcm,
                    'spectral_dcm': sdcm,
                    'full_granger_matrix': full_matrix,
                    'granger_lag_order': lag_order,
                }
                for key, value in updates.items():
                    if value != ec_methods.get(key):
                        ec_methods[key] = value
                        changes = True
                if changes:
                    st.success("Effective connectivity method settings updated")

    with st.expander("Study Design"):
        study_design = config.setdefault('study_design', {})
        with st.form("study_design_form"):
            group_var = st.text_input("Group variable", value=study_design.get('group_variable', 'Group'), help=ui_help.resolve_tooltip("control.set_config_option"))
            time_var = st.text_input("Time variable", value=study_design.get('time_variable', 'Time'), help=ui_help.resolve_tooltip("control.set_config_option"))
            session_pre = st.text_input("Pre session label", value=study_design.get('session_pre', 'ses-01'), help=ui_help.resolve_tooltip("control.set_config_option"))
            session_post = st.text_input("Post session label", value=study_design.get('session_post', 'ses-02'), help=ui_help.resolve_tooltip("control.set_config_option"))
            covariates = st.text_input(
                "Covariates (comma-separated)",
                value=", ".join(study_design.get('covariates', ['Age', 'Sex'])),
                help=ui_help.resolve_tooltip("control.set_config_option"),
            )

            st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
            if st.form_submit_button("Apply Study Design Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                updates = {
                    'group_variable': group_var,
                    'time_variable': time_var,
                    'session_pre': session_pre,
                    'session_post': session_post,
                    'covariates': [value.strip() for value in covariates.split(',') if value.strip()],
                }
                for key, value in updates.items():
                    if value != study_design.get(key):
                        study_design[key] = value
                        changes = True
                if changes:
                    st.success("Study design settings updated")

    return changes


def render_roi_configuration(config: Dict) -> bool:
    """Render ROI configuration CRUD UI."""
    from utils.roi_config import atlas_label_names, load_roi_config, save_roi_config

    st.subheader("ROI Configuration")
    changes = False

    roi_config_path = Path(config.get('roi_config', {}).get('path', config.get('paths', {}).get('roi_config_path', '')))
    label_file = Path(config.get('roi_config', {}).get('label_file', config.get('paths', {}).get('atlas_label_file', '')))

    if not roi_config_path.exists():
        st.error(f"ROI config not found: {roi_config_path}")
        return False

    roi_config = load_roi_config(roi_config_path)
    labels = atlas_label_names(label_file) if label_file.exists() else []
    rois = roi_config.get('rois', [])

    st.caption(f"Editing ROI file: `{roi_config_path}`")
    st.caption(f"Atlas labels loaded: {len(labels)}")

    if rois:
        table = []
        for roi in rois:
            table.append({
                "id": roi.get("id"),
                "label": roi.get("label"),
                "type": roi.get("type"),
                "use_as_seed": roi.get("use_as_seed", False),
                "priority": roi.get("priority", 3),
            })
        st.dataframe(table, width="stretch", hide_index=True)

    for idx, roi in enumerate(rois):
        with st.expander(f"{roi.get('label', roi.get('id'))} ({roi.get('type')})"):
            with st.form(f"roi_edit_{idx}"):
                roi["label"] = st.text_input("Label", value=roi.get("label", ""), help=ui_help.resolve_tooltip("control.set_config_option"))
                roi["type"] = st.selectbox(
                    "ROI Type",
                    options=["atlas_parcels", "mni_sphere", "nifti_mask"],
                    index=["atlas_parcels", "mni_sphere", "nifti_mask"].index(roi.get("type", "atlas_parcels")),
                    help=ui_help.resolve_tooltip("control.set_config_option"),
                )
                roi["use_as_seed"] = st.checkbox("Use as seed", value=roi.get("use_as_seed", False), help=ui_help.resolve_tooltip("control.set_config_option"))
                roi["priority"] = st.selectbox("Priority", options=[1, 2, 3], index=[1, 2, 3].index(roi.get("priority", 3)), help=ui_help.resolve_tooltip("control.set_config_option"))

                if roi["type"] == "atlas_parcels":
                    existing = roi.get("parcel_labels", [])
                    roi["parcel_labels"] = st.multiselect(
                        "Parcel labels",
                        options=labels,
                        default=[label for label in existing if label in labels],
                        key=f"parcel_labels_{idx}",
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                    )
                    roi["network_filter"] = st.text_input("Network filter", value=roi.get("network_filter", ""), help=ui_help.resolve_tooltip("control.set_config_option"))
                    roi["hemisphere"] = st.selectbox(
                        "Hemisphere",
                        options=["", "LH", "RH"],
                        index=["", "LH", "RH"].index(roi.get("hemisphere", "")) if roi.get("hemisphere", "") in ("", "LH", "RH") else 0,
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                    )
                elif roi["type"] == "mni_sphere":
                    coords = roi.get("mni_coords", [-44, 36, 20])
                    roi["mni_coords"] = [
                        st.number_input("X", value=int(coords[0]), key=f"x_{idx}", help=ui_help.resolve_tooltip("control.enter_number")),
                        st.number_input("Y", value=int(coords[1]), key=f"y_{idx}", help=ui_help.resolve_tooltip("control.enter_number")),
                        st.number_input("Z", value=int(coords[2]), key=f"z_{idx}", help=ui_help.resolve_tooltip("control.enter_number")),
                    ]
                    roi["radius_mm"] = st.number_input("Radius (mm)", min_value=1, max_value=20, value=int(roi.get("radius_mm", 6)), help=ui_help.resolve_tooltip("control.enter_number"))
                else:
                    roi["mask_path"] = st.text_input("Mask path", value=roi.get("mask_path", ""), help=ui_help.resolve_tooltip("control.enter_path"))

                col_save, col_delete = st.columns(2)
                with col_save:
                    st.caption(ui_help.inline_guidance("admin.save_roi_definition"))
                    save_clicked = st.form_submit_button("Save ROI", help=ui_help.resolve_tooltip("admin.save_roi_definition"))
                with col_delete:
                    st.caption(ui_help.inline_guidance("admin.delete_roi_definition"))
                    delete_clicked = st.form_submit_button("Delete ROI", help=ui_help.resolve_tooltip("admin.delete_roi_definition"))

                if save_clicked:
                    save_roi_config(roi_config, roi_config_path)
                    changes = True
                    st.success("ROI saved")
                if delete_clicked:
                    del rois[idx]
                    save_roi_config(roi_config, roi_config_path)
                    changes = True
                    st.rerun()

    st.markdown("---")
    with st.form("add_roi_form"):
        st.markdown("**Add New ROI**")
        new_id = st.text_input("ROI ID", help=ui_help.resolve_tooltip("control.set_config_option"))
        new_label = st.text_input("Display label", help=ui_help.resolve_tooltip("control.set_config_option"))
        new_type = st.selectbox("Definition type", options=["atlas_parcels", "mni_sphere", "nifti_mask"], help=ui_help.resolve_tooltip("control.set_config_option"))
        use_as_seed = st.checkbox("Use as seed", value=True, help=ui_help.resolve_tooltip("control.set_config_option"))
        priority = st.selectbox("Priority", options=[1, 2, 3], index=0, help=ui_help.resolve_tooltip("control.set_config_option"))

        new_roi = {
            "id": new_id,
            "label": new_label,
            "type": new_type,
            "use_as_seed": use_as_seed,
            "priority": priority,
        }
        if new_type == "atlas_parcels":
            new_roi["parcel_labels"] = st.multiselect("Parcel labels", options=labels, key="new_roi_labels", help=ui_help.resolve_tooltip("control.set_config_option"))
            new_roi["network_filter"] = st.text_input("Network filter", key="new_roi_network", help=ui_help.resolve_tooltip("control.set_config_option"))
            new_roi["hemisphere"] = st.selectbox("Hemisphere", options=["", "LH", "RH"], key="new_roi_hemi", help=ui_help.resolve_tooltip("control.set_config_option"))
        elif new_type == "mni_sphere":
            new_roi["mni_coords"] = [
                st.number_input("X", value=-44, key="new_roi_x", help=ui_help.resolve_tooltip("control.enter_number")),
                st.number_input("Y", value=36, key="new_roi_y", help=ui_help.resolve_tooltip("control.enter_number")),
                st.number_input("Z", value=20, key="new_roi_z", help=ui_help.resolve_tooltip("control.enter_number")),
            ]
            new_roi["radius_mm"] = st.number_input("Radius", min_value=1, max_value=20, value=6, key="new_roi_radius", help=ui_help.resolve_tooltip("control.enter_number"))
        else:
            new_roi["mask_path"] = st.text_input("Mask path", key="new_roi_mask", help=ui_help.resolve_tooltip("control.enter_path"))

        st.caption(ui_help.inline_guidance("admin.add_roi_definition"))
        if st.form_submit_button("Add ROI", help=ui_help.resolve_tooltip("admin.add_roi_definition")):
            if not new_id:
                st.error("ROI ID is required")
            elif any(roi.get("id") == new_id for roi in rois):
                st.error("ROI ID already exists")
            else:
                rois.append(new_roi)
                save_roi_config(roi_config, roi_config_path)
                changes = True
                st.success("ROI added")
                st.rerun()

    export_json = json.dumps(roi_config, indent=2)
    st.caption(ui_help.inline_guidance("side_effect.download_to_local"))
    st.download_button(
        "Export roi_config.json",
        data=export_json,
        file_name="roi_config.json",
        mime="application/json",
        width="stretch",
        help=ui_help.resolve_tooltip("side_effect.download_to_local"),
    )

    imported = st.file_uploader("Import ROI config", type=["json"], accept_multiple_files=False, help=ui_help.resolve_tooltip("control.select_input_files"))
    if imported is not None:
        imported_config = json.loads(imported.getvalue().decode("utf-8"))
        save_roi_config(imported_config, roi_config_path)
        st.success("ROI config imported. Reload the page to edit it.")

    st.markdown("---")
    st.markdown("**ROI Preview**")
    render_roi_preview(rois)

    return changes


def render_roi_preview(rois: List[Dict[str, Any]]) -> None:
    """Show a lightweight MNI preview for sphere ROIs."""
    sphere_rois = [roi for roi in rois if roi.get("type") == "mni_sphere" and roi.get("mni_coords")]
    atlas_rois = [roi for roi in rois if roi.get("type") == "atlas_parcels"]
    mask_rois = [roi for roi in rois if roi.get("type") == "nifti_mask"]

    col1, col2, col3 = st.columns(3)
    with col1:
        st.metric("Sphere ROIs", len(sphere_rois))
    with col2:
        st.metric("Atlas parcel ROIs", len(atlas_rois))
    with col3:
        st.metric("Mask ROIs", len(mask_rois))

    if sphere_rois:
        fig, axes = plt.subplots(1, 3, figsize=(12, 4))
        projections = [("Sagittal", 0, 1), ("Coronal", 1, 2), ("Axial", 0, 2)]
        for ax, (title, x_idx, y_idx) in zip(axes, projections):
            for roi in sphere_rois:
                coords = roi["mni_coords"]
                ax.scatter(coords[x_idx], coords[y_idx], label=roi["id"])
                ax.text(coords[x_idx], coords[y_idx], roi["id"], fontsize=8)
            ax.set_title(title)
            ax.axhline(0, color="lightgray", linewidth=1)
            ax.axvline(0, color="lightgray", linewidth=1)
        fig.tight_layout()
        st.pyplot(fig)
    else:
        st.caption("Add one or more MNI sphere ROIs to preview them in MNI coordinate space.")


def _qc_profile_delete_refusal(profile_key: str):
    """Return an actionable message when deleting *profile_key* cannot persist.

    A profile that the shipped defaults define, or that the file does not
    store, would reappear on the next load, so deleting it here would look like
    a successful delete and then silently do nothing. The delete is refused
    instead: nothing is changed in the session and nothing is written.
    """

    from utils.config import DEFAULT_CONFIG_PATH, read_raw_config

    raw_document = _effective_raw_document()
    stored = _raw_value(raw_document, ("group_analysis", "qc_profiles", profile_key))
    try:
        default_raw, _sha = read_raw_config(DEFAULT_CONFIG_PATH)
    except Exception:  # pragma: no cover - defensive
        default_raw = {}
    defaulted = _raw_value(
        default_raw, ("group_analysis", "qc_profiles", profile_key)
    )

    if stored is None and defaulted is None:
        # Only this session knows about it; removing it is durable.
        return None
    if stored is None:
        return (
            f"Profile '{profile_key}' is not stored in this project's "
            "configuration file; it comes from the shipped defaults. Deleting "
            "it here would not change anything, so nothing was deleted and "
            "nothing was written. Edit the shipped default configuration "
            "outside the app if that profile must go."
        )
    if defaulted is not None:
        return (
            f"Profile '{profile_key}' is defined by the shipped defaults as "
            "well as by this project's file, so deleting it here would only "
            "bring it back on the next load. Nothing was deleted and nothing "
            "was written. Edit the shipped default configuration outside the "
            "app if that profile must go."
        )
    return None


def render_qc_profiles(config: Dict) -> bool:
    """Render QC profiles editor."""
    st.subheader("QC Profiles")

    st.markdown("""
    QC profiles define thresholds for motion and signal quality checks.
    Different profiles can be used for different analysis sensitivity requirements.
    """)

    changes = False

    # Ensure group_analysis and qc_profiles exist
    if 'group_analysis' not in config:
        config['group_analysis'] = {}
    if 'qc_profiles' not in config['group_analysis']:
        config['group_analysis']['qc_profiles'] = {}

    profiles = config['group_analysis']['qc_profiles']

    # Display existing profiles
    profile_names = list(profiles.keys())

    if profile_names:
        st.markdown("**Existing Profiles:**")

        for profile_key in profile_names:
            profile = profiles[profile_key]

            with st.expander(f"{profile.get('name', profile_key)} - {profile.get('description', '')}"):
                with st.form(f"profile_form_{profile_key}"):
                    col1, col2 = st.columns(2)

                    with col1:
                        new_name = st.text_input(
                            "Profile Name",
                            value=profile.get('name', profile_key),
                            key=f"profile_name_{profile_key}",
                            help=ui_help.resolve_tooltip("control.set_config_option"),
                        )
                        new_desc = st.text_input(
                            "Description",
                            value=profile.get('description', ''),
                            key=f"profile_desc_{profile_key}",
                            help=ui_help.resolve_tooltip("control.set_config_option"),
                        )
                        new_fd_thresh = st.number_input(
                            "FD Threshold (mm)",
                            min_value=0.1,
                            max_value=2.0,
                            value=float(profile.get('fd_threshold', 0.5)),
                            step=0.1,
                            key=f"profile_fd_{profile_key}",
                            help=ui_help.resolve_tooltip("control.enter_number"),
                        )
                        new_fd_metric = st.selectbox(
                            "FD Metric",
                            options=["mean", "median", "max"],
                            index=["mean", "median", "max"].index(profile.get('fd_metric', 'mean')),
                            key=f"profile_fd_metric_{profile_key}",
                            help=ui_help.resolve_tooltip("control.set_config_option"),
                        )

                    with col2:
                        new_min_vol = st.number_input(
                            "Minimum Volumes",
                            min_value=100,
                            max_value=1000,
                            value=profile.get('min_volumes', 350),
                            key=f"profile_vol_{profile_key}",
                            help=ui_help.resolve_tooltip("control.enter_number"),
                        )
                        new_tsnr = st.number_input(
                            "tSNR Threshold",
                            min_value=10.0,
                            max_value=100.0,
                            value=float(profile.get('tsnr_threshold', 30)),
                            step=5.0,
                            key=f"profile_tsnr_{profile_key}",
                            help=ui_help.resolve_tooltip("control.enter_number"),
                        )
                        new_exclude = st.checkbox(
                            "Exclude if Missing Data",
                            value=profile.get('exclude_if_missing', False),
                            key=f"profile_exclude_{profile_key}",
                            help=ui_help.resolve_tooltip("control.set_config_option"),
                        )

                    col_save, col_delete = st.columns(2)

                    with col_save:
                        st.caption(ui_help.inline_guidance("admin.update_qc_profile"))
                        if st.form_submit_button("Update Profile", help=ui_help.resolve_tooltip("admin.update_qc_profile")):
                            profile['name'] = new_name
                            profile['description'] = new_desc
                            profile['fd_threshold'] = new_fd_thresh
                            profile['fd_metric'] = new_fd_metric
                            profile['min_volumes'] = new_min_vol
                            profile['tsnr_threshold'] = new_tsnr
                            profile['exclude_if_missing'] = new_exclude
                            changes = True
                            st.success(f"Profile '{new_name}' updated")

                    with col_delete:
                        st.caption(ui_help.inline_guidance("admin.delete_qc_profile"))
                        if st.form_submit_button("Delete Profile", type="secondary", help=ui_help.resolve_tooltip("admin.delete_qc_profile")):
                            refusal = _qc_profile_delete_refusal(profile_key)
                            if refusal:
                                # Refused rather than silently no-op: the
                                # profile would come back on the next load, so
                                # nothing is changed and nothing is written.
                                st.error(refusal)
                            else:
                                del profiles[profile_key]
                                changes = True
                                st.rerun()

    # Add new profile
    st.markdown("---")
    st.markdown("**Add New Profile:**")

    with st.form("new_profile_form"):
        col1, col2 = st.columns(2)

        with col1:
            new_key = st.text_input(
                "Profile Key (lowercase, no spaces)",
                value="",
                help=ui_help.resolve_tooltip("control.set_config_option")
            )
            new_name = st.text_input(
                "Display Name",
                value="",
                help=ui_help.resolve_tooltip("control.set_config_option"),
            )
            new_desc = st.text_input(
                "Description",
                value="",
                help=ui_help.resolve_tooltip("control.set_config_option"),
            )

        with col2:
            new_fd = st.number_input(
                "FD Threshold",
                min_value=0.1,
                max_value=2.0,
                value=0.5,
                step=0.1,
                help=ui_help.resolve_tooltip("control.enter_number"),
            )
            new_tsnr = st.number_input(
                "tSNR Threshold",
                min_value=10.0,
                max_value=100.0,
                value=30.0,
                help=ui_help.resolve_tooltip("control.enter_number"),
            )
            new_min_vol = st.number_input(
                "Min Volumes",
                min_value=100,
                max_value=1000,
                value=350,
                help=ui_help.resolve_tooltip("control.enter_number"),
            )

        st.caption(ui_help.inline_guidance("admin.add_qc_profile"))
        if st.form_submit_button("Add Profile", help=ui_help.resolve_tooltip("admin.add_qc_profile")):
            if new_key and new_key not in profiles:
                profiles[new_key] = {
                    'name': new_name or new_key,
                    'description': new_desc,
                    'fd_threshold': new_fd,
                    'fd_metric': 'mean',
                    'min_volumes': new_min_vol,
                    'tsnr_threshold': new_tsnr,
                    'exclude_if_missing': False,
                }
                changes = True
                st.success(f"Profile '{new_name or new_key}' added")
                st.rerun()
            elif not new_key:
                st.error("Profile key is required")
            else:
                st.error(f"Profile '{new_key}' already exists")

    return changes


def _apply_uploaded_configuration(config_path, uploaded_config, typed_word) -> None:
    """Stage an uploaded document as the session candidate.

    The upload is type checked, hydrated and validated entirely in memory.
    Nothing reaches the active file until Save Configuration performs the
    single conflict-safe write, and that write is an allowlisted patch against
    the ORIGINAL on-disk document: keys this page does not edit are never
    stored, and the active project's root path and project name/description
    are preserved regardless of what the upload says.

    The on-disk baseline and hash are deliberately left untouched, so Save
    compares the staged candidate with the file that will actually be patched
    and widget edits made after the import are included in the same write.

    The upload is refused, with a bounded and actionable message, when it is
    recursive, too deep or too large, and when it replaces a section the
    on-disk baseline holds as a mapping with a non-mapping. Without the second
    check a malformed section reaches the allowlisted diff, where every leaf
    below it reads as absent and Save then deletes that section's explicit
    values from the project file.
    """

    from utils.config import (
        ConfigError,
        assert_document_structure,
        hydrate_config,
        validate_section_mappings,
    )

    if (typed_word or "").strip() != IMPORT_CONFIRM_WORD:
        st.error(
            f"Type {IMPORT_CONFIRM_WORD} in the confirmation field to adopt "
            "the uploaded configuration."
        )
        return

    if not isinstance(uploaded_config, dict):
        st.error(
            "The uploaded file must contain a YAML mapping; nothing was "
            "applied."
        )
        return

    if not _require_fresh_disk(config_path):
        return

    try:
        # Refuse a cyclic alias / alias bomb before anything is copied, merged
        # or hydrated: those helpers recurse and would raise an uncaught
        # RecursionError instead of telling the administrator what is wrong.
        assert_document_structure(
            uploaded_config, source="The uploaded configuration"
        )
        # Refuse a malformed section before it can be staged: Save diffs the
        # staged candidate against the baseline below, so a section that is not
        # a mapping here would silently erase that section's explicit values.
        validate_section_mappings(
            uploaded_config,
            st.session_state.get("settings_baseline") or {},
            source="The uploaded configuration",
        )

        candidate_raw = copy.deepcopy(uploaded_config)
        previous = st.session_state.get("settings_config") or {}
        raw_active = st.session_state.get("settings_raw") or {}

        # Identity is never taken from an upload: the same rule Reset uses.
        root_value = raw_active.get("project_root") or previous.get("project_root")
        if root_value:
            candidate_raw["project_root"] = root_value

        raw_project = raw_active.get("project")
        previous_project = previous.get("project") or {}
        project_section = candidate_raw.setdefault("project", {})
        if not isinstance(project_section, dict):
            project_section = {}
            candidate_raw["project"] = project_section
        for key in ("name", "description"):
            if isinstance(raw_project, dict) and key in raw_project:
                project_section[key] = raw_project[key]
            elif key in previous_project:
                project_section[key] = previous_project[key]

        hydrated = hydrate_config(candidate_raw)
    except (ConfigError, ValueError, RecursionError) as exc:
        # RecursionError is listed as a last-resort net only: the structural
        # guard above already refuses the cycles that could cause it.
        st.error(f"The uploaded configuration is not valid: {exc}")
        return

    st.session_state.settings_config = hydrated
    st.session_state.settings_imported = True
    st.session_state.settings_explicit_bind_mounts = None
    # Disarms the typed confirmation and empties the uploader on the next run.
    _invalidate_widget_state()
    st.rerun()


def render_import_export(config: Dict, config_path: Path, default_config_path: Path):
    """Render import/export functionality."""
    st.subheader("Import / Export Configuration")

    col1, col2 = st.columns(2)

    with col1:
        st.markdown("**Export Configuration**")

        # Export the RAW sparse document so templates, ``${var}`` references
        # and ``~`` survive a round trip. The hydrated view is a different
        # document and is labelled as such below.
        raw_document = st.session_state.get("settings_raw") or {}
        yaml_content = yaml.dump(raw_document, default_flow_style=False, sort_keys=False)

        st.caption(
            "The download is the raw project file: only the keys this project "
            "stores, with `${var}` references and `~` left unexpanded."
        )
        st.caption(ui_help.inline_guidance("side_effect.download_to_local"))
        st.download_button(
            label="Download YAML",
            data=yaml_content,
            file_name=f"{config.get('project', {}).get('name', 'config').replace(' ', '_').lower()}_config.yaml",
            mime="text/yaml",
            width="stretch",
            help=ui_help.resolve_tooltip("side_effect.download_to_local"),
        )

        # Show current config preview
        with st.expander("Preview Current Configuration"):
            st.caption("Raw project file (what Download YAML contains):")
            st.code(yaml_content, language="yaml")
            st.caption(
                "Hydrated view (defaults, derived paths and expanded "
                "templates; not what is written to disk):"
            )
            st.code(
                yaml.dump(config, default_flow_style=False, sort_keys=False),
                language="yaml",
            )

    with col2:
        st.markdown("**Import Configuration**")
        st.caption(
            "An uploaded file is staged in this session only. Save "
            "Configuration writes just the values this page can edit that "
            "differ from the project file; every other key in the upload is "
            "ignored, and this project's root path and project name and "
            "description are kept."
        )

        uploaded_file = st.file_uploader(
            "Upload YAML Configuration",
            type=['yaml', 'yml'],
            key="settings_import_uploader",
            help=ui_help.resolve_tooltip("control.select_input_files")
        )

        if uploaded_file is not None:
            from utils.config import ConfigError, assert_document_structure

            try:
                uploaded_config = yaml.safe_load(uploaded_file.read())
                # Refuse a recursive alias / alias bomb here, before the
                # preview below serialises it and before any staging happens:
                # both steps would otherwise fail with an uncaught
                # RecursionError instead of telling the administrator what is
                # wrong with the file.
                assert_document_structure(
                    uploaded_config, source="The uploaded configuration"
                )
            except yaml.YAMLError as e:
                st.error(f"Invalid YAML file: {e}")
            except (ConfigError, RecursionError) as e:
                st.error(f"The uploaded configuration is not valid: {e}")
            except Exception as e:
                st.error(f"Error loading file: {e}")
            else:
                st.success("File loaded successfully!")

                with st.expander("Preview Uploaded Configuration"):
                    st.code(yaml.dump(uploaded_config, default_flow_style=False), language="yaml")

                import_confirmation = st.text_input(
                    "Type IMPORT to confirm",
                    key="settings_import_confirmation",
                    help=ui_help.resolve_tooltip("control.type_confirmation"),
                )
                st.caption(ui_help.inline_guidance("admin.apply_uploaded_configuration"))
                if st.button("Apply Uploaded Configuration", type="primary", help=ui_help.resolve_tooltip("admin.apply_uploaded_configuration")):
                    _apply_uploaded_configuration(
                        config_path, uploaded_config, import_confirmation
                    )

    st.markdown("---")

    # Config file info
    st.markdown("**Configuration Files**")

    col1, col2 = st.columns(2)

    with col1:
        st.markdown(f"**Current Config:**  \n`{config_path}`")
        if config_path.exists():
            stat = config_path.stat()
            from datetime import datetime
            mod_time = datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S')
            st.caption(f"Last modified: {mod_time}")

    with col2:
        st.markdown(f"**Default Config:**  \n`{default_config_path}`")
        if default_config_path.exists():
            st.caption("Used as template for new projects")


def render_user_management(auth: Dict[str, Any] | None = None) -> None:
    """Administrator-only user account and password management tab."""
    import hashlib
    from utils.auth import (
        VALID_PERMISSIONS,
        VALID_ROLES,
        _queue_refresh_current_session_password_cookie,
        admin_create_user,
        admin_reset_password,
        admin_update_user,
        current_account,
        current_user,
        is_admin,
        list_user_summaries,
    )
    from utils.projects import auth_settings, load_projects

    st.subheader("User Accounts")
    auth = dict(auth) if auth is not None else auth_settings()
    actor = current_user()
    fresh_actor = current_account(auth, actor["username"]) if actor else None
    if not is_admin(fresh_actor):
        st.error("Administrator access required.")
        return

    st.info(
        "Changes on this tab write immediately to the user accounts file and "
        "do not require Save Configuration below."
    )

    flash = st.session_state.pop("_settings_users_flash", None)
    if flash:
        level, msg = flash
        if level == "success":
            st.success(msg)
        elif level == "warning":
            st.warning(msg)
        else:
            st.error(msg)

    try:
        summaries = list_user_summaries(auth)
    except Exception as exc:
        st.error(f"Could not read user accounts: {exc}")
        return
    if not summaries:
        st.error("No user accounts could be loaded.")
        return

    try:
        project_ids = sorted(load_projects().keys())
    except Exception:
        project_ids = []

    table_rows = []
    for row in summaries:
        if row["disabled"]:
            status_label = "disabled"
        elif row["locked"]:
            status_label = "locked"
        elif not row["role_valid"]:
            status_label = "invalid role"
        elif not row.get("projects_valid", True):
            status_label = "invalid projects"
        else:
            status_label = "active"
        table_rows.append(
            {
                "Username": row["username"],
                "Display Name": row["display_name"],
                "Role": row["role"] or "(missing)",
                "Projects": ", ".join(row["projects"]),
                "Permissions": ", ".join(row["permissions"]),
                "Status": status_label,
                "Last Login": row["last_login_at"],
            }
        )
    st.dataframe(table_rows, width="stretch", hide_index=True)

    summary_by_name = {row["username"]: row for row in summaries}
    usernames = list(summary_by_name.keys())

    def _row_revision(row: Dict[str, Any]) -> str:
        return hashlib.sha256(
            json.dumps(row, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()

    st.markdown("---")
    st.markdown("### Reset User Password")
    with st.form("settings_users_reset_pw_form", clear_on_submit=True):
        reset_target = st.selectbox(
            "Select user for password reset",
            usernames,
            key="settings_users_reset_target",
            help=ui_help.resolve_tooltip("control.select_user_account"),
        )
        reset_pw = st.text_input(
            "New password",
            type="password",
            autocomplete="new-password",
            key="settings_users_reset_pw",
            help=ui_help.resolve_tooltip("control.enter_password"),
        )
        reset_pw_rep = st.text_input(
            "Repeat new password",
            type="password",
            autocomplete="new-password",
            key="settings_users_reset_pw_rep",
            help=ui_help.resolve_tooltip("control.enter_password"),
        )
        st.caption(ui_help.inline_guidance("admin.reset_user_password"))
        reset_submitted = st.form_submit_button(
            "Reset user password",
            type="primary",
            key="settings_users_reset_pw_btn",
            help=ui_help.resolve_tooltip("admin.reset_user_password"),
        )
    if reset_submitted:
        if not reset_pw:
            st.error("Enter a new password before resetting.")
        elif reset_pw != reset_pw_rep:
            st.error("New passwords do not match.")
        else:
            audit_errors: list[str] = []
            try:
                new_pw_hash = admin_reset_password(
                    auth,
                    actor_username=fresh_actor["username"],
                    target_username=reset_target,
                    new_password=reset_pw,
                    audit_errors=audit_errors,
                )
            except (PermissionError, ValueError, KeyError, OSError, TimeoutError) as exc:
                st.error(str(exc))
            else:
                notes: list[str] = []
                level = "success"
                if reset_target == fresh_actor["username"]:
                    refreshed = _queue_refresh_current_session_password_cookie(
                        auth,
                        reset_target,
                        expected_password_hash=new_pw_hash,
                    )
                    if not refreshed:
                        level = "warning"
                        notes.append(
                            "this browser's persistent session could not be refreshed; please sign in again"
                        )
                if audit_errors:
                    level = "warning"
                    notes.append("audit log write failed: " + "; ".join(audit_errors))
                msg = f"Password updated for {reset_target}."
                if notes:
                    msg += " Note: " + "; ".join(notes) + "."
                st.session_state.pop("_settings_users_loaded_target", None)
                st.session_state["_settings_users_flash"] = (level, msg)
                st.rerun()

    st.markdown("---")
    st.markdown("### Edit User Account")
    edit_target = st.selectbox(
        "Select user to edit",
        usernames,
        key="settings_users_edit_target",
        help=ui_help.resolve_tooltip("control.select_user_account"),
    )
    target_row = summary_by_name[edit_target]
    if not target_row.get("role_valid", True):
        st.warning(
            f"Account '{edit_target}' has an invalid stored role "
            f"({target_row.get('role')!r}). Saving here sets a valid role."
        )
    if not target_row.get("projects_valid", True):
        st.warning(
            f"Account '{edit_target}' has an invalid stored project assignment. "
            "Saving here replaces it with the selected project list."
        )

    if st.session_state.get("_settings_users_loaded_target") != edit_target:
        st.session_state["settings_users_edit_display"] = target_row["display_name"]
        st.session_state["settings_users_edit_role"] = (
            target_row["role"] if target_row.get("role") in VALID_ROLES else "ra"
        )
        st.session_state["settings_users_edit_projects"] = list(target_row["projects"])
        st.session_state["settings_users_edit_perms"] = list(target_row["permissions"])
        st.session_state["settings_users_edit_disabled"] = bool(target_row["disabled"])
        st.session_state["settings_users_edit_lift_lockout"] = False
        st.session_state["_settings_users_loaded_target"] = edit_target
        st.session_state["_settings_users_loaded_revision"] = _row_revision(target_row)

    edit_project_options = sorted(set(project_ids) | set(target_row["projects"]))
    with st.form("settings_users_edit_form", clear_on_submit=False):
        edit_display = st.text_input(
            "Display name",
            key="settings_users_edit_display",
            help=ui_help.resolve_tooltip("control.edit_user_field"),
        )
        edit_role = st.selectbox(
            "Role",
            list(VALID_ROLES),
            key="settings_users_edit_role",
            help=ui_help.resolve_tooltip("control.edit_user_field"),
        )
        edit_projects = st.multiselect(
            "Assigned projects",
            edit_project_options,
            key="settings_users_edit_projects",
            help=ui_help.resolve_tooltip("control.edit_user_field"),
        )
        edit_perms = st.multiselect(
            "Permissions",
            list(VALID_PERMISSIONS),
            key="settings_users_edit_perms",
            help=ui_help.resolve_tooltip("control.edit_user_field"),
        )
        edit_disabled = st.checkbox(
            "Account disabled",
            key="settings_users_edit_disabled",
            help=ui_help.resolve_tooltip("control.edit_user_field"),
        )
        edit_lift_lockout = st.checkbox(
            "Lift login lockout",
            key="settings_users_edit_lift_lockout",
            help=ui_help.resolve_tooltip("control.edit_user_field"),
        )
        st.caption(ui_help.inline_guidance("admin.update_user_account"))
        edit_submitted = st.form_submit_button(
            "Save user account",
            key="settings_users_save_btn",
            help=ui_help.resolve_tooltip("admin.update_user_account"),
        )
    if edit_submitted:
        loaded_rev = st.session_state.get("_settings_users_loaded_revision")
        if loaded_rev and loaded_rev != _row_revision(target_row):
            st.session_state.pop("_settings_users_loaded_target", None)
            st.session_state["_settings_users_flash"] = (
                "warning",
                f"Account '{edit_target}' changed on disk before your save. "
                "Reloaded the latest values; review and save again.",
            )
            st.rerun()
        audit_errors = []
        try:
            admin_update_user(
                auth,
                actor_username=fresh_actor["username"],
                target_username=edit_target,
                display_name=edit_display,
                role=edit_role,
                projects=list(edit_projects),
                permissions=list(edit_perms),
                disabled=bool(edit_disabled),
                lift_lockout=bool(edit_lift_lockout),
                audit_errors=audit_errors,
            )
        except (PermissionError, ValueError, KeyError, OSError, TimeoutError) as exc:
            st.error(str(exc))
        else:
            level = "warning" if audit_errors else "success"
            msg = f"Updated account settings for {edit_target}."
            if audit_errors:
                msg += " Note: audit log write failed: " + "; ".join(audit_errors) + "."
            st.session_state.pop("_settings_users_loaded_target", None)
            st.session_state["_settings_users_flash"] = (level, msg)
            st.rerun()

    st.markdown("---")
    st.markdown("### Create New User")
    with st.form("settings_users_create_form", clear_on_submit=True):
        create_username = st.text_input(
            "New username",
            key="settings_users_create_username",
            help=ui_help.resolve_tooltip("control.edit_user_field"),
        )
        create_display = st.text_input(
            "New display name",
            key="settings_users_create_display",
            help=ui_help.resolve_tooltip("control.edit_user_field"),
        )
        create_role = st.selectbox(
            "New user role",
            list(VALID_ROLES),
            index=list(VALID_ROLES).index("ra"),
            key="settings_users_create_role",
            help=ui_help.resolve_tooltip("control.edit_user_field"),
        )
        create_projects = st.multiselect(
            "Initial projects",
            project_ids,
            key="settings_users_create_projects",
            help=ui_help.resolve_tooltip("control.edit_user_field"),
        )
        create_pw = st.text_input(
            "Initial password",
            type="password",
            autocomplete="new-password",
            key="settings_users_create_pw",
            help=ui_help.resolve_tooltip("control.enter_password"),
        )
        create_pw_rep = st.text_input(
            "Repeat initial password",
            type="password",
            autocomplete="new-password",
            key="settings_users_create_pw_rep",
            help=ui_help.resolve_tooltip("control.enter_password"),
        )
        st.caption(ui_help.inline_guidance("admin.create_user_account"))
        create_submitted = st.form_submit_button(
            "Create user account",
            key="settings_users_create_btn",
            help=ui_help.resolve_tooltip("admin.create_user_account"),
        )
    if create_submitted:
        if not create_username.strip() or not create_pw:
            st.error("Enter both a username and an initial password.")
        elif create_pw != create_pw_rep:
            st.error("Initial passwords do not match.")
        else:
            audit_errors = []
            try:
                created = admin_create_user(
                    auth,
                    actor_username=fresh_actor["username"],
                    username=create_username,
                    password=create_pw,
                    role=create_role,
                    projects=list(create_projects),
                    display_name=create_display,
                    audit_errors=audit_errors,
                )
            except (PermissionError, ValueError, OSError, TimeoutError) as exc:
                st.error(str(exc))
            else:
                level = "warning" if audit_errors else "success"
                msg = f"Created user account {created['username']}."
                if audit_errors:
                    msg += " Note: audit log write failed: " + "; ".join(audit_errors) + "."
                st.session_state.pop("_settings_users_loaded_target", None)
                st.session_state["_settings_users_flash"] = (level, msg)
                st.rerun()
