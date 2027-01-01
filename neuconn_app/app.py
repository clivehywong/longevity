"""
NeuConn - Neuroimaging Connectivity Suite
==========================================

A comprehensive Streamlit app for neuroimaging QC, preprocessing, and connectivity analysis.

Features:
- Multi-modality QC (anat, func, dwi, fmap)
- HPC preprocessing (fMRIPrep, QSIPrep, QSIRecon)
- Denoising (FSL FIX, ICA-AROMA)
- Connectivity analysis (local measures, seed-based, effective, graph theory)
- Group-level statistics (LME, ANCOVA, permutation tests)
- Comparison tools
- Pipeline automation

Usage:
    streamlit run app.py

Configuration:
    Edit config via Settings page or edit YAML directly in ~/neuconn_projects/
"""

import streamlit as st
from pathlib import Path
import os
import sys

# Add utils to path
sys.path.insert(0, str(Path(__file__).parent))

from utils.config import load_config
from utils.pipeline_state import (
    approval_entry,
    approval_entry_warning,
    approval_is_approved,
    load_pipeline_state,
)
from utils.projects import (
    auth_settings,
    available_projects,
    ensure_project_bids_skeleton,
    load_projects,
)
from utils.auth import (
    can_access_project,
    can_analyze,
    current_user,
    is_admin,
    render_logout_button,
    require_login,
)


# Page configuration
st.set_page_config(
    page_title="NeuConn - Neuroimaging Connectivity Suite",
    page_icon="🧠",
    layout="wide",
    initial_sidebar_state="expanded"
)


def _load_project_config(project):
    """Load the registry's project config.

    The registry is the single source of truth. A stale per-user override must
    not silently point a nested project at the longevity BIDS tree.
    """
    return load_config(str(project.config_path))


def _activate_project(project, projects):
    if st.session_state.get("active_project") != project.id:
        keep = {"auth_user", "auth_settings", "auth_expires_at", "auth_remember", "auth_pw_fp", "_cookie_project", "_pending_session_cookie", "_session_logged_out", "project_selector"}
        for key in list(st.session_state.keys()):
            if key not in keep:
                del st.session_state[key]
        st.session_state["active_project"] = project.id
    st.session_state["active_project_obj"] = project
    st.session_state["active_projects"] = projects
    st.session_state["config"] = _load_project_config(project)
    st.session_state["current_user"] = current_user()
    project.ensure_layout()
    if project.id == "loneliness":
        ensure_project_bids_skeleton(project)


def _bootstrap():
    projects = load_projects()
    registry_auth = auth_settings()
    user = require_login(
        registry_auth,
        {p.id: p.label for p in projects.values()},
    )

    sidebar = st.sidebar
    sidebar.title("🧠 NeuConn")
    sidebar.markdown("Neuroimaging Connectivity Suite")
    sidebar.markdown("---")

    allowed = available_projects(projects, user)
    if not allowed:
        st.error("Your account is not assigned to any project. Contact an administrator.")
        st.stop()

    env_project = os.environ.get("NEUCONN_ACTIVE_PROJECT")
    active_id = st.session_state.get("active_project") or env_project
    if active_id not in {p.id for p in allowed}:
        active_id = allowed[0].id

    if len(allowed) == 1:
        project = allowed[0]
        sidebar.caption(f"Project: **{project.label}**")
    else:
        project_by_label = {p.label: p for p in allowed}
        labels = list(project_by_label)
        default_index = next(
            (i for i, label in enumerate(labels) if project_by_label[label].id == active_id),
            0,
        )
        chosen = sidebar.selectbox(
            "Project",
            labels,
            index=default_index,
            key="project_selector",
        )
        project = project_by_label[chosen]

    if not can_access_project(user, project.id):
        st.error("You do not have access to this project.")
        st.stop()

    _activate_project(project, projects)
    sidebar.caption(f"📁 {project.label}")
    if project.id == "longevity":
        render_pipeline_gate_summary(st.session_state.config)
    _sync_session_project_cookie(registry_auth)
    return project, user


