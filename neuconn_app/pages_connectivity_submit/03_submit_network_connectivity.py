"""Submit network-level connectivity analyses (XCP-D backend).

Supports:
* **Local** — serial subprocess execution via ``LocalConnectivityRunner``.
* **HPC**   — SLURM array submission via ``ConnectivityWorkflowManager``
  (with Pre-flight Checks, static/data upload, Monitor, and Download/Cleanup).
"""

from __future__ import annotations

import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, NamedTuple

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils import ui_help
from utils.config import load_config
from utils.connectivity_download import (
    build_network_download_command,
    download_network_results,
)
from utils.connectivity_workflow import ConnectivityWorkflowManager
from utils.hpc import HPCConfig, HPCConnection
from utils.local_connectivity_runner import LocalConnectivityRunner
from utils.xcpd_outputs import (
    KNOWN_PIPELINES,
    XcpdDiscovery,
    discover_atlas_ids,
    discover_custom_volumetric_atlases,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "script"))
try:
    from connectivity_measures import MEASURES as _MEASURES_REGISTRY
    ALL_MEASURES = list(_MEASURES_REGISTRY.keys())
except Exception:
    ALL_MEASURES = [
        "pearson", "spearman", "partial_correlation",
        "plv", "wpli", "coherence",
        "amplitude_envelope_correlation", "mutual_information",
    ]

STATE_PREFIX = "submit_network_"

STATIC_FILE_MANIFEST: list[tuple[str, str, str]] = [
    (
        "Brain mask (HPC)",
        "atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz",
        "atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz",
    ),
    (
        "Network compute script (HPC)",
        "script/compute_network_connectivity_xcpd.py",
        "script/compute_network_connectivity_xcpd.py",
    ),
    (
        "Connectivity measures (HPC)",
        "script/connectivity_measures.py",
        "script/connectivity_measures.py",
    ),
    (
        "Submit script (HPC)",
        "script/hpc_submit_subject_level.py",
        "script/hpc_submit_subject_level.py",
    ),
    (
        "XCP-D outputs util (HPC)",
        "neuconn_app/utils/xcpd_outputs.py",
        "neuconn_app/utils/xcpd_outputs.py",
    ),
]

_PREFLIGHT_ICON = {"pass": "✅", "fail": "❌", "warn": "⚠️", "skip": "⏭️"}
_STATUS_BADGE = {
    "submitted": "⏳ Pending",
    "running": "🔄 Running",
    "completed": "✅ Completed",
    "failed": "❌ Failed",
    "cancelled": "🚫 Cancelled",
}


class PreflightResult(NamedTuple):
    name: str
    status: str
    detail: str


class UploadResult(NamedTuple):
    name: str
    status: str
    detail: str


def _effective_static_manifest(
    project_root: str, selected_atlases: list[str]
) -> list[tuple[str, str, str]]:
    """Return core static files plus any selected custom volumetric atlases."""
    items = list(STATIC_FILE_MANIFEST)
    root = Path(project_root)
    custom = discover_custom_volumetric_atlases(root)
    for atlas_name in selected_atlases:
        if atlas_name in custom:
            for p in custom[atlas_name]:
                try:
                    rel = p.relative_to(root).as_posix()
                except ValueError:
                    continue
                items.append((f"Atlas {atlas_name}: {p.name} (HPC)", rel, rel))
    return items


@st.cache_data(ttl=60, show_spinner=False)
def _discover_subjects_sessions(bids_root: str, pipeline: str) -> dict[str, list[str]]:
    disc = XcpdDiscovery(Path(bids_root), pipeline=pipeline)
    result: dict[str, list[str]] = {}
    for sub in disc.list_subjects(pipeline):
        sessions = disc.list_sessions(sub, pipeline)
        if sessions:
            result[sub] = sessions
    return result


@st.cache_data(ttl=60, show_spinner=False)
def _discover_atlases(bids_root: str, pipeline: str) -> list[str]:
    """Return atlas IDs available for this pipeline.

    Includes XCP-D ``mean_timeseries`` atlases plus staged 2 mm
    ``MNI152NLin6Asym`` volumetric atlases (e.g., ``Shen268``) whenever at
    least one session provides unsmoothed ``denoised_bold``.  Returns an empty
    list when nothing is on disk.
    """
    return discover_atlas_ids(
        Path(bids_root), pipeline, include_custom_volumetric=True
    )


def _get_config() -> dict:
    return st.session_state.get("config") or load_config()


def _run_local_preflight(
    bids_root: str, pipeline: str, subjects: list[str], atlases: list[str]
) -> list[PreflightResult]:
    results: list[PreflightResult] = []
    root = Path(bids_root)
    custom = discover_custom_volumetric_atlases(root)
    if any(a in custom for a in atlases):
        mask_path = root / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz"
        if mask_path.is_file():
            results.append(PreflightResult("Brain mask (local)", "pass", str(mask_path)))
        else:
            results.append(PreflightResult("Brain mask (local)", "fail", f"Missing: {mask_path}"))
    script_path = root / "script" / "compute_network_connectivity_xcpd.py"
    results.append(
        PreflightResult("Network compute script (local)", "pass", str(script_path))
        if script_path.is_file()
        else PreflightResult("Network compute script (local)", "fail", f"Missing: {script_path}")
    )
    xcpd_dir = root / "derivatives" / "preprocessing" / "xcpd" / pipeline
    missing = [s for s in subjects if not (xcpd_dir / s).exists()] if xcpd_dir.exists() else subjects
    if not missing:
        results.append(PreflightResult(f"XCP-D outputs ({pipeline})", "pass", f"All {len(subjects)} subject(s) found"))
    else:
        sample = ", ".join(missing[:5]) + ("…" if len(missing) > 5 else "")
        results.append(PreflightResult(f"XCP-D outputs ({pipeline})", "warn", f"{len(missing)}/{len(subjects)} missing: {sample}"))
    return results


_ATLAS_DIR_RE = re.compile(r"^atlas-[A-Za-z0-9._-]+$")
_SAFE_GROUP_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _validate_atlas_dir(atlas_dir: str) -> str:
    text = str(atlas_dir).strip()
    if not _ATLAS_DIR_RE.fullmatch(text):
        raise ValueError(f"Unsafe atlas directory name: {atlas_dir!r}")
    return text


