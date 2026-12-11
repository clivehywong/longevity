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
from typing import Dict, Any, Tuple, List
import json
import matplotlib.pyplot as plt
import yaml
import copy
import os

from utils import ui_help


def render():
    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.settings"))

    """Main settings page render function."""
    from utils.config import load_config, save_config, merge_configs
    from utils.roi_config import atlas_label_names, load_roi_config, save_roi_config

    st.title("Settings")

    # Determine config file path
    config_path = Path.home() / "neuconn_projects" / "longevity.yaml"
    default_config_path = Path(__file__).parent.parent / "config" / "default_config.yaml"

    # Show current config file being edited
    st.info(f"Editing: {config_path}")

    # Load current config
    if 'settings_config' not in st.session_state:
        st.session_state.settings_config = load_config(str(config_path))

    config = st.session_state.settings_config

    # Create tabs for organization
    tab_project, tab_paths, tab_hpc, tab_software, tab_analysis, tab_roi, tab_qc, tab_actions = st.tabs([
        "Project",
        "Paths",
        "HPC Settings",
        "Software / Images",
        "Analysis Parameters",
        "ROI Config",
        "QC Profiles",
        "Import/Export"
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

    # Save button (always visible at bottom)
    st.markdown("---")
    col1, col2, col3 = st.columns([1, 1, 2])

    with col1:
        st.caption(ui_help.inline_guidance("admin.save_configuration_file"))
        if st.button("Save Configuration", type="primary", width="stretch", help=ui_help.resolve_tooltip("admin.save_configuration_file")):
            try:
                save_config(config, str(config_path))
                # Update main session state config
                st.session_state.config = config.copy()
                st.success(f"Configuration saved to {config_path}")
            except Exception as e:
                st.error(f"Error saving configuration: {e}")

    with col2:
        st.caption(ui_help.inline_guidance("admin.reset_configuration_to_defaults"))
        if st.button("Reset to Defaults", width="stretch", help=ui_help.resolve_tooltip("admin.reset_configuration_to_defaults")):
            try:
                with open(default_config_path, 'r') as f:
                    default_config = yaml.safe_load(f)
                st.session_state.settings_config = default_config
                st.rerun()
            except Exception as e:
                st.error(f"Error loading defaults: {e}")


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


def _validate_auto_or_int(value: str, field_name: str) -> str:
    """Validate that value is either 'auto' or a valid integer string."""
    if value != "auto":
        try:
            int(value)
        except ValueError:
            st.error(f"{field_name} must be 'auto' or an integer, got: {value!r}")
            st.stop()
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
                    key=f"xcpd_{pipeline_name}_mode",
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
                        key=f"xcpd_{pipeline_name}_nuisance",
                    )
                    new_fd = st.number_input(
                        "FD threshold (mm)",
                        min_value=0.0, max_value=2.0,
                        value=float(pipeline.get("fd_thresh", 0.3 if pipeline_name in ("fc", "fc_gsr") else 0.5)),
                        step=0.05,
                        key=f"xcpd_{pipeline_name}_fd",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                    new_filter_type = st.selectbox(
                        "Motion filter type",
                        options=["notch", "lp", "none"],
                        index=["notch", "lp", "none"].index(pipeline.get("motion_filter_type", "notch") if pipeline.get("motion_filter_type", "notch") in ["notch", "lp", "none"] else "notch"),
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                        key=f"xcpd_{pipeline_name}_filter_type",
                    )
                    new_band_min = st.number_input(
                        "Band-stop min (BPM)",
                        min_value=0, max_value=60,
                        value=int(pipeline.get("band_stop_min", 12)),
                        step=1,
                        key=f"xcpd_{pipeline_name}_band_min",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                    new_band_max = st.number_input(
                        "Band-stop max (BPM)",
                        min_value=0, max_value=60,
                        value=int(pipeline.get("band_stop_max", 18)),
                        step=1,
                        key=f"xcpd_{pipeline_name}_band_max",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )

                # --- Column 2: Denoising / signal ---
                with col2:
                    st.markdown("**Denoising & signal**")
                    new_dummy = st.text_input(
                        "Dummy scans",
                        value=str(pipeline.get("dummy_scans", "auto")),
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                        key=f"xcpd_{pipeline_name}_dummy",
                    )
                    new_despike = st.checkbox(
                        "Despike",
                        value=bool(pipeline.get("despike", True)),
                        key=f"xcpd_{pipeline_name}_despike",
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                    )
                    new_smoothing = st.number_input(
                        "Smoothing FWHM (mm)",
                        min_value=0.0, max_value=20.0,
                        value=float(pipeline.get("smoothing", 0.0 if pipeline_name == "ec" else 6.0)),
                        step=0.5,
                        key=f"xcpd_{pipeline_name}_smoothing",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                    new_bpf = st.checkbox(
                        "Bandpass filter",
                        value=bool(pipeline.get("bandpass_filter", True)),
                        key=f"xcpd_{pipeline_name}_bpf",
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                    )
                    new_high_pass = st.number_input(
                        "High-pass (Hz)",
                        min_value=0.0, max_value=1.0,
                        value=float(pipeline.get("high_pass", pipeline.get("lower_bpf", 0.01))),
                        step=0.005, format="%.3f",
                        key=f"xcpd_{pipeline_name}_high_pass",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                    new_low_pass = st.number_input(
                        "Low-pass (Hz)",
                        min_value=0.0, max_value=1.0,
                        value=float(pipeline.get("low_pass", pipeline.get("upper_bpf", 0.1 if pipeline_name == "ec" else 0.08))),
                        step=0.005, format="%.3f",
                        key=f"xcpd_{pipeline_name}_low_pass",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )

                # --- Column 3: Quality / output ---
                with col3:
                    st.markdown("**Quality & output**")
                    new_head_radius = st.text_input(
                        "Head radius",
                        value=str(pipeline.get("head_radius", "auto")),
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                        key=f"xcpd_{pipeline_name}_head_radius",
                    )
                    new_min_coverage = st.number_input(
                        "Min parcel coverage",
                        min_value=0.0, max_value=1.0,
                        value=float(pipeline.get("min_coverage", 0.5)),
                        step=0.05, format="%.2f",
                        key=f"xcpd_{pipeline_name}_min_coverage",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                    new_min_time = st.number_input(
                        "Minimum time (s)",
                        min_value=0, max_value=2000,
                        value=int(pipeline.get("min_time", 300 if pipeline_name == "ec" else 240)),
                        step=10,
                        key=f"xcpd_{pipeline_name}_min_time",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                    new_output_type = st.selectbox(
                        "Output type",
                        options=["censored", "interpolated", "auto"],
                        index=["censored", "interpolated", "auto"].index(pipeline.get("output_type", "censored")),
                        key=f"xcpd_{pipeline_name}_output_type",
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                    )
                    new_file_format = st.selectbox(
                        "File format",
                        options=["cifti", "nifti"],
                        index=["cifti", "nifti"].index(pipeline.get("file_format", "cifti")),
                        key=f"xcpd_{pipeline_name}_file_format",
                        help=ui_help.resolve_tooltip("control.set_config_option"),
                    )

                current_atlases = normalize_xcpd_atlas_selection(pipeline.get('atlases', [])) or recommended_xcpd_atlases()
                atlas_options = atlas_option_ids(config, current_atlases)
                new_atlases = st.multiselect(
                    f"Atlases",
                    options=atlas_options,
                    default=[atlas for atlas in current_atlases if atlas in atlas_options],
                    format_func=lambda atlas_id: format_xcpd_atlas_label(config, atlas_id),
                    key=f"xcpd_{pipeline_name}_atlases",
                    help=ui_help.resolve_tooltip("control.set_config_option"),
                )

                st.caption(ui_help.inline_guidance("admin.apply_section_settings"))
                if st.form_submit_button(f"Apply {label} XCP-D Settings", help=ui_help.resolve_tooltip("admin.apply_section_settings")):
                    new_dummy = _validate_auto_or_int(new_dummy, "Dummy scans")
                    new_head_radius = _validate_auto_or_int(new_head_radius, "Head radius")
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


def render_import_export(config: Dict, config_path: Path, default_config_path: Path):
    """Render import/export functionality."""
    st.subheader("Import / Export Configuration")

    col1, col2 = st.columns(2)

    with col1:
        st.markdown("**Export Configuration**")

        # Generate YAML content
        yaml_content = yaml.dump(config, default_flow_style=False, sort_keys=False)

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
            st.code(yaml_content, language="yaml")

    with col2:
        st.markdown("**Import Configuration**")

        uploaded_file = st.file_uploader(
            "Upload YAML Configuration",
            type=['yaml', 'yml'],
            help=ui_help.resolve_tooltip("control.select_input_files")
        )

        if uploaded_file is not None:
            try:
                uploaded_config = yaml.safe_load(uploaded_file.read())

                st.success("File loaded successfully!")

                with st.expander("Preview Uploaded Configuration"):
                    st.code(yaml.dump(uploaded_config, default_flow_style=False), language="yaml")

                st.caption(ui_help.inline_guidance("admin.apply_uploaded_configuration"))
                if st.button("Apply Uploaded Configuration", type="primary", help=ui_help.resolve_tooltip("admin.apply_uploaded_configuration")):
                    st.session_state.settings_config = uploaded_config
                    st.rerun()

            except yaml.YAMLError as e:
                st.error(f"Invalid YAML file: {e}")
            except Exception as e:
                st.error(f"Error loading file: {e}")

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