def main():
    """Main application entry point with hierarchical navigation."""
    project, user = _bootstrap()

    is_legacy_project = project.id == "longevity"
    admin = is_admin(user)
    analyze = can_analyze(user)

    if is_legacy_project:
        # Longevity is the only project that currently exposes analysis
        # categories. Analysts get them; RAs stay on ingest + QC. Pipeline
        # Builder and Settings remain administrator-only.
        if admin:
            categories = ["📥 Data Ingest", "🔍 Data QC", "🧠 fMRI Analysis",
                          "🔗 dMRI Analysis", "🔄 Comparison", "⚙️ Pipeline Builder",
                          "⚙️ Settings"]
        elif analyze:
            categories = ["📥 Data Ingest", "🔍 Data QC", "🧠 fMRI Analysis",
                          "🔗 dMRI Analysis", "🔄 Comparison"]
        else:
            categories = ["📥 Data Ingest", "🔍 Data QC"]
    else:
        categories = ["📥 Data Ingest", "🔍 Data QC"]
        if admin:
            categories.append("⚙️ Settings")

    category = st.sidebar.radio(
        "Select Category:",
        categories,
        key="main_category",
    )

    if category == "📥 Data Ingest":
        render_data_ingest()
    elif category == "🔍 Data QC":
        render_data_qc()
    elif category == "🧠 fMRI Analysis":
        if not analyze:
            st.error("Analysis access requires an analyst or administrator role.")
            return
        render_fmri_analysis()
    elif category == "🔗 dMRI Analysis":
        if not analyze:
            st.error("Analysis access requires an analyst or administrator role.")
            return
        render_dmri_analysis()
    elif category == "🔄 Comparison":
        if not analyze:
            st.error("Analysis access requires an analyst or administrator role.")
            return
        st.title("🔄 Comparison Tool")
        st.info("🚧 Implementation coming in Phase 9")
    elif category == "⚙️ Pipeline Builder":
        if not admin:
            st.error("Administrator access required.")
            return
        st.title("⚙️ Pipeline Builder")
        st.info("🚧 Implementation coming in Phase 10")
    elif category == "⚙️ Settings":
        if not admin:
            st.error("Administrator access required.")
            return
        render_settings()


def _sync_ingest_page_query() -> None:
    _sync_query_param("ingest_page")


