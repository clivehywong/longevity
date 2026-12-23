"""SYNTHETIC fixtures for the FastSurfer backend unit tests.

Everything here is **synthetic**: no real cluster, account, partition, image,
subject or path is named, and nothing was ever verified against a cluster or a
container.  The capability evidence built here is explicitly labelled
``evidence_kind="synthetic"``; the backend refuses synthetic evidence for real
execution, which is exactly what the tests assert.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from neuconn_app.utils.fastsurfer_spec import (
    APPROVED_AVERAGING_METHOD,
    DEVICE_CLASS_CPU,
    DEVICE_CLASS_GPU,
    EVIDENCE_RECORDED,
    EVIDENCE_SYNTHETIC,
    IDENTITY_APPROVED,
    CapabilityEvidenceSet,
    ImageCapabilityEvidence,
    ImagePin,
    NodeCapability,
    PoolCapability,
    SingleRunException,
    T1Input,
    T1Run,
    build_spec,
)

#: Synthetic image identity.  ``2.6.1`` is used on purpose: it is *not* in
#: ``hpc_resources.FASTSURFER_DEVICE_SUPPORT`` and must never be assumed.
SYNTH_IMAGE_VERSION = "2.6.1"
SYNTH_IMAGE_SHA = "a" * 64
SYNTH_SIF_SHA = "b" * 64
SYNTH_EVIDENCE_HASH = "c" * 64
SYNTH_IMAGE_PATH = "/srv/synthetic/software/fastsurfer-synth.sif"
SYNTH_LICENSE_PATH = "/srv/synthetic/software/license.txt"

SYNTH_GPU_A = "synth_pool_gpu_a"
SYNTH_GPU_B = "synth_pool_gpu_b"
SYNTH_CPU_A = "synth_pool_cpu_a"
SYNTH_GPU_MODEL_A = "SynthGPU-A"
SYNTH_GPU_MODEL_B = "SynthGPU-B"

SYNTH_NOTE = "SYNTHETIC test evidence; not a real verification run."

#: Values that must never influence this backend.
LEGACY_SLURM_KEYS: Dict[str, Any] = {
    "fastsurfer_partition": "legacy_pool_must_be_ignored",
    "fastsurfer_cpus": 99,
    "fastsurfer_memory": "999G",
    "fastsurfer_time": "99:00:00",
    "max_concurrent_jobs": 99,
}


def synthetic_config(
    *,
    account: str = "synth_account",
    group: str = "synth_group",
    umask: str = "002",
    container_module: str = "singularity",
    gpu_module: str = "cuda",
    seg_time: str = "02:00:00",
    surf_time: str = "08:00:00",
    seg_mem: str = "32G",
    surf_mem: str = "48G",
    seg_max_concurrent: int = 4,
    surf_max_concurrent: int = 3,
    entrypoint: str = "/opt/fastsurfer/run_fastsurfer.sh",
    seg_extra_args: Sequence[str] = ("--threads", "8"),
    surf_extra_args: Sequence[str] = ("--threads", "8"),
    base: str = "/srv/synthetic/project",
) -> Dict[str, Any]:
    """A synthetic configuration using only the existing key layout."""

    return {
        "hpc": {
            "remote_paths": {
                "base": base,
                "bids": "${base}/bids",
                "fastsurfer": "${base}/derivatives/fastsurfer",
            },
            "singularity_images": {
                "fastsurfer": SYNTH_IMAGE_PATH,
                "freesurfer_license": SYNTH_LICENSE_PATH,
            },
            "slurm": {
                "account": account,
                "file_group": group,
                "umask": umask,
                **LEGACY_SLURM_KEYS,
            },
            "resources": {
                "allowed_partitions": [SYNTH_GPU_A, SYNTH_GPU_B, SYNTH_CPU_A],
                "gpu_partitions": [SYNTH_GPU_A, SYNTH_GPU_B],
                "cpu_partitions": [SYNTH_CPU_A],
                "modules": {"container": container_module, "gpu": gpu_module},
                "workloads": {
                    "fastsurfer_seg": {
                        # ``device`` and ``allow_cpu_fallback`` are legacy planner
                        # keys; this backend ignores them (stage device is structural).
                        "device": "auto",
                        "allow_cpu_fallback": True,
                        "max_concurrent": seg_max_concurrent,
                        "gpu": {"cpus": 8, "mem": seg_mem, "time": seg_time},
                    },
                    "fastsurfer_surf": {
                        "device": "cpu",
                        "allow_cpu_fallback": False,
                        "max_concurrent": surf_max_concurrent,
                        "cpu": {"cpus": 12, "mem": surf_mem, "time": surf_time},
                    },
                },
            },
            "fastsurfer": {
                "entrypoint": entrypoint,
                "seg_extra_args": list(seg_extra_args),
                "surf_extra_args": list(surf_extra_args),
            },
        },
        # Present on purpose: the backend must never read local software binds.
        "software": {
            "singularity_bind_mounts": ["/local/must/not/be/used"],
        },
    }


def synthetic_pin(
    *,
    image_version: str = SYNTH_IMAGE_VERSION,
    reference: str = SYNTH_IMAGE_PATH,
    registry_digest: str = "sha256:" + SYNTH_IMAGE_SHA,
    sif_sha256: str = SYNTH_SIF_SHA,
) -> ImagePin:
    return ImagePin(
        reference=reference,
        registry_digest=registry_digest,
        sif_sha256=sif_sha256,
        image_version=image_version,
        tag="synthetic",
    )


def synthetic_evidence_record(
    *,
    device: str,
    supports_nv: bool,
    surfaces_supported: bool,
    evidence_kind: str = EVIDENCE_SYNTHETIC,
    image_version: str = SYNTH_IMAGE_VERSION,
    image_sha256: str = SYNTH_IMAGE_SHA,
    sif_sha256: str = SYNTH_SIF_SHA,
) -> ImageCapabilityEvidence:
    return ImageCapabilityEvidence(
        image_version=image_version,
        image_sha256=image_sha256,
        sif_sha256=sif_sha256,
        device=device,
        supports_nv=supports_nv,
        surfaces_supported=surfaces_supported,
        verification_evidence_hash=SYNTH_EVIDENCE_HASH,
        evidence_kind=evidence_kind,
        verified_at="2026-01-01T00:00:00Z",
        notes=(SYNTH_NOTE,),
    )


def synthetic_evidence(
    *,
    supports_nv: bool = True,
    surfaces_supported: bool = True,
    evidence_kind: str = EVIDENCE_SYNTHETIC,
    include_gpu: bool = True,
    include_cpu: bool = True,
) -> CapabilityEvidenceSet:
    records: List[ImageCapabilityEvidence] = []
    if include_gpu:
        records.append(
            synthetic_evidence_record(
                device="cuda",
                supports_nv=supports_nv,
                surfaces_supported=surfaces_supported,
                evidence_kind=evidence_kind,
            )
        )
    if include_cpu:
        records.append(
            synthetic_evidence_record(
                device="cpu",
                supports_nv=False,
                surfaces_supported=surfaces_supported,
                evidence_kind=evidence_kind,
            )
        )
    return CapabilityEvidenceSet(records=tuple(records))


def synthetic_pool(
    *,
    partition: str,
    device_class: str,
    verified: bool = True,
    time_limit: str = "1-00:00:00",
    gpu_model: str = "",
    gpu_count: int = 0,
    nodes: int = 2,
    gres: str = "",
    driver: str = "999.99",
    runtime: str = "12.9",
) -> PoolCapability:
    is_gpu = device_class == DEVICE_CLASS_GPU
    node_records = tuple(
        NodeCapability(
            name=f"{partition}-node-{index:02d}",
            gpu_model=gpu_model if is_gpu else "",
            gpu_count=gpu_count if is_gpu else 0,
            driver_version=driver if is_gpu else "",
            runtime_version=runtime if is_gpu else "",
        )
        for index in range(nodes)
    )
    return PoolCapability(
        partition=partition,
        device_class=device_class,
        verified=verified,
        verification_hash="d" * 64 if verified else "",
        time_limit=time_limit,
        gres=gres if is_gpu else "",
        nodes=node_records,
        notes=("SYNTHETIC pool record.",),
    )


def synthetic_pools(
    *,
    gpu_a_verified: bool = True,
    gpu_b_verified: bool = False,
    cpu_verified: bool = True,
    gpu_a_time: str = "1-00:00:00",
    gpu_b_time: str = "1-00:00:00",
    cpu_time: str = "2-00:00:00",
) -> Tuple[PoolCapability, ...]:
    """Two GPU pools (A verified by default, B unverified) and one CPU pool."""

    return (
        synthetic_pool(
            partition=SYNTH_GPU_A,
            device_class=DEVICE_CLASS_GPU,
            verified=gpu_a_verified,
            time_limit=gpu_a_time,
            gpu_model=SYNTH_GPU_MODEL_A,
            gpu_count=4,
            gres="gpu:1",
        ),
        synthetic_pool(
            partition=SYNTH_GPU_B,
            device_class=DEVICE_CLASS_GPU,
            verified=gpu_b_verified,
            time_limit=gpu_b_time,
            gpu_model=SYNTH_GPU_MODEL_B,
            gpu_count=2,
            gres="gpu:1",
        ),
        synthetic_pool(
            partition=SYNTH_CPU_A,
            device_class=DEVICE_CLASS_CPU,
            verified=cpu_verified,
            time_limit=cpu_time,
        ),
    )


def synthetic_run(
    *,
    subject: str = "sub-001",
    session: str = "ses-01",
    run_id: str = "run-01",
    sha256: str = "",
    relative_path: str = "",
    identity_status: Optional[str] = IDENTITY_APPROVED,
    identity_flags: Sequence[str] = (),
) -> T1Run:
    digest = sha256 or (f"{int(run_id[-2:]):02d}" * 32)
    path = relative_path or (
        f"{subject}/{session}/anat/{subject}_{session}_{run_id}_T1w.nii.gz"
    )
    return T1Run(
        run_id=run_id,
        relative_path=path,
        sha256=digest,
        identity_status=identity_status,
        acquisition=f"acq-{run_id}",
        identity_flags=tuple(identity_flags),
    )


def synthetic_session(
    *,
    subject: str = "sub-001",
    session: str = "ses-01",
    run_count: int = 2,
    single_run_exception: Optional[SingleRunException] = None,
    identity_status: Optional[str] = IDENTITY_APPROVED,
    identity_flags: Sequence[str] = (),
    duplicate_content: bool = False,
    pipeline_version: str = SYNTH_IMAGE_VERSION,
    stream: str = "cross_sectional",
) -> T1Input:
    runs = tuple(
        synthetic_run(
            subject=subject,
            session=session,
            run_id=f"run-{index + 1:02d}",
            sha256=("e" * 64) if duplicate_content else "",
            identity_status=identity_status,
            identity_flags=identity_flags,
        )
        for index in range(run_count)
    )
    average_sha = runs[0].sha256 if run_count == 1 else "f" * 64
    return T1Input(
        subject=subject,
        session=session,
        runs=runs,
        average_relative_path=(
            f"{subject}/{session}/anat/{subject}_{session}_"
            "desc-unbiasedaverage_T1w.nii.gz"
        ),
        average_sha256=average_sha,
        averaging_method=APPROVED_AVERAGING_METHOD,
        provenance={
            "tool": "synthetic-averager",
            "tool_version": "0.0.0-synthetic",
            "command": "synthetic-average --unbiased",
        },
        geometry_approval_id=f"geom-{subject}-{session}",
        identity_approval_id=f"ident-{subject}-{session}",
        stream=stream,
        pipeline_version=pipeline_version,
        single_run_exception=single_run_exception,
    )


def synthetic_spec(
    *,
    config: Optional[Mapping[str, Any]] = None,
    sessions: Optional[Sequence[T1Input]] = None,
    pin: Optional[ImagePin] = None,
    stream: str = "cross_sectional",
    pipeline_version: str = SYNTH_IMAGE_VERSION,
    legacy_exception_approval_id: str = "",
):
    """Build a validated spec from synthetic inputs."""

    return build_spec(
        config=config if config is not None else synthetic_config(),
        stream=stream,
        pipeline_version=pipeline_version,
        image=pin if pin is not None else synthetic_pin(image_version=pipeline_version),
        sessions=sessions
        if sessions is not None
        else (synthetic_session(), synthetic_session(subject="sub-002")),
        geometry_ledger_id="synthetic-geometry-ledger",
        identity_ledger_id="synthetic-identity-ledger",
        legacy_exception_approval_id=legacy_exception_approval_id,
        notes=("SYNTHETIC spec for unit tests.",),
    )


__all__ = [
    "EVIDENCE_RECORDED",
    "EVIDENCE_SYNTHETIC",
    "IDENTITY_APPROVED",
    "LEGACY_SLURM_KEYS",
    "SYNTH_CPU_A",
    "SYNTH_EVIDENCE_HASH",
    "SYNTH_GPU_A",
    "SYNTH_GPU_B",
    "SYNTH_GPU_MODEL_A",
    "SYNTH_GPU_MODEL_B",
    "SYNTH_IMAGE_PATH",
    "SYNTH_IMAGE_SHA",
    "SYNTH_IMAGE_VERSION",
    "SYNTH_LICENSE_PATH",
    "SYNTH_NOTE",
    "SYNTH_SIF_SHA",
    "synthetic_config",
    "synthetic_evidence",
    "synthetic_evidence_record",
    "synthetic_pin",
    "synthetic_pool",
    "synthetic_pools",
    "synthetic_run",
    "synthetic_session",
    "synthetic_spec",
]