def _run_hpc_preflight(
    bids_root: str, pipeline: str, subjects: list[str], atlases: list[str], config: dict
) -> tuple[list[PreflightResult], list[str]]:
    results: list[PreflightResult] = []
    missing_xcpd: list[str] = []
    try:
        hpc_cfg = HPCConfig.from_config(config)
    except Exception as exc:
        return [PreflightResult("HPC config", "fail", str(exc))], []

    if not hpc_cfg.host or not hpc_cfg.user or not hpc_cfg.remote_base:
        return [PreflightResult("HPC config", "fail", "host, user, or remote_paths.base not configured")], []
    results.append(PreflightResult("HPC config", "pass", f"{hpc_cfg.user}@{hpc_cfg.host}"))

    conn = HPCConnection(hpc_cfg)
    try:
        conn.connect()
    except Exception as exc:
        results.append(PreflightResult("SSH connection", "fail", str(exc)))
        return results, []
    results.append(PreflightResult("SSH connection", "pass", f"Connected to {hpc_cfg.host}"))

    manifest = _effective_static_manifest(bids_root, atlases)
    for name, _local_rel, remote_rel in manifest:
        remote_path = f"{hpc_cfg.remote_base}/{remote_rel}"
        try:
            stdout, _, rc = conn.execute(f"test -f {shlex.quote(remote_path)} && echo OK", timeout=15)
            results.append(
                PreflightResult(name, "pass", remote_path)
                if rc == 0 and "OK" in stdout
                else PreflightResult(name, "fail", f"Not found on HPC: {remote_path}")
            )
        except Exception as exc:
            results.append(PreflightResult(name, "fail", str(exc)))

    xcpd_dir = f"{hpc_cfg.remote_base}/derivatives/preprocessing/xcpd/{pipeline}"
    custom = discover_custom_volumetric_atlases(Path(bids_root))
    has_vol = any(a in custom for a in atlases)
    has_tsv = any(a not in custom for a in atlases)
    patterns: list[tuple[str, str]] = []
    if has_vol:
        patterns.append(("denoised BOLD", "*_desc-denoised_bold.nii.gz"))
    if has_tsv or not patterns:
        patterns.append(("atlas timeseries TSV", "*_stat-mean_timeseries.tsv"))
    missing_set: set[str] = set()
    if subjects:
        subs_arg = " ".join(shlex.quote(s) for s in subjects)
        for label_desc, file_pat in patterns:
            batch_cmd = (
                f"for s in {subs_arg}; do "
                f"  n=$(find {shlex.quote(xcpd_dir)}/\"$s\" -maxdepth 3 -name {shlex.quote(file_pat)} -path '*/func/*' 2>/dev/null | wc -l); "
                f"  echo \"$s:$n\"; "
                f"done"
            )
            try:
                stdout, _, _ = conn.execute(batch_cmd, timeout=60)
                counts: dict[str, int] = {}
                for line in stdout.strip().splitlines():
                    if ":" in line:
                        sub, n = line.rsplit(":", 1)
                        try:
                            counts[sub.strip()] = int(n.strip())
                        except ValueError:
                            pass
                miss = [s for s in subjects if counts.get(s, 0) == 0]
                missing_set.update(miss)
                if not miss:
                    results.append(
                        PreflightResult(f"XCP-D {label_desc} on HPC", "pass", f"All {len(subjects)} subject(s) have {file_pat}")
                    )
                else:
                    sample = ", ".join(miss[:5]) + ("…" if len(miss) > 5 else "")
                    results.append(
                        PreflightResult(f"XCP-D {label_desc} on HPC", "warn", f"{len(miss)}/{len(subjects)} missing {file_pat}: {sample}")
                    )
            except Exception as exc:
                results.append(PreflightResult(f"XCP-D {label_desc} on HPC", "warn", str(exc)))
    missing_xcpd = sorted(missing_set)

    try:
        conn.disconnect()
    except Exception:
        pass
    return results, missing_xcpd


def _upload_static_files_to_hpc(
    project_root: str, selected_atlases: list[str], config: dict
) -> list[UploadResult]:
    root = Path(project_root)
    manifest = _effective_static_manifest(project_root, selected_atlases)
    results: list[UploadResult] = []
    for name, local_rel, _ in manifest:
        if not (root / local_rel).is_file():
            results.append(UploadResult(name, "error", f"Local file not found: {root / local_rel}"))
    if any(r.status == "error" for r in results):
        return results

    hpc_cfg = HPCConfig.from_config(config)
    conn = HPCConnection(hpc_cfg)
    try:
        conn.connect()
        for name, local_rel, remote_rel in manifest:
            local = root / local_rel
            remote = f"{hpc_cfg.remote_base}/{remote_rel}"
            try:
                conn.mkdir_p(str(Path(remote).parent))
                conn.sftp.put(str(local), remote)
                results.append(UploadResult(name, "ok", remote))
            except Exception as exc:
                results.append(UploadResult(name, "error", str(exc)))
        file_group = str((config.get("hpc", {}).get("slurm", {}) or {}).get("file_group") or "").strip()
        if file_group and _SAFE_GROUP_RE.fullmatch(file_group):
            for sub_dir in ("script", "neuconn_app/utils", "atlases"):
                try:
                    conn.execute(
                        f"chgrp -R {shlex.quote(file_group)} {shlex.quote(hpc_cfg.remote_base + '/' + sub_dir)} 2>/dev/null || true; "
                        f"chmod -R g+rwX {shlex.quote(hpc_cfg.remote_base + '/' + sub_dir)} 2>/dev/null || true",
                        timeout=30,
                    )
                except Exception:
                    pass
    finally:
        try:
            conn.disconnect()
        except Exception:
            pass
    return results