def render_data_ingest():
    import importlib.util

    options = [
        "Dashboard", "Participants", "Upload DICOM", "Review & Commit",
        "Verify Identity", "MRI Protocol", "Compare Series", "Jobs & History",
        "Ingest Guide",
    ]
    requested_page = st.query_params.get("ingest_page", "")
    if requested_page in options:
        st.session_state["ingest_page"] = requested_page
    if st.session_state.get("ingest_page") not in options:
        st.session_state["ingest_page"] = "Dashboard"
    page = st.sidebar.selectbox(
        "Ingest:",
        options,
        key="ingest_page",
        on_change=_sync_ingest_page_query,
    )
    modules = {
        "Dashboard": ("ingest_dashboard", "00_ingest_dashboard.py"),
        "Upload DICOM": ("ingest_upload", "01_upload.py"),
        "Review & Commit": ("ingest_review", "02_review_commit.py"),
        "Jobs & History": ("ingest_jobs_page", "03_jobs.py"),
        "Participants": ("ingest_participants", "04_participants.py"),
        "MRI Protocol": ("ingest_mri_protocol", "05_mri_protocol.py"),
        "Verify Identity": ("ingest_verify_identity", "06_verify_identity.py"),
        "Compare Series": ("ingest_compare_series", "07_compare_series.py"),
        "Ingest Guide": ("ingest_guide", "08_ingest_guide.py"),
    }
    module_name, filename = modules[page]
    spec = importlib.util.spec_from_file_location(
        module_name,
        Path(__file__).parent / "pages_ingest" / filename,
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    module.render()


def render_data_qc():
    """Render Data QC pages with modality-based organization."""

    # Level 2: Modality selection
    modality = st.sidebar.radio(
        "Select Modality:",
        ["📊 Dataset Overview", "📋 Subject Data", "🧠 Anatomical", "🎯 Functional",
         "🔗 Diffusion", "🗺️ Field Maps"],
        key="qc_modality"
    )

    if modality == "📊 Dataset Overview":
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "dataset_overview",
                Path(__file__).parent / "pages_general_qc" / "00_dataset_overview.py"
            )
            module = importlib.util.module_from_spec(spec)
            sys.modules['dataset_overview'] = module  # Register module
            spec.loader.exec_module(module)
            module.render()
        except Exception as e:
            st.error(f"❌ Error loading Dataset Overview: {e}")
            import traceback
            st.code(traceback.format_exc())

            # Fallback: show basic info
            st.write("Debug: Trying direct import...")
            st.write(f"App dir: {Path(__file__).parent}")
            st.write(f"Page path: {Path(__file__).parent / 'pages_general_qc' / '00_dataset_overview.py'}")
            st.write(f"Exists: {(Path(__file__).parent / 'pages_general_qc' / '00_dataset_overview.py').exists()}")

    elif modality == "📋 Subject Data":
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "subject_data",
            Path(__file__).parent / "pages_general_qc" / "08_subject_data.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.render()

    elif modality == "🧠 Anatomical":
        # Level 3: QC tool
        tool = st.sidebar.selectbox(
            "QC Tool:",
            ["Visual Check", "Papaya Viewer", "Dimension Table", "Mark/Exclude"]
        )

        if tool == "Visual Check":
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "anat_visual_check",
                Path(__file__).parent / "pages_general_qc" / "01_anat_visual_check.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        elif tool == "Papaya Viewer":
            st.info("🚧 Papaya Viewer coming in Phase 4")
        elif tool == "Dimension Table":
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "dimension_table",
                Path(__file__).parent / "pages_general_qc" / "03_dimension_table.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        elif tool == "Mark/Exclude":
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "exclusion_manager",
                Path(__file__).parent / "pages_general_qc" / "04_exclusion_manager.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()

    elif modality == "🎯 Functional":
        tool = st.sidebar.selectbox("QC Tool:", ["Visual Check", "Papaya Viewer", "Dimension Table", "Mark/Exclude"])

        if tool == "Visual Check":
            import importlib.util
            spec = importlib.util.spec_from_file_location("func_visual_check",
                Path(__file__).parent / "pages_general_qc" / "05_func_visual_check.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        elif tool == "Dimension Table":
            import importlib.util
            spec = importlib.util.spec_from_file_location("dimension_table",
                Path(__file__).parent / "pages_general_qc" / "03_dimension_table.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        elif tool == "Mark/Exclude":
            import importlib.util
            spec = importlib.util.spec_from_file_location("exclusion_manager",
                Path(__file__).parent / "pages_general_qc" / "04_exclusion_manager.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        else:
            st.info("🚧 Coming soon")

    elif modality == "🔗 Diffusion":
        tool = st.sidebar.selectbox("QC Tool:", ["Visual Check", "Papaya Viewer", "Dimension Table", "Mark/Exclude"])

        if tool == "Visual Check":
            import importlib.util
            spec = importlib.util.spec_from_file_location("dwi_visual_check",
                Path(__file__).parent / "pages_general_qc" / "06_dwi_visual_check.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        else:
            st.info("🚧 Coming soon")

    elif modality == "🗺️ Field Maps":
        tool = st.sidebar.selectbox("QC Tool:", ["Visual Check", "Papaya Viewer", "Dimension Table"])

        if tool == "Visual Check":
            import importlib.util
            spec = importlib.util.spec_from_file_location("fmap_visual_check",
                Path(__file__).parent / "pages_general_qc" / "07_fmap_visual_check.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        else:
            st.info("🚧 Coming soon")


def render_fmri_analysis():
    """Render fMRI analysis pages."""
    config = st.session_state.get("config", {})
    state = load_pipeline_state(config) if config else {}

    # Level 2: Pipeline stage
    stage = st.sidebar.radio(
        "Pipeline Stage:",
        ["🔧 Preprocessing", "👤 Subject-Level", "👥 Group-Level"],
        key="fmri_stage"
    )

    if stage == "🔧 Preprocessing":
        # Level 3: Preprocessing tool
        tool = st.sidebar.selectbox(
            "Preprocessing:",
            [
                "📊 fMRI Dashboard",
                "fMRIPrep Submit",
                "fMRIPrep QC Reports",
                "XCP-D Pipeline",
                "XCP-D QC Reports",
                "FSL FIX",
                "fMRIPost-AROMA",
                "Denoising Comparison",
                "📖 Preprocessing Guide",
            ]
        )

        if tool == "📊 fMRI Dashboard":
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "fmri_dashboard",
                Path(__file__).parent / "pages_fmri" / "preprocessing" / "00_fmri_dashboard.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        elif tool == "fMRIPrep Submit":
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "hpc_submit",
                Path(__file__).parent / "pages_fmri" / "preprocessing" / "01_hpc_submit.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        elif tool == "fMRIPrep QC Reports":
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "fmriprep_qc_reports",
                Path(__file__).parent / "pages_fmri" / "preprocessing" / "02_qc_reports.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        elif tool == "XCP-D Pipeline":
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "xcpd_pipeline",
                Path(__file__).parent / "pages_fmri" / "preprocessing" / "06_xcpd_pipeline.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        elif tool == "XCP-D QC Reports":
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "xcpd_qc_reports",
                Path(__file__).parent / "pages_fmri" / "preprocessing" / "07_xcpd_qc_reports.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        elif tool == "📖 Preprocessing Guide":
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "preprocessing_guide",
                Path(__file__).parent / "pages_fmri" / "preprocessing" / "08_preprocessing_guide.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        else:
            st.title(f"🔧 fMRI Preprocessing - {tool}")
            st.info("🚧 Implementation coming in future phases")

    elif stage == "👤 Subject-Level":
        qc_approved = approval_is_approved(state, "qc_gate")
        if not qc_approved:
            st.warning("Subject-level analysis is locked until the Post-XCP-D QC gate is approved.")

        # Level 3: Analysis type
        analysis = st.sidebar.selectbox(
            "Analysis:",
            [
                "📊 Local Measures Viewer",
                "🎯 Seed Connectivity Viewer",
                "🕸️ Network Viewer",
                "Effective Connectivity",
                "📊 Local Measures Coverage",
                "📤 Submit Seed Connectivity",
                "📤 Submit Network Connectivity",
                "📖 Functional Analysis Guide",
            ]
        )

        import importlib.util

        if analysis == "📊 Local Measures Viewer":
            page_path = Path(__file__).parent / "pages_connectivity" / "01_fALFF_ReHo.py"
            module_name = "conn_falff_reho_viewer"
        elif analysis == "🎯 Seed Connectivity Viewer":
            page_path = Path(__file__).parent / "pages_connectivity" / "02_Seed_Connectivity.py"
            module_name = "conn_seed_connectivity_viewer"
        elif analysis == "🕸️ Network Viewer":
            page_path = Path(__file__).parent / "pages_connectivity" / "network_connectivity.py"
            module_name = "network_connectivity"
        elif analysis == "📊 Local Measures Coverage":
            page_path = Path(__file__).parent / "pages_connectivity_submit" / "01_local_measures_coverage.py"
            module_name = "conn_local_measures_coverage"
        elif analysis == "📤 Submit Seed Connectivity":
            page_path = Path(__file__).parent / "pages_connectivity_submit" / "02_submit_seed_connectivity.py"
            module_name = "conn_submit_seed_connectivity"
        elif analysis == "📤 Submit Network Connectivity":
            page_path = Path(__file__).parent / "pages_connectivity_submit" / "03_submit_network_connectivity.py"
            module_name = "conn_submit_network_connectivity"
        elif analysis == "📖 Functional Analysis Guide":
            page_path = Path(__file__).parent / "pages_connectivity" / "00_Functional_Analysis_Guide.py"
            module_name = "conn_functional_analysis_guide"
        else:
            page_path = Path(__file__).parent / "pages_fmri" / "subject_level" / "03_effective_connectivity.py"
            module_name = "fmri_subject_effective_connectivity"

        spec = importlib.util.spec_from_file_location(module_name, page_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.render()

    elif stage == "👥 Group-Level":
        qc_approved = approval_is_approved(state, "qc_gate")
        subject_ready = state.get("steps", {}).get("subject_level", {}).get("status") == "completed"

        # Level 3: Analysis type — submit page is always accessible; viewer pages are gate-locked
        analysis = st.sidebar.selectbox(
            "Analysis:",
            ["📤 Submit Group Statistics", "🗺️ Group Results Viewer", "📊 Results Summary", "Voxelwise", "ROI Analysis", "Graph Theory", "Visualization"]
        )

        import importlib.util

        if analysis == "📤 Submit Group Statistics":
            page_path = Path(__file__).parent / "pages_connectivity_submit" / "04_submit_group_stats.py"
            module_name = "conn_submit_group_stats"
            spec = importlib.util.spec_from_file_location(module_name, page_path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        elif analysis == "🗺️ Group Results Viewer":
            page_path = Path(__file__).parent / "pages_connectivity" / "03_Group_Seed_Connectivity.py"
            module_name = "conn_group_seed_viewer"
            spec = importlib.util.spec_from_file_location(module_name, page_path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        elif analysis == "📊 Results Summary":
            page_path = Path(__file__).parent / "pages_connectivity" / "04_Group_Results_Summary.py"
            module_name = "conn_group_results_summary"
            spec = importlib.util.spec_from_file_location(module_name, page_path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()
        else:
            if not qc_approved:
                st.warning("Group-level analysis is locked until the Post-XCP-D QC gate is approved.")
                return
            if not subject_ready:
                st.warning("Group-level analysis is locked until subject-level outputs are generated.")
                return
            st.title(f"👥 fMRI Group-Level - {analysis}")
            st.info("🚧 Implementation coming in Phases 8-11")


def render_dmri_analysis():
    """Render dMRI analysis pages."""

    # Similar structure to fMRI
    stage = st.sidebar.radio(
        "Pipeline Stage:",
        ["🔧 Preprocessing", "👤 Subject-Level", "👥 Group-Level"],
        key="dmri_stage"
    )

    # Local import: the module-level import list is left untouched so the A3
    # control anchors of the pre-existing sidebar widgets keep their line
    # numbers (and therefore their stable control ids).
    from utils import ui_help

    if stage == "🔧 Preprocessing":
        import importlib.util

        options = [
            "FastSurfer Dashboard",
            "FastSurfer Upload & T1 Prep",
            "FastSurfer Processing",
            "FastSurfer Monitoring",
            "FastSurfer Download",
            "FastSurfer Cleanup",
        ]
        page = st.sidebar.selectbox(
            "Preprocessing:",
            options,
            key="dmri_fs_page",
            help=ui_help.resolve_tooltip("control.navigate_to_page"),
        )
        modules = {
            "FastSurfer Dashboard": ("fastsurfer_dashboard", "00_fastsurfer_dashboard.py"),
            "FastSurfer Upload & T1 Prep": ("fastsurfer_upload", "01_fastsurfer_upload.py"),
            "FastSurfer Processing": ("fastsurfer_processing", "02_fastsurfer_processing.py"),
            "FastSurfer Monitoring": ("fastsurfer_monitoring", "03_fastsurfer_monitoring.py"),
            "FastSurfer Download": ("fastsurfer_download", "04_fastsurfer_download.py"),
            "FastSurfer Cleanup": ("fastsurfer_cleanup", "05_fastsurfer_cleanup.py"),
        }
        module_name, filename = modules[page]
        spec = importlib.util.spec_from_file_location(
            module_name,
            Path(__file__).parent / "pages_fastsurfer" / filename,
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        module.render()
    else:
        st.info("🚧 dMRI pages coming in Phase 12")


def render_settings():
    """Render Settings page for configuration editing."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "settings_page",
            Path(__file__).parent / "pages_settings" / "settings_page.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.render()
    except Exception as e:
        st.error(f"Error loading Settings page: {e}")
        import traceback
        st.code(traceback.format_exc())


def _fd_gate_sidebar_state(config):
    """Return ``(verified, message)`` for the sidebar FD-approval indicator.

    The indicator is green only when the stored approval still covers every
    value in the active configuration *file*. Without an active project
    configuration path there is no file to verify against, so the session copy
    is never trusted for a green indicator. This never raises: a sidebar caption
    must not be able to break the page, so any failure is reported as "stale or
    unverified".
    """

    try:
        from utils.xcpd_approval import require_current_fd_gate

        project = st.session_state.get("active_project_obj")
        config_path = getattr(project, "config_path", None)
        if not config_path:
            return (
                False,
                "No active project configuration is available, so the FD "
                "approval cannot be verified against the file this app would "
                "use.",
            )
        require_current_fd_gate(config, config_path=config_path)
        return True, ""
    except Exception as exc:  # noqa: BLE001 - a sidebar caption must never raise
        return False, str(exc)


def render_pipeline_gate_summary(config):
    """Show compact fMRI and dMRI pipeline gate state in the sidebar."""
    if not config:
        return

    state = {}
    try:
        state = load_pipeline_state(config)
    except Exception:  # noqa: BLE001 - a sidebar caption must never raise
        state = {}
    fd_verified, fd_message = _fd_gate_sidebar_state(config)
    qc_entry, qc_problem = approval_entry(state, "qc_gate")
    qc_gate = qc_entry.get("approved") is True
    subject_status = state.get("steps", {}).get("subject_level", {}).get("status", "not_started")

    # Probe dMRI preprocessing dirs for basic gate indicators
    paths = config.get("paths", {})
    qsiprep_dir = paths.get("qsiprep_dir", "")
    dmri_ready = bool(qsiprep_dir and Path(qsiprep_dir).exists())

    st.sidebar.markdown("**fMRI gates**")
    if fd_verified:
        st.sidebar.caption("🟢 FD approval")
    else:
        st.sidebar.caption("🟠 FD approval (stale or unverified)")
        st.sidebar.caption(f"↳ {fd_message}")
    st.sidebar.caption(f"{'🟢' if qc_gate else '🟠'} XCP-D QC approval")
    if qc_problem:
        st.sidebar.caption("↳ " + approval_entry_warning("qc_gate", qc_problem))
    st.sidebar.caption(f"{'🟢' if subject_status == 'completed' else '⚪'} Subject-level outputs")

    st.sidebar.markdown("**dMRI gates**")
    st.sidebar.caption(f"{'🟢' if dmri_ready else '⚪'} QSIPrep outputs")
    st.sidebar.caption("⚪ Tractography QC")
    st.sidebar.markdown("---")


def _sync_query_param(key: str) -> None:
    from utils.ingest_navigation import sync_query_param_from_state

    sync_query_param_from_state(key)


def _sync_session_project_cookie(auth_cfg) -> None:
    from utils.auth import _sync_remembered_project_cookie

    _sync_remembered_project_cookie(auth_cfg)


def _sidebar_account_footer() -> None:
    if not current_user():
        return
    render_logout_button(auth_settings())


def _with_sidebar_account_footer(fn):
    import functools
    from streamlit.runtime.scriptrunner_utils.exceptions import (
        RerunException,
        StopException,
    )

    @functools.wraps(fn)
    def _wrapped():
        try:
            result = fn()
        except (RerunException, StopException):
            raise
        except Exception:
            try:
                _sidebar_account_footer()
            except Exception:
                pass
            raise
        _sidebar_account_footer()
        return result

    return _wrapped


main = _with_sidebar_account_footer(main)


if __name__ == "__main__":
    # Entrypoint shell only (Track A, native-route-privacy).
    #
    # With neuconn_app/pages retired, Streamlit no longer runs in v1 multipage
    # mode, which made browser Back a hard navigation. Registering a single
    # authenticated default page via st.navigation restores CLIENT-SIDE routing
    # for Back while keeping navigation hidden. Per the installed Streamlit
    # 1.51.0 docs, st.navigation ignores the pages/ directory across all
    # sessions, so the 8 retired native modules stay retired.
    #
    # What this does NOT do: a full page RELOAD still starts a new Streamlit
    # session and therefore still requires re-authentication. After signing in
    # again the ingest_page deep link is honoured. Back and reload are different
    # behaviours; only Back is made client-side here.
    #
    # This is NOT a navigation-content redesign: main() and all custom sidebar
    # logic are unchanged, and set_page_config stays at module level.
    st.navigation(
        [st.Page(main, title="NeuConn", icon="🧠", default=True)],
        position="hidden",
    ).run()
