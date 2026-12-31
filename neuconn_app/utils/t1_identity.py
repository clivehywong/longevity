"""T1 identity checking for longitudinal sessions.

The primary purpose is a safety gate: a new session's T1w should look like the
same person's existing T1w. The implementation uses FSL FLIRT rigid
registration and a normalized-mutual-information score, and always produces a
visual overlay for human review.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import nibabel as nib
import numpy as np

from .paths import atomic_write_json, sha256_file

DEFAULT_DUPLICATE_THRESHOLD = 1.98


@dataclass
class IdentityPair:
    new_t1: str
    reference_t1: str
    score: Optional[float]
    status: str
    overlay: str = ""
    registered: str = ""
    error: str = ""
    engine: str = "flirt"
    transform: str = ""
    warning: str = ""
    registration_resolution: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "new_t1": self.new_t1,
            "reference_t1": self.reference_t1,
            "score": self.score,
            "status": self.status,
            "overlay": self.overlay,
            "registered": self.registered,
            "error": self.error,
            "engine": self.engine,
            "transform": self.transform,
            "warning": self.warning,
            "registration_resolution": self.registration_resolution,
        }


@dataclass
class IdentityResult:
    status: str  # pass | warn | fail | unavailable | not_applicable
    best_score: Optional[float] = None
    pairs: List[IdentityPair] = field(default_factory=list)
    reason: str = ""
    threshold_pass: float = 1.12
    threshold_warn: float = 1.08
    method: str = "FLIRT 6-DOF normmi + NMI(median mask, 64 bins)"
    code: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "best_score": self.best_score,
            "pairs": [p.to_dict() for p in self.pairs],
            "reason": self.reason,
            "threshold_pass": self.threshold_pass,
            "threshold_warn": self.threshold_warn,
            "method": self.method,
            "code": self.code,
        }


def find_existing_t1(bids_dir: Path, subject: str) -> List[Path]:
    subject_dir = Path(bids_dir) / subject
    if not subject_dir.exists():
        return []
    return sorted(subject_dir.glob("ses-*/anat/*_T1w.nii.gz"))


def _nmi(x: np.ndarray, y: np.ndarray, bins: int = 64) -> float:
    x = np.asarray(x, dtype=np.float64).ravel()
    y = np.asarray(y, dtype=np.float64).ravel()
    if x.size == 0 or y.size == 0:
        return float("nan")
    hx, _ = np.histogram(x, bins=bins)
    hy, _ = np.histogram(y, bins=bins)
    h2, _, _ = np.histogram2d(x, y, bins=bins)
    hx = hx[hx > 0]
    hy = hy[hy > 0]
    h2 = h2[h2 > 0]
    if hx.size == 0 or hy.size == 0 or h2.size == 0:
        return float("nan")
    hx = hx / hx.sum()
    hy = hy / hy.sum()
    h2 = h2 / h2.sum()
    entropy_x = float(-(hx * np.log(hx)).sum())
    entropy_y = float(-(hy * np.log(hy)).sum())
    joint = float(-(h2 * np.log(h2)).sum())
    return (entropy_x + entropy_y) / joint if joint > 0 else float("nan")


def _write_overlay(ref_path: Path, reg_path: Path, output_png: Path) -> Optional[Path]:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        ref = np.asarray(nib.load(str(ref_path)).dataobj, dtype=np.float32)
        reg = np.asarray(nib.load(str(reg_path)).dataobj, dtype=np.float32)
        if ref.shape != reg.shape:
            return None
        x, y, z = ref.shape[:3]
        slices = [
            (ref[x // 2, :, :], reg[x // 2, :, :]),
            (ref[:, y // 2, :], reg[:, y // 2, :]),
            (ref[:, :, z // 2], reg[:, :, z // 2]),
        ]
        fig, axes = plt.subplots(2, 3, figsize=(10, 6))
        for col, (a, b) in enumerate(slices):
            for row, data in enumerate((a, b)):
                ax = axes[row, col]
                lo, hi = np.percentile(data, [2, 98]) if data.size else (0, 1)
                if hi <= lo:
                    hi = lo + 1
                ax.imshow(np.rot90(data), cmap="gray", vmin=lo, vmax=hi)
                ax.axis("off")
                if col == 0:
                    ax.set_ylabel("reference" if row == 0 else "registered", fontsize=10)
        fig.tight_layout(pad=0.5)
        output_png = Path(output_png)
        output_png.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(output_png, dpi=100, bbox_inches="tight", facecolor="black")
        plt.close(fig)
        return output_png
    except Exception:
        return None


def _flirt_path(fsl_dir: str) -> Path:
    return Path(os.path.expanduser(fsl_dir)) / "bin" / "flirt"


def _elastix_registration(
    new_input: Path,
    ref_input: Path,
    reg: Path,
    transform: Path,
    elastix_python: str,
    timeout_seconds: int,
) -> None:
    executable = shutil.which(str(elastix_python or "").strip())
    if not executable:
        raise RuntimeError("Configured ITK-Elastix Python interpreter is not available.")
    script = Path(__file__).resolve().parents[1] / "scripts" / "elastix_rigid.py"
    reg.unlink(missing_ok=True)
    transform.unlink(missing_ok=True)
    command = [
        executable,
        str(script),
        "register",
        "--reference", str(ref_input),
        "--moving", str(new_input),
        "--out", str(reg),
        "--transform", str(transform),
        "--seed", "42",
    ]
    proc = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )
    if proc.returncode != 0 or not reg.exists() or not transform.exists():
        detail = (proc.stderr or proc.stdout or "Elastix registration failed")[-2000:]
        raise RuntimeError(detail)


def compare_t1(
    new_t1: Path,
    reference_t1: Path,
    work_dir: Path,
    fsl_dir: str,
    timeout_seconds: int = 300,
    bins: int = 64,
    mask_percentile: float = 50.0,
    downsample_mm: float = 2.0,
    registration_engine: str = "flirt",
    elastix_python: str = "",
) -> IdentityPair:
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    pair_id = hashlib.sha256(
        f"{sha256_file(new_t1)}:{sha256_file(reference_t1)}:{bins}:"
        f"{mask_percentile}:{downsample_mm}:{registration_engine}".encode()
    ).hexdigest()[:16]
    mat = work_dir / f"{pair_id}.mat"
    reg = work_dir / f"{pair_id}_reg.nii.gz"
    overlay = work_dir / f"{pair_id}_overlay.png"
    new_work = work_dir / f"{pair_id}_new.nii.gz"
    ref_work = work_dir / f"{pair_id}_ref.nii.gz"
    requested_engine = str(registration_engine or "flirt").strip().lower()
    if requested_engine not in {"flirt", "elastix"}:
        return IdentityPair(
            new_t1=str(new_t1),
            reference_t1=str(reference_t1),
            score=None,
            status="unavailable",
            error=f"Unsupported registration engine: {registration_engine}",
        )
    try:
        downsample_value = float(downsample_mm or 0.0)
    except (TypeError, ValueError):
        return IdentityPair(
            new_t1=str(new_t1),
            reference_t1=str(reference_t1),
            score=None,
            status="unavailable",
            error=f"Invalid downsample_mm: {downsample_mm}",
        )
    if downsample_value < 0:
        return IdentityPair(
            new_t1=str(new_t1),
            reference_t1=str(reference_t1),
            score=None,
            status="unavailable",
            error="downsample_mm must be zero (full resolution) or positive.",
        )
    full_resolution = downsample_value == 0
    flirt = _flirt_path(fsl_dir)
    if (requested_engine == "flirt" or not full_resolution) and not flirt.exists():
        return IdentityPair(
            new_t1=str(new_t1),
            reference_t1=str(reference_t1),
            score=None,
            status="unavailable",
            error=f"FLIRT not found: {flirt}",
        )

    new_input, ref_input = Path(new_t1), Path(reference_t1)
    if not full_resolution:
        # FLIRT is used only for isotropic resampling in this optional stage.
        try:
            for source, target in ((new_t1, new_work), (reference_t1, ref_work)):
                subprocess.run(
                    [
                        str(flirt),
                        "-in", str(source),
                        "-ref", str(source),
                        "-applyisoxfm", str(downsample_value),
                        "-out", str(target),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=max(60, min(timeout_seconds, 180)),
                    check=True,
                )
            new_input, ref_input = new_work, ref_work
        except Exception:
            new_input, ref_input = Path(new_t1), Path(reference_t1)

    engine = "flirt"
    transform = mat
    warning = ""
    if requested_engine == "elastix":
        elastix_transform = work_dir / f"{pair_id}_elastix_transform.txt"
        try:
            _elastix_registration(
                new_input,
                ref_input,
                reg,
                elastix_transform,
                elastix_python,
                timeout_seconds,
            )
            engine = "elastix"
            transform = elastix_transform
        except Exception as exc:
            warning = f"Elastix failed; used FLIRT fallback: {exc}"

    if engine == "flirt":
        if not flirt.exists():
            return IdentityPair(
                new_t1=str(new_t1),
                reference_t1=str(reference_t1),
                score=None,
                status="unavailable",
                error=f"{warning} FLIRT is unavailable: {flirt}".strip(),
                engine=requested_engine,
            )
        mat.unlink(missing_ok=True)
        reg.unlink(missing_ok=True)
        command = [
            str(flirt),
            "-in", str(new_input),
            "-ref", str(ref_input),
            "-omat", str(mat),
            "-out", str(reg),
            "-dof", "6",
            "-cost", "normmi",
            "-searchrx", "-30", "30",
            "-searchry", "-30", "30",
            "-searchrz", "-30", "30",
        ]
        try:
            proc = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return IdentityPair(
                new_t1=str(new_t1),
                reference_t1=str(reference_t1),
                score=None,
                status="unavailable",
                error=f"{warning} FLIRT timed out after {timeout_seconds}s".strip(),
                engine=requested_engine,
            )
        if proc.returncode != 0 or not reg.exists():
            return IdentityPair(
                new_t1=str(new_t1),
                reference_t1=str(reference_t1),
                score=None,
                status="unavailable",
                error=(
                    f"{warning} "
                    f"{(proc.stderr or proc.stdout or 'FLIRT failed')[-2000:]}"
                ).strip(),
                engine=requested_engine,
            )

    try:
        ref_data = np.asarray(nib.load(str(ref_input)).dataobj, dtype=np.float32)
        reg_data = np.asarray(nib.load(str(reg)).dataobj, dtype=np.float32)
        mask = ref_data > np.percentile(ref_data, mask_percentile)
        valid = mask & np.isfinite(ref_data) & np.isfinite(reg_data)
        score = _nmi(ref_data[valid], reg_data[valid], bins=bins)
    except Exception as exc:
        return IdentityPair(
            new_t1=str(new_t1),
            reference_t1=str(reference_t1),
            score=None,
            status="unavailable",
            error=f"NMI computation failed: {exc}",
        )

    overlay_path = _write_overlay(Path(ref_input), reg, overlay)
    return IdentityPair(
        new_t1=str(new_t1),
        reference_t1=str(reference_t1),
        score=float(score) if np.isfinite(score) else None,
        status="computed",
        overlay=str(overlay_path) if overlay_path else "",
        registered=str(reg),
        engine=engine,
        transform=str(transform),
        warning=warning,
        registration_resolution=("full" if full_resolution else f"{downsample_value:g}mm"),
    )


def _session_from_reference(path: Path) -> str:
    """Return the session label of a T1w reference, when it can be determined."""

    match = re.search(r"_ses-([A-Za-z0-9]+)_", Path(path).name)
    if match:
        return f"ses-{match.group(1)}"
    for parent in Path(path).parents:
        job_json = parent / "job.json"
        if job_json.exists():
            try:
                job = json.loads(job_json.read_text(encoding="utf-8"))
            except Exception:
                return ""
            return str(job.get("session") or "")
    return ""


def evaluate_identity(
    candidate_t1s: List[Path],
    bids_dir: Path,
    subject: str,
    work_dir: Path,
    fsl_dir: str,
    threshold_pass: float = 1.12,
    threshold_warn: float = 1.08,
    timeout_seconds: int = 300,
    max_pairs: int = 4,
    downsample_mm: float = 2.0,
    reference_t1s: Optional[List[Path]] = None,
    target_session: str = "",
    duplicate_threshold: float = DEFAULT_DUPLICATE_THRESHOLD,
    registration_engine: str = "flirt",
    elastix_python: str = "",
) -> IdentityResult:
    """Compare new T1w images to existing or explicitly supplied references."""

    references = list(reference_t1s) if reference_t1s else find_existing_t1(bids_dir, subject)
    if not candidate_t1s:
        return IdentityResult(
            status="not_applicable",
            reason="No T1w series was mapped; identity check was not run.",
            threshold_pass=threshold_pass,
            threshold_warn=threshold_warn,
        )
    if not references:
        return IdentityResult(
            status="not_applicable",
            reason="No existing T1w reference for this subject; baseline session.",
            threshold_pass=threshold_pass,
            threshold_warn=threshold_warn,
        )

    # Keep the comparison bounded and deterministic: the earliest and latest
    # existing sessions are the most useful references for a longitudinal
    # subject; at most two new T1 runs are compared.
    ordered_refs = sorted(references)
    reference_set = list(dict.fromkeys([ordered_refs[0], ordered_refs[-1]]))
    candidates = sorted(candidate_t1s)[:2]
    pairs: List[IdentityPair] = []
    for candidate in candidates:
        for reference in reference_set:
            pairs.append(
                compare_t1(
                    Path(candidate),
                    reference,
                    work_dir,
                    fsl_dir,
                    timeout_seconds=timeout_seconds,
                    downsample_mm=downsample_mm,
                    registration_engine=registration_engine,
                    elastix_python=elastix_python,
                )
            )
            if len(pairs) >= max_pairs:
                break
        if len(pairs) >= max_pairs:
            break

    valid = [p for p in pairs if p.score is not None]
    if not valid:
        return IdentityResult(
            status="unavailable",
            reason=(
                "T1 identity registration could not be completed; "
                "administrator or authorized identity reviewer review required."
            ),
            pairs=pairs,
            threshold_pass=threshold_pass,
            threshold_warn=threshold_warn,
            code="identity_t1_unavailable",
        )
    best = max(valid, key=lambda p: p.score or float("-inf"))
    code = ""
    if best.score is not None and best.score >= threshold_pass:
        status = "pass"
        reason = f"Best NMI {best.score:.3f} >= pass threshold {threshold_pass:.3f}."
    elif best.score is not None and best.score >= threshold_warn:
        status = "warn"
        code = "identity_t1_warn"
        reason = (
            f"Best NMI {best.score:.3f} is between warn {threshold_warn:.3f} "
            f"and pass {threshold_pass:.3f}; visual confirmation required."
        )
    else:
        status = "fail"
        code = "identity_t1_low"
        reason = f"Best NMI {best.score:.3f} < fail threshold {threshold_warn:.3f}."

    # A longitudinal rescan can never be pixel-identical to another session.
    # NMI at the ceiling means the same acquisition was uploaded twice, so the
    # job must not be committed as a new session.
    if best.score is not None and best.score >= duplicate_threshold and target_session:
        reference_session = _session_from_reference(Path(best.reference_t1))
        if reference_session and reference_session != target_session:
            status = "fail"
            code = "identity_duplicate_session"
            reason = (
                f"This T1w is identical to the {reference_session} scan already in "
                f"BIDS (NMI {best.score:.3f}). The upload looks like a duplicate of "
                f"{reference_session}, not {target_session}; do not commit it as a "
                "new session."
            )
    return IdentityResult(
        status=status,
        best_score=best.score,
        pairs=pairs,
        reason=reason,
        threshold_pass=threshold_pass,
        threshold_warn=threshold_warn,
        code=code,
    )


def load_identity_registry(path: Path) -> Dict[str, str]:
    if not Path(path).exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return {str(k): str(v) for k, v in data.items()}
    except Exception:
        return {}


def save_identity_registry(
    path: Path,
    subject: str,
    identity_hash: str,
    *,
    actor: Optional[str] = None,
    project_id: Optional[str] = None,
    auth: Optional[Dict[str, Any]] = None,
    require_identity_confirm: bool = False,
) -> None:
    if require_identity_confirm or actor is not None:
        from .auth import can_access_project, can_confirm_identity, current_account
        from .projects import auth_settings

        account = current_account(
            auth if auth is not None else auth_settings(), str(actor or "")
        )
        if (
            account is None
            or not can_confirm_identity(account)
            or (project_id and not can_access_project(account, str(project_id)))
        ):
            raise PermissionError(
                "Administrator or authorized identity reviewer access is required "
                "to update the stored identity key."
            )
    if not identity_hash:
        return
    registry = load_identity_registry(path)
    registry[subject] = identity_hash
    atomic_write_json(path, registry, mode=0o600)