def _upload_xcpd_subjects_to_hpc(
    subjects: list[str], pipeline: str, bids_root: str, config: dict
) -> list[UploadResult]:
    hpc_cfg = HPCConfig.from_config(config)
    root = Path(bids_root)
    results: list[UploadResult] = []
    ssh_opts = f"ssh -p {hpc_cfg.port} -o StrictHostKeyChecking=no -o ServerAliveInterval=60 -o ServerAliveCountMax=10"
    remote_dir_base = f"{hpc_cfg.remote_base}/derivatives/preprocessing/xcpd/{pipeline}"
    remote_xcpd = f"{hpc_cfg.user}@{hpc_cfg.host}:{remote_dir_base}"
    conn = HPCConnection(hpc_cfg)
    try:
        conn.connect()
        for sub in subjects:
            local_xcpd = root / "derivatives" / "preprocessing" / "xcpd" / pipeline / sub
            if not local_xcpd.exists():
                results.append(UploadResult(sub, "error", f"Local dir not found: {local_xcpd}"))
                continue
            try:
                conn.mkdir_p(f"{remote_dir_base}/{sub}")
            except Exception as exc:
                results.append(UploadResult(sub, "error", f"mkdir failed: {exc}"))
                continue
            cmd = ["rsync", "-avz", "-s", "-e", ssh_opts, f"{local_xcpd}/", f"{remote_xcpd}/{sub}/"]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
                results.append(
                    UploadResult(sub, "ok", f"→ {remote_xcpd}/{sub}/")
                    if proc.returncode == 0
                    else UploadResult(sub, "error", (proc.stderr or proc.stdout).strip()[:300])
                )
            except Exception as exc:
                results.append(UploadResult(sub, "error", str(exc)))
    finally:
        try:
            conn.disconnect()
        except Exception:
            pass
    return results


def _scan_hpc_network_results(config: dict, pipeline: str, bids_root: Path) -> dict:
    hpc_cfg = HPCConfig.from_config(config)
    conn = HPCConnection(hpc_cfg)
    conn.connect()
    try:
        remote_dir = f"{hpc_cfg.remote_base}/derivatives/connectivity/{pipeline}"
        cmd = f"find {shlex.quote(remote_dir)} -path '*/network/atlas-*/*' -name '*_relmat*.tsv' -type f 2>/dev/null"
        stdout, _, _ = conn.execute(cmd, timeout=120)
    finally:
        conn.disconnect()

    results: dict[str, dict[str, list]] = {}
    remote_root = Path(remote_dir)
    for line in stdout.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rel_parts = Path(line).relative_to(remote_root).parts
        except ValueError:
            continue
        if len(rel_parts) < 5 or rel_parts[2] != "network":
            continue
        sub_id, ses_id, atlas_dir = rel_parts[0], rel_parts[1], rel_parts[3]
        if not sub_id.startswith("sub-") or not ses_id.startswith("ses-") or not _ATLAS_DIR_RE.fullmatch(atlas_dir):
            continue
        entry = results.setdefault(atlas_dir, {"remote_sessions": set(), "local_missing": set()})
        entry["remote_sessions"].add((sub_id, ses_id))
        local_dir = bids_root / "derivatives" / "connectivity" / pipeline / sub_id / ses_id / "network" / atlas_dir
        if not list(local_dir.glob("*_relmat*.tsv")):
            entry["local_missing"].add((sub_id, ses_id))
    return {
        k: {"remote_sessions": sorted(v["remote_sessions"]), "local_missing": sorted(v["local_missing"])}
        for k, v in results.items()
    }


def _download_network_scan_atlas(config: dict, pipeline: str, atlas_dir: str, bids_root: Path) -> None:
    atlas_dir = _validate_atlas_dir(atlas_dir)
    hpc_cfg = HPCConfig.from_config(config)
    local_dest = bids_root / "derivatives" / "connectivity" / pipeline
    local_dest.mkdir(parents=True, exist_ok=True)
    remote_src = f"{hpc_cfg.user}@{hpc_cfg.host}:{hpc_cfg.remote_base}/derivatives/connectivity/{pipeline}/"
    ssh_opts = f"ssh -p {hpc_cfg.port} -o StrictHostKeyChecking=no -o BatchMode=yes"
    cmd = [
        "rsync", "-az", "--progress", "-s", "-e", ssh_opts,
        "--include=sub-*/", "--include=sub-*/ses-*/", "--include=sub-*/ses-*/network/",
        f"--include=sub-*/ses-*/network/{atlas_dir}/",
        f"--include=sub-*/ses-*/network/{atlas_dir}/**",
        "--exclude=*", remote_src, str(local_dest) + "/",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    if res.returncode != 0:
        raise RuntimeError(f"rsync failed: {res.stderr[:500]}")


def _download_all_network_scan(config: dict, pipeline: str, atlas_dirs: list[str], bids_root: Path) -> None:
    for ad in atlas_dirs:
        _download_network_scan_atlas(config, pipeline, ad, bids_root)


def _cleanup_hpc_network_atlases(config: dict, pipeline: str, atlas_dirs: list[str]) -> int:
    if not atlas_dirs:
        return 0
    safe_dirs = [_validate_atlas_dir(a) for a in atlas_dirs]
    hpc_cfg = HPCConfig.from_config(config)
    conn = HPCConnection(hpc_cfg)
    conn.connect()
    try:
        remote_base = f"{hpc_cfg.remote_base}/derivatives/connectivity/{pipeline}"
        names = " -o ".join(f"-name {shlex.quote(a)}" for a in safe_dirs)
        cmd = (
            f"find {shlex.quote(remote_base)} -mindepth 4 -maxdepth 4 "
            f"-path '*/network/atlas-*' -type d \\( {names} \\) "
            f"-print0 | xargs -0 -r rm -rf --"
        )
        _, stderr, rc = conn.execute(cmd, timeout=300)
        if rc != 0:
            raise RuntimeError(f"cleanup failed: {stderr[:300]}")
    finally:
        conn.disconnect()
    return len(safe_dirs)


def render() -> None:
    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.analysis"))

    st.title("📤 Submit Network Connectivity")

    config = _get_config()
    bids_root_value = (
        config.get("project_root")
        or config.get("paths", {}).get("project_root")
        or config.get("paths", {}).get("bids_root")
        or config.get("paths", {}).get("bids_dir")
    )
    bids_root = (
        Path(bids_root_value).expanduser()
        if bids_root_value and "${" not in str(bids_root_value)
        else Path(__file__).resolve().parents[2]
    )

    tab_submit, tab_monitor, tab_download = st.tabs(["⚙️ Submit", "📡 Monitor", "⬇️ Download"])

    # ====================================================================== #
    # TAB 1: SUBMIT                                                          #
    # ====================================================================== #
    with tab_submit:
        st.session_state.setdefault(f"{STATE_PREFIX}pipeline", "fc")
        st.session_state.setdefault(f"{STATE_PREFIX}subjects", [])
        st.session_state.setdefault(f"{STATE_PREFIX}sessions", [])
        st.session_state.setdefault(f"{STATE_PREFIX}atlases", [])
        st.session_state.setdefault(f"{STATE_PREFIX}measures", ALL_MEASURES)
        st.session_state.setdefault(f"{STATE_PREFIX}out_root", "derivatives/connectivity")
        st.session_state.setdefault(f"{STATE_PREFIX}last_command", "")

        pipeline = st.selectbox(
            "Pipeline",
            KNOWN_PIPELINES,
            index=KNOWN_PIPELINES.index(st.session_state.get(f"{STATE_PREFIX}pipeline", "fc")),
            key=f"{STATE_PREFIX}pipeline_widget",
            help=ui_help.resolve_tooltip("control.select_subject_session"),
        )
        st.session_state[f"{STATE_PREFIX}pipeline"] = pipeline

        with st.spinner("Discovering subjects…"):
            sub_ses = _discover_subjects_sessions(str(bids_root), pipeline)
        all_subjects = list(sub_ses.keys())
        all_sessions = sorted({s for slist in sub_ses.values() for s in slist})

        _valid_default_subjects = [
            s for s in (st.session_state.get(f"{STATE_PREFIX}subjects") or [])
            if s in all_subjects
        ] or all_subjects
        sel_subjects = st.multiselect(
            "Subjects (default: all)",
            options=all_subjects,
            default=_valid_default_subjects,
            key=f"{STATE_PREFIX}subj_widget",
            help=ui_help.resolve_tooltip("control.filter_list"),
        )
        st.session_state[f"{STATE_PREFIX}subjects"] = sel_subjects

        _valid_default_sessions = [
            s for s in (st.session_state.get(f"{STATE_PREFIX}sessions") or [])
            if s in all_sessions
        ] or all_sessions
        sel_sessions = st.multiselect(
            "Sessions (default: all)",
            options=all_sessions,
            default=_valid_default_sessions,
            key=f"{STATE_PREFIX}ses_widget",
            help=ui_help.resolve_tooltip("control.filter_list"),
        )
        st.session_state[f"{STATE_PREFIX}sessions"] = sel_sessions

        with st.spinner("Discovering atlases…"):
            available_atlases = _discover_atlases(str(bids_root), pipeline)

        if available_atlases:
            _valid_default_atlases = [
                a for a in (st.session_state.get(f"{STATE_PREFIX}atlases") or [])
                if a in available_atlases
            ] or available_atlases
            sel_atlases = st.multiselect(
                "Atlases (default: all discovered)",
                options=available_atlases,
                default=_valid_default_atlases,
                key=f"{STATE_PREFIX}atlas_widget",
                help=ui_help.resolve_tooltip("control.filter_list"),
            )
        else:
            st.warning(
                "No XCP-D atlas outputs were found for this pipeline, so no atlas is "
                "listed. Nothing is pre-selected: enter the atlas IDs to use, or run "
                "XCP-D first."
            )
            manual_atlases = st.text_input(
                "Atlases (no XCP-D outputs found on disk, enter manually, comma-separated)",
                value=",".join(st.session_state.get(f"{STATE_PREFIX}atlases") or []),
                key=f"{STATE_PREFIX}atlas_manual",
                help=ui_help.resolve_tooltip("control.enter_pattern"),
            )
            sel_atlases = [a.strip() for a in manual_atlases.split(",") if a.strip()]
        st.session_state[f"{STATE_PREFIX}atlases"] = sel_atlases

        sel_measures = st.multiselect(
            "Measures",
            options=ALL_MEASURES,
            default=st.session_state.get(f"{STATE_PREFIX}measures") or ALL_MEASURES,
            key=f"{STATE_PREFIX}measures_widget",
            help=ui_help.resolve_tooltip("control.filter_list"),
        )
        st.session_state[f"{STATE_PREFIX}measures"] = sel_measures

        out_root = st.text_input(
            "Output root",
            value=st.session_state.get(f"{STATE_PREFIX}out_root", "derivatives/connectivity"),
            key=f"{STATE_PREFIX}out_root_widget",
            help=ui_help.resolve_tooltip("control.enter_path"),
        )
        st.session_state[f"{STATE_PREFIX}out_root"] = out_root

        st.markdown("---")
        with st.expander("🧭 How to choose a network atlas & execution target", expanded=False):
            st.markdown(
                """
- **Separate matrices per atlas**: selecting multiple atlases runs **independent** $N \\times N$ matrices for each atlas — it does **not** concatenate two atlases together. To study cortex + subcortex + cerebellum in one unified graph, pick a pre-combined whole-brain atlas (`4S256Parcels`, `4S456Parcels`, `LongevitySchaefer400TianCer`, `Shen268`, or `DiFuMo19`).
- **Statistical implications ($N(N-1)/2$ edges)**:
  - `DiFuMo19` (171 edges) / `HMAT` (66 edges) → lowest multiple-comparison burden for BH-FDR, coarser anatomy.
  - `BN_Atlas_246` (30,135), `4S256Parcels` (32,640), `Shen268` (35,778) → balanced whole-brain/motor coverage; NBS often has more power than edgewise BH-FDR for distributed effects.
  - `LongevitySchaefer400TianCer` (97,461) / `4S456Parcels` (103,740) → highest spatial detail, strictest BH-FDR penalty.
- **Local vs. HPC**:
  - **Local**: fast (~15–20 s total) for XCP-D pre-extracted TSV atlases (`4S256Parcels`, `4S456Parcels`, `Glasser`, `Gordon`, `Tian`) with Pearson/Spearman.
  - **HPC (`shared_cpu` SLURM array)**: recommended for 4D-BOLD volumetric atlases (`Shen268`, `LongevitySchaefer400TianCer`, `BN_Atlas_246`, `HMAT`, `DiFuMo19`) and multi-measure spectral sweeps (~4–5 min vs. ~80 min serially).
                """
            )
        st.subheader("⚙️ Execution target")
        run_target = st.radio(
            "Run on",
            ["HPC (SLURM batch)", "Local (serial, this workstation)"],
            horizontal=True,
            key=f"{STATE_PREFIX}run_target_widget",
            help=ui_help.resolve_tooltip("control.select_view"),
        )
        is_local = run_target.startswith("Local")
        st.session_state[f"{STATE_PREFIX}run_target"] = "local" if is_local else "hpc"

        manager = ConnectivityWorkflowManager(config)
        hpc_cfg_cur = HPCConfig.from_config(config)
        remote_bids_root = hpc_cfg_cur.remote_base if not is_local else str(bids_root)
        state_dir = (Path(bids_root) / ".neuconn") if bids_root else Path.home() / ".neuconn"
        runner = LocalConnectivityRunner(state_dir)
        atlases_for_scope = sel_atlases or available_atlases
        subjects_for_scope = sel_subjects or all_subjects

        def _build_cmd(dry_run: bool = False) -> str:
            preview_subs = subjects_for_scope[:1] if subjects_for_scope else ["sub-901"]
            if is_local:
                items = LocalConnectivityRunner.plan_network(
                    subjects_sessions={preview_subs[0]: (sel_sessions or all_sessions)[:1] or ["ses-01"]},
                    atlases=atlases_for_scope,
                    measures=sel_measures or ALL_MEASURES,
                    bids_root=str(bids_root),
                    out_root=out_root,
                    pipeline=pipeline,
                )
                return " ".join(shlex.quote(c) for c in LocalConnectivityRunner.build_network_command(items[0]))
            if not remote_bids_root:
                raise ValueError("hpc.remote_paths.base is not configured; cannot build an HPC command.")
            opts: dict[str, Any] = {
                "pipeline": pipeline,
                "measures": ",".join(sel_measures or ALL_MEASURES),
                "atlases": atlases_for_scope,
                "bids_root": remote_bids_root,
                "out_root": out_root,
                "log_dir": f"{remote_bids_root}/logs",
                "partition": hpc_cfg_cur.partition or "shared_cpu",
                "account": hpc_cfg_cur.account,
                "conda_env": hpc_cfg_cur.conda_env,
                "dry_run": dry_run,
            }
            return manager.build_subject_level_command("network_connectivity", opts, preview_subs)

        if st.button("🔍 Build command preview", key=f"{STATE_PREFIX}preview_btn", help=ui_help.resolve_tooltip("control.preview")):
            try:
                cmd = _build_cmd(dry_run=True)
                st.session_state[f"{STATE_PREFIX}last_command"] = cmd
            except Exception as exc:
                st.error(f"Command build failed: {exc}")

        if st.session_state.get(f"{STATE_PREFIX}last_command"):
            st.code(st.session_state[f"{STATE_PREFIX}last_command"], language="bash")

        n_sub = len(subjects_for_scope)
        n_ses = len(sel_sessions or all_sessions)
        n_atlases = len(atlases_for_scope)
        n_measures = len(sel_measures or ALL_MEASURES)
        total_jobs = n_sub * n_ses * n_atlases * n_measures
        st.info(
            f"**Preflight:** {n_sub} subjects × {n_ses} sessions × "
            f"{n_atlases} atlases × {n_measures} measures = **{total_jobs} jobs**"
        )
        if total_jobs > 500:
            st.warning("⚠️ Large submission (>500 jobs). Consider narrowing scope.")

        # --- Pre-flight checks ---
        st.markdown("---")
        st.subheader("🔍 Pre-flight Checks")
        manifest = _effective_static_manifest(str(bids_root), atlases_for_scope)
        static_names = {nm for nm, _, _ in manifest}
        pf_key = f"{STATE_PREFIX}preflight_results"
        pf_sig = (
            pipeline,
            is_local,
            tuple(sorted(atlases_for_scope)),
            tuple(sorted(subjects_for_scope)),
            hpc_cfg_cur.remote_base if not is_local else str(bids_root),
        )
        if st.session_state.get(f"{STATE_PREFIX}preflight_sig") != pf_sig:
            st.session_state[pf_key] = None
            st.session_state[f"{STATE_PREFIX}preflight_sig"] = pf_sig

        if st.button("Run pre-flight checks", key=f"{STATE_PREFIX}preflight_btn", help=ui_help.resolve_tooltip("control.validate_inputs")):
            with st.spinner("Running checks…"):
                raw = _run_local_preflight(str(bids_root), pipeline, subjects_for_scope, atlases_for_scope)
                missing_xcpd: list[str] = []
                if not is_local:
                    hpc_res, missing_xcpd = _run_hpc_preflight(
                        str(bids_root), pipeline, subjects_for_scope, atlases_for_scope, config
                    )
                    raw += hpc_res
                st.session_state[pf_key] = [r._asdict() for r in raw]
                st.session_state[f"{STATE_PREFIX}hpc_missing_xcpd"] = missing_xcpd

        cached_pf = st.session_state.get(pf_key)
        preflight_ok = is_local
        if cached_pf is None:
            st.caption("Click **Run pre-flight checks** before submitting to HPC.")
        else:
            n_fail = sum(1 for r in cached_pf if r["status"] == "fail")
            for r in cached_pf:
                st.markdown(f"{_PREFLIGHT_ICON.get(r['status'], '❓')} **{r['name']}** — {r['detail']}")
            preflight_ok = (n_fail == 0)
            if not is_local:
                has_static_fail = any(r["status"] == "fail" and r["name"] in static_names for r in cached_pf)
                with st.expander("📤 Sync static files & atlases to HPC", expanded=has_static_fail):
                    st.caption(ui_help.inline_guidance("side_effect.upload_to_hpc"))
                    if st.button(
                        "Upload static files to HPC",
                        key=f"{STATE_PREFIX}upload_static_btn",
                        type="primary" if has_static_fail else "secondary",
                        help=ui_help.resolve_tooltip("side_effect.upload_to_hpc"),
                    ):
                        with st.spinner("Uploading static files and atlases to HPC…"):
                            up_res = _upload_static_files_to_hpc(str(bids_root), atlases_for_scope, config)
                        for r in up_res:
                            if r.status == "ok":
                                st.success(f"✅ {r.name}")
                            else:
                                st.error(f"❌ {r.name}: {r.detail}")
                        if all(r.status == "ok" for r in up_res):
                            st.session_state[pf_key] = None
                            st.rerun()

                missing_xcpd = st.session_state.get(f"{STATE_PREFIX}hpc_missing_xcpd", [])
                if missing_xcpd:
                    with st.expander(f"📤 Missing XCP-D data on HPC ({len(missing_xcpd)} subjects)", expanded=True):
                        st.caption(ui_help.inline_guidance("side_effect.upload_to_hpc"))
                        if st.button(
                            "Upload missing XCP-D subjects to HPC",
                            key=f"{STATE_PREFIX}upload_xcpd_btn",
                            type="primary",
                            help=ui_help.resolve_tooltip("side_effect.upload_to_hpc"),
                        ):
                            prog = st.progress(0.0, text="Uploading…")
                            res = _upload_xcpd_subjects_to_hpc(missing_xcpd, pipeline, str(bids_root), config)
                            prog.progress(1.0, text="Done")
                            n_ok = sum(1 for r in res if r.status == "ok")
                            errs = [f"{r.name}: {r.detail}" for r in res if r.status != "ok"]
                            if errs:
                                st.error(f"Uploaded {n_ok}/{len(res)} subject(s). Errors:\n" + "\n".join(errs[:5]))
                            else:
                                st.success(f"✅ Uploaded {n_ok}/{len(res)} subject(s). Re-run pre-flight checks.")
                            st.session_state[pf_key] = None

        # --- Active local run status ---
        active_run_id = st.session_state.get(f"{STATE_PREFIX}local_run_id")
        if active_run_id:
            rs = runner.load_state(active_run_id)
            if rs:
                done = rs.get("completed", 0) + rs.get("failed", 0)
                total = max(rs.get("total", 1), 1)
                st.markdown(f"**Local run `{active_run_id}` — {rs['status']}**")
                st.progress(done / total, text=f"{done}/{total} — current: {rs.get('current') or '—'}")
                if rs["status"] in {"completed", "failed", "cancelled"}:
                    st.success(f"Run finished: completed={rs['completed']}, failed={rs['failed']}")

        # --- Dry-run / Submit ---
        col_dry, col_sub = st.columns(2)
        with col_dry:
            if st.button("🏃 Dry-run", key=f"{STATE_PREFIX}dryrun_btn", help=ui_help.resolve_tooltip("control.preview")):
                if not atlases_for_scope:
                    st.error("No atlases selected.")
                else:
                    try:
                        cmd = _build_cmd(dry_run=True)
                        st.session_state[f"{STATE_PREFIX}last_command"] = cmd
                        st.success("Dry-run command built (not submitted).")
                        st.code(cmd, language="bash")
                    except Exception as exc:
                        st.error(f"Dry-run failed: {exc}")

        with col_sub:
            if is_local:
                st.caption(ui_help.inline_guidance("side_effect.run_local_analysis"))
                clicked_local = st.button(
                    "Start local network run",
                    key=f"{STATE_PREFIX}run_local_btn",
                    type="primary",
                    help=ui_help.resolve_tooltip("side_effect.run_local_analysis"),
                )
                clicked_hpc = False
            else:
                st.caption(ui_help.inline_guidance("side_effect.submit_hpc_job"))
                clicked_hpc = st.button(
                    "🚀 Submit",
                    key=f"{STATE_PREFIX}submit_btn",
                    type="primary",
                    help=ui_help.resolve_tooltip("side_effect.submit_hpc_job"),
                )
                clicked_local = False

            if clicked_local:
                if not atlases_for_scope:
                    st.error("No atlases selected.")
                else:
                    subjects_sessions = {
                        s: [ss for ss in (sub_ses.get(s, []) or []) if not sel_sessions or ss in sel_sessions]
                        for s in subjects_for_scope
                    }
                    subjects_sessions = {k: v for k, v in subjects_sessions.items() if v}
                    items = LocalConnectivityRunner.plan_network(
                        subjects_sessions=subjects_sessions,
                        atlases=atlases_for_scope,
                        measures=sel_measures or ALL_MEASURES,
                        bids_root=str(bids_root),
                        out_root=out_root,
                        pipeline=pipeline,
                    )
                    if not items:
                        st.error("No subjects/sessions selected.")
                    else:
                        run_id = runner.start_run("network_connectivity", items)
                        st.session_state[f"{STATE_PREFIX}local_run_id"] = run_id
                        st.success(f"Local run started: `{run_id}` ({len(items)} subject-sessions)")
                        log_box = st.empty()
                        progress_bar = st.progress(0.0, text="Starting…")
                        log_lines: list[str] = []

                        def _on_log(msg: str) -> None:
                            log_lines.append(msg)
                            log_box.code("\n".join(log_lines[-20:]))

                        def _on_progress(done: int, total: int, label: str) -> None:
                            progress_bar.progress(min(done / max(total, 1), 1.0), text=f"{done}/{total} — {label}")

                        final = runner.run_all(run_id, log_callback=_on_log, progress_callback=_on_progress)
                        if final.get("status") == "completed":
                            st.success(f"✅ Completed: {final['completed']}/{final['total']} ({final.get('failed', 0)} failed)")
                        else:
                            failed_items = [
                                f"{it.get('subject')}/{it.get('session')}: {(it.get('error') or '')[:160]}"
                                for it in (final.get("items") or [])
                                if it.get("status") == "failed"
                            ]
                            detail = ("\n" + "\n".join(failed_items[:5])) if failed_items else ""
                            st.error(f"⚠️ Run finished with errors: completed={final.get('completed')}, failed={final.get('failed')}{detail}")
            elif clicked_hpc:
                if not atlases_for_scope:
                    st.error("No atlases selected.")
                elif not preflight_ok:
                    st.error("⚠️ Run **Pre-flight checks** and resolve failures before submitting to HPC.")
                else:
                    try:
                        opts = {
                            "pipeline": pipeline,
                            "measures": ",".join(sel_measures or ALL_MEASURES),
                            "atlases": atlases_for_scope,
                            "bids_root": remote_bids_root,
                            "out_root": out_root,
                            "log_dir": f"{remote_bids_root}/logs",
                            "partition": hpc_cfg_cur.partition or "shared_cpu",
                            "account": hpc_cfg_cur.account,
                            "conda_env": hpc_cfg_cur.conda_env,
                        }
                        sub_obj = manager.submit(
                            "network_connectivity", opts, subjects_for_scope, dry_run=False, execution_mode="hpc"
                        )
                        job_id = sub_obj.job_id if sub_obj else "unknown"
                        if sub_obj and sub_obj.status == "failed":
                            st.error(f"❌ HPC submission failed: {sub_obj.notes or 'unknown error'}")
                        else:
                            st.success(f"✅ Submitted! Job ID: **{job_id}**")
                            st.session_state[f"{STATE_PREFIX}last_hpc_job_id"] = job_id
                    except Exception as exc:
                        st.error(f"Submission failed: {exc}")

        if not is_local and st.session_state.get(f"{STATE_PREFIX}last_hpc_job_id"):
            _last_jid = st.session_state[f"{STATE_PREFIX}last_hpc_job_id"]
            if st.button("📡 Track on HPC monitor", key=f"{STATE_PREFIX}track_btn", help=ui_help.resolve_tooltip("control.track_job")):
                st.session_state["hpc_monitor_job_id"] = _last_jid
                st.info(f"Tracking job `{_last_jid}` — open the **📡 Monitor** tab to refresh status.")

    # ====================================================================== #
    # TAB 2: MONITOR                                                         #
    # ====================================================================== #
    with tab_monitor:
        manager_mon = ConnectivityWorkflowManager(config)
        all_subs = [s for s in manager_mon.list_submissions() if s.analysis_type == "network_connectivity"]
        col_ref, col_flt = st.columns([1, 3])
        with col_ref:
            if st.button("🔄 Refresh All", key=f"{STATE_PREFIX}mon_refresh_all", help=ui_help.resolve_tooltip("control.refresh")):
                for sub in all_subs:
                    if sub.status not in {"completed", "failed", "cancelled"}:
                        try:
                            manager_mon.refresh_status(sub.submission_id)
                        except Exception:
                            pass
                st.rerun()
        with col_flt:
            flt_val = st.selectbox(
                "Filter by status",
                ["All", "Pending", "Running", "Completed", "Failed"],
                key=f"{STATE_PREFIX}mon_filter",
                help=ui_help.resolve_tooltip("control.filter_list"),
            )
        flt_map = {"Pending": "submitted", "Running": "running", "Completed": "completed", "Failed": "failed"}
        filtered = all_subs if flt_val == "All" else [s for s in all_subs if s.status == flt_map.get(flt_val, "")]
        if not filtered:
            st.info("No network connectivity HPC submissions match this filter.")
        for sub in sorted(filtered, key=lambda s: s.submitted_at, reverse=True):
            with st.container(border=True):
                c1, c2 = st.columns([3, 1])
                with c1:
                    st.markdown(f"**Job ID:** `{sub.job_id or '—'}` &nbsp; {_STATUS_BADGE.get(sub.status, sub.status)}")
                    atl_opt = sub.options.get("atlases", [])
                    st.caption(
                        f"Submitted: {sub.submitted_at} | Pipeline: `{sub.options.get('pipeline', '—')}` | "
                        f"Atlases: {', '.join(str(a) for a in atl_opt[:4]) or '—'} | Subjects: {len(sub.subjects)}"
                    )
                with c2:
                    if st.button("🔁 Refresh", key=f"{STATE_PREFIX}mon_ref_{sub.submission_id}", help=ui_help.resolve_tooltip("control.refresh")):
                        try:
                            manager_mon.refresh_status(sub.submission_id)
                        except Exception as exc:
                            st.error(f"Refresh failed: {exc}")
                        st.rerun()
                    if sub.status in {"submitted", "running"}:
                        st.caption(ui_help.inline_guidance("destructive.cancel_job"))
                        if st.button("🚫 Cancel", key=f"{STATE_PREFIX}mon_cancel_{sub.submission_id}", help=ui_help.resolve_tooltip("destructive.cancel_job")):
                            try:
                                ok_cancel = manager_mon.cancel(sub.submission_id)
                            except Exception as exc:
                                st.error(f"Cancel failed: {exc}")
                            else:
                                if ok_cancel:
                                    st.rerun()
                                else:
                                    st.error(f"Cancel failed for job `{sub.job_id}` (scancel returned non-zero).")

    # ====================================================================== #
    # TAB 3: DOWNLOAD & RECOVERY                                             #
    # ====================================================================== #
    with tab_download:
        manager_dl = ConnectivityWorkflowManager(config)
        completed = [
            s for s in manager_dl.list_submissions()
            if s.analysis_type == "network_connectivity" and s.execution_mode == "hpc" and s.status == "completed"
        ]
        if not completed:
            st.info("No completed HPC network jobs to download.")
        for sub in sorted(completed, key=lambda s: s.submitted_at, reverse=True):
            with st.container(border=True):
                pl = sub.options.get("pipeline", "fc")
                atls = sub.options.get("atlases", [])
                st.markdown(f"**Job ID:** `{sub.job_id or '—'}` ✅ Completed")
                st.caption(f"Pipeline: `{pl}` | Atlases: {', '.join(str(a) for a in atls)} | Subjects: {len(sub.subjects)}")
                try:
                    hpc_cfg_dl = HPCConfig.from_config(config)
                    with st.expander("📋 Rsync command preview"):
                        st.code(build_network_download_command(pl, atls, sub.subjects[:5], hpc_cfg_dl, bids_root), language="bash")
                except Exception:
                    hpc_cfg_dl = None
                st.caption(ui_help.inline_guidance("side_effect.download_from_hpc"))
                if st.button("⬇️ Download Results from HPC", key=f"{STATE_PREFIX}get_{sub.submission_id}", help=ui_help.resolve_tooltip("side_effect.download_from_hpc")):
                    cfg_use = hpc_cfg_dl or HPCConfig.from_config(config)
                    bar = st.progress(0.0, text="Starting download…")
                    status_el = st.empty()
                    res = download_network_results(
                        submission_id=sub.submission_id,
                        pipeline=pl,
                        atlases=atls,
                        subjects=sub.subjects,
                        hpc_config=cfg_use,
                        local_bids_root=bids_root,
                        progress_callback=lambda lbl, msg, frac: (bar.progress(min(frac, 1.0), text=f"{lbl}: {msg}"), status_el.text(msg)),
                    )
                    ok = sum(1 for v in res.values() if v)
                    fail = len(res) - ok
                    if fail == 0:
                        st.success(f"✅ Downloaded {ok}/{len(res)} subject(s).")
                    else:
                        st.error(f"⚠️ {fail} subject(s) failed ({ok} succeeded).")

        st.divider()
        with st.expander("🔍 Scan HPC for undownloaded network results", expanded=not bool(completed)):
            scan_pl = st.selectbox(
                "Pipeline to scan",
                KNOWN_PIPELINES,
                key=f"{STATE_PREFIX}scan_pipeline",
                help=ui_help.resolve_tooltip("control.select_subject_session"),
            )
            if st.session_state.get(f"{STATE_PREFIX}hpc_scan_pl") not in (None, scan_pl):
                st.session_state.pop(f"{STATE_PREFIX}hpc_scan", None)
                st.session_state.pop(f"{STATE_PREFIX}hpc_scan_pl", None)
            st.caption(ui_help.inline_guidance("side_effect.scan_hpc"))
            if st.button("🔍 Scan HPC", key=f"{STATE_PREFIX}scan_hpc_btn", help=ui_help.resolve_tooltip("side_effect.scan_hpc")):
                with st.spinner("Scanning HPC…"):
                    try:
                        st.session_state[f"{STATE_PREFIX}hpc_scan"] = _scan_hpc_network_results(config, scan_pl, bids_root)
                        st.session_state[f"{STATE_PREFIX}hpc_scan_pl"] = scan_pl
                    except Exception as exc:
                        st.error(f"Scan failed: {exc}")

            scan = st.session_state.get(f"{STATE_PREFIX}hpc_scan") or {}
            scan_active_pl = st.session_state.get(f"{STATE_PREFIX}hpc_scan_pl", scan_pl)
            if scan:
                st.caption(f"Showing remote scan results for pipeline: `{scan_active_pl}`")
                need_dl = [a for a, v in scan.items() if v["local_missing"]]
                ready_clean = [a for a, v in scan.items() if not v["local_missing"]]
                b1, b2 = st.columns(2)
                with b1:
                    st.caption(ui_help.inline_guidance("side_effect.download_from_hpc"))
                    if need_dl and st.button(
                        "⬇️ Download All network atlases",
                        key=f"{STATE_PREFIX}scan_get_all",
                        type="primary",
                        help=ui_help.resolve_tooltip("side_effect.download_from_hpc"),
                    ):
                        try:
                            _download_all_network_scan(config, scan_active_pl, need_dl, bids_root)
                            st.success(f"✅ Downloaded {len(need_dl)} atlas(es).")
                            st.session_state.pop(f"{STATE_PREFIX}hpc_scan", None)
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Bulk download failed: {exc}")
                with b2:
                    if ready_clean:
                        st.caption(ui_help.inline_guidance("gating.confirm_destructive_action"))
                        confirm_rm = st.checkbox(
                            "Confirm remove from HPC",
                            key=f"{STATE_PREFIX}scan_confirm_rm",
                            help=ui_help.resolve_tooltip("gating.confirm_destructive_action"),
                        )
                        st.caption(ui_help.inline_guidance("destructive.remove_remote_files"))
                        if confirm_rm and st.button(
                            "🗑️ Clean All network atlases",
                            key=f"{STATE_PREFIX}scan_rm_all",
                            help=ui_help.resolve_tooltip("destructive.remove_remote_files"),
                        ):
                            try:
                                n_cl = _cleanup_hpc_network_atlases(config, scan_active_pl, ready_clean)
                                st.success(f"✅ Cleaned {n_cl} atlas(es) from HPC.")
                                st.session_state.pop(f"{STATE_PREFIX}hpc_scan", None)
                                st.rerun()
                            except Exception as exc:
                                st.error(f"Cleanup failed: {exc}")

                for adir, info in sorted(scan.items()):
                    n_rem = len(info["remote_sessions"])
                    n_mis = len(info["local_missing"])
                    with st.container(border=True):
                        lc, dc, rc = st.columns([3, 1, 1])
                        with lc:
                            st.markdown(f"**{adir}** — {'✅ All downloaded' if n_mis == 0 else f'⬇️ {n_mis}/{n_rem} pending'}")
                        with dc:
                            st.caption(ui_help.inline_guidance("side_effect.download_from_hpc"))
                            if n_mis > 0 and st.button(
                                "⬇️ Download",
                                key=f"{STATE_PREFIX}scan_get_{adir}",
                                help=ui_help.resolve_tooltip("side_effect.download_from_hpc"),
                            ):
                                try:
                                    _download_network_scan_atlas(config, scan_active_pl, adir, bids_root)
                                    st.success(f"✅ Downloaded {adir}")
                                    st.session_state.pop(f"{STATE_PREFIX}hpc_scan", None)
                                    st.rerun()
                                except Exception as exc:
                                    st.error(f"Download failed: {exc}")
                        with rc:
                            if n_mis == 0:
                                st.caption(ui_help.inline_guidance("gating.confirm_destructive_action"))
                                confirm_one = st.checkbox(
                                    "Confirm remove from HPC",
                                    key=f"{STATE_PREFIX}scan_confirm_rm_{adir}",
                                    help=ui_help.resolve_tooltip("gating.confirm_destructive_action"),
                                )
                                st.caption(ui_help.inline_guidance("destructive.remove_remote_files"))
                                if confirm_one and st.button(
                                    "🗑️ Clean HPC",
                                    key=f"{STATE_PREFIX}scan_rm_{adir}",
                                    help=ui_help.resolve_tooltip("destructive.remove_remote_files"),
                                ):
                                    try:
                                        _cleanup_hpc_network_atlases(config, scan_active_pl, [adir])
                                        st.success(f"✅ Cleaned {adir}")
                                        st.session_state.pop(f"{STATE_PREFIX}hpc_scan", None)
                                        st.rerun()
                                    except Exception as exc:
                                        st.error(f"Cleanup failed: {exc}")


if __name__ == "__main__":
    render()
