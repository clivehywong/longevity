#!/usr/bin/env python3
"""Executable CLI for the custom voxelwise group model.

The CLI wraps **exactly** the same functions the Streamlit builder uses
(``compile_model_strict`` through ``group_voxel_pipeline.compile_plan``,
``load_voxel_inputs``, ``run_voxel_model``, ``write_run_outputs`` and the pTFCE
adapter), so a CLI run and a UI run can never compile a different model.

Everything is supplied explicitly:

* ``--spec``               the ModelSpec JSON payload (no formula string);
* ``--map-manifest``       the explicit ``subject / session / map_id / path``
                           table (nothing is globbed or discovered here).
                           **Every** manifest column is preserved, so a
                           session-scoped nuisance variable can live on the
                           manifest row itself;
* ``--participants``       the **full** participant metadata table, joined back
                           by subject id so covariates survive;
* ``--session-metadata``   an optional session-level table joined by
                           ``(subject, session)``; a duplicate key is refused;
* ``--research-acknowledgement``  explicit acknowledgement for a gated run.
                           **Default OFF**: EVERY MixedLM run (inference
                           ``none`` / ``fdr`` / ``ptfce``) is refused without
                           it, because the MixedLM statistic itself is the
                           uncalibrated quantity.
* ``--mask``               the brain mask (dilated MNI mask);
* ``--output``             the run directory;
* ``--allowed-derivatives-root``  the run and every pTFCE directory must
                           resolve inside it;
* ``--external-tool-config``  JSON with the ``rscript`` / ``r_script`` /
                           ``r_library`` / ``smoothest`` / ``omp_threads``
                           values used by the pTFCE adapter.  ``alpha`` may be
                           given; ``pinned_ptfce_version`` may only repeat the
                           exact pin (``0.2.2.1``) and any other value is
                           refused.

There is **no** default host, port, user, home directory, project root or
derivatives root anywhere in this file.

``--dry-run`` validates the whole plan, compiles it with
``compile_model_strict`` and prints the resolved plan as JSON **without
writing anything**.  Execution supports ``inference`` ``none`` and ``fdr``,
and ``ptfce`` per contrast direction with the mandatory current input / model /
cohort hashes.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils.group_model_spec import (  # noqa: E402
    ModelSpec,
    ModelSpecError,
)
from neuconn_app.utils.group_ptfce_adapter import (  # noqa: E402
    PINNED_PTFCE_VERSION,
    PTFCEConfig,
)
from neuconn_app.utils.group_voxel_model_engine import (  # noqa: E402
    DEFAULT_MIXEDLM_METHODS,
    MixedLMPolicy,
)
from neuconn_app.utils.group_voxel_pipeline import (  # noqa: E402
    VoxelPipelineError,
    VoxelPlan,
    compile_plan,
    estimate_workload,
    execute_plan,
    join_participant_metadata,
    load_map_manifest,
    plan_fingerprint,
    preview_plan,
)

EXIT_OK = 0
EXIT_INVALID = 2
EXIT_FAILED = 1


def _read_json(path: str, label: str) -> Any:
    file = Path(path).expanduser()
    if not file.exists():
        raise VoxelPipelineError(f"{label} not found: {file}")
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VoxelPipelineError(f"cannot read {label} {file}: {exc}") from exc


def _read_table(path: str, label: str):
    import pandas as pd

    file = Path(path).expanduser()
    if not file.exists():
        raise VoxelPipelineError(f"{label} not found: {file}")
    sep = "\t" if file.suffix.lower() in (".tsv", ".txt") else ","
    try:
        return pd.read_csv(file, sep=sep)
    except Exception as exc:  # noqa: BLE001 - surfaced verbatim
        raise VoxelPipelineError(f"cannot read {label} {file}: {exc}") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the custom voxelwise group model (structured spec).",
    )
    parser.add_argument("--spec", required=True, help="ModelSpec JSON payload.")
    parser.add_argument(
        "--map-manifest",
        required=True,
        help="TSV/CSV with the spec identifier columns plus a 'path' column.",
    )
    parser.add_argument(
        "--participants",
        default=None,
        help="Full participant metadata table joined back by subject id.",
    )
    parser.add_argument(
        "--session-metadata",
        default=None,
        help=(
            "Optional session-level metadata table joined by (subject, session); "
            "a duplicate (subject, session) key is refused."
        ),
    )
    parser.add_argument("--mask", required=True, help="Brain mask NIfTI.")
    parser.add_argument("--output", required=True, help="Run output directory.")
    parser.add_argument(
        "--allowed-derivatives-root",
        required=True,
        help="The run and every pTFCE directory must resolve inside this root.",
    )
    parser.add_argument(
        "--external-tool-config",
        default=None,
        help=(
            "JSON with rscript / r_script / r_library / smoothest / omp_threads "
            "(and optionally alpha). pinned_ptfce_version may only repeat the "
            "exact pin."
        ),
    )
    parser.add_argument(
        "--nonfinite-policy",
        choices=["error", "mask"],
        default="error",
        help="How to treat non-finite in-mask values (never imputed).",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=0,
        help="Voxel chunk size (0 = no chunking). Chunking bounds memory only.",
    )
    parser.add_argument(
        "--ptfce-directions",
        default="positive,negative",
        help="Comma separated one-sided pTFCE directions.",
    )
    parser.add_argument(
        "--mixedlm-methods",
        default=",".join(DEFAULT_MIXEDLM_METHODS),
        help=(
            "Comma separated optimizer fallback chain, tried in order and "
            f"advanced on exception / non-convergence / non-finite estimate "
            f"(default {','.join(DEFAULT_MIXEDLM_METHODS)})."
        ),
    )
    parser.add_argument(
        "--mixedlm-single-method",
        default=None,
        help=(
            "DIAGNOSIS ONLY: run exactly one optimizer instead of the chain. "
            "The run is stamped single_method_diagnostic and voxel validity "
            "then depends on that optimizer."
        ),
    )
    parser.add_argument("--mixedlm-maxiter", type=int, default=200)
    parser.add_argument(
        "--research-acknowledgement",
        action="store_true",
        default=False,
        help=(
            "Explicit acknowledgement that a gated run is RESEARCH ONLY and "
            "NOT CALIBRATED. Default OFF: EVERY MixedLM run (inference none / "
            "fdr / ptfce) is refused without it."
        ),
    )
    parser.add_argument(
        "--mixedlm-reml",
        dest="mixedlm_reml",
        action="store_true",
        default=True,
    )
    parser.add_argument(
        "--no-mixedlm-reml",
        dest="mixedlm_reml",
        action="store_false",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing run (only this module's own artifacts).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print the resolved plan without writing anything.",
    )
    return parser


def _ptfce_config(args: argparse.Namespace, alpha: float) -> PTFCEConfig | None:
    if args.external_tool_config is None:
        return None
    payload = _read_json(args.external_tool_config, "external tool config")
    if not isinstance(payload, dict):
        raise VoxelPipelineError("the external tool config must be a JSON object")
    allowed = {
        "rscript",
        "r_script",
        "r_library",
        "smoothest",
        "omp_threads",
        "alpha",
        "pinned_ptfce_version",
    }
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise VoxelPipelineError(
            f"unknown external tool config key(s) {unknown}; allowed keys are "
            f"{sorted(allowed)}"
        )
    if "pinned_ptfce_version" in payload:
        requested = str(payload["pinned_ptfce_version"])
        if requested != PINNED_PTFCE_VERSION:
            raise VoxelPipelineError(
                "pinned_ptfce_version cannot be overridden: the adapter and the "
                f"R script are pinned to {PINNED_PTFCE_VERSION!r}; got "
                f"{requested!r}. Remove the key (or set it to the pinned value)."
            )
    payload.setdefault("alpha", alpha)
    return PTFCEConfig(**payload)


def build_plan(args: argparse.Namespace) -> VoxelPlan:
    payload = _read_json(args.spec, "spec")
    try:
        spec = ModelSpec.from_dict(payload, "spec")
    except (ModelSpecError, ValueError) as exc:
        raise VoxelPipelineError(f"invalid spec: {exc}") from exc

    manifest = load_map_manifest(args.map_manifest, spec)
    participants = (
        _read_table(args.participants, "participant metadata")
        if args.participants
        else None
    )
    session_metadata = (
        _read_table(args.session_metadata, "session metadata")
        if args.session_metadata
        else None
    )
    table = join_participant_metadata(
        manifest,
        participants,
        subject_column=spec.identifiers.subject,
        session_column=spec.identifiers.session,
        session_metadata=session_metadata,
    )
    map_paths = {
        str(row[spec.identifiers.map_id]): str(row["path"])
        for _, row in manifest.iterrows()
    }
    directions = tuple(
        item.strip()
        for item in str(args.ptfce_directions).split(",")
        if item.strip()
    )
    policy = None
    if spec.estimator == "mixedlm":
        if args.mixedlm_single_method:
            policy = MixedLMPolicy.single_method(
                str(args.mixedlm_single_method),
                reml=bool(args.mixedlm_reml),
                maxiter=int(args.mixedlm_maxiter),
            )
        else:
            chain = tuple(
                item.strip()
                for item in str(args.mixedlm_methods).split(",")
                if item.strip()
            )
            policy = MixedLMPolicy(
                reml=bool(args.mixedlm_reml),
                methods=chain or DEFAULT_MIXEDLM_METHODS,
                maxiter=int(args.mixedlm_maxiter),
            )
    return VoxelPlan(
        spec=spec,
        analysis_table=table,
        map_paths=map_paths,
        mask_path=str(args.mask),
        output_dir=str(args.output),
        allowed_root=str(args.allowed_derivatives_root),
        inference=spec.inference,
        alpha=spec.alpha,
        ptfce_config=_ptfce_config(args, spec.alpha),
        ptfce_directions=directions or ("positive",),
        nonfinite_policy=str(args.nonfinite_policy),
        overwrite=bool(args.overwrite),
        mixedlm_policy=policy,
        chunk_size=int(args.chunk_size) or None,
        research_acknowledged=bool(args.research_acknowledgement),
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        plan = build_plan(args)
    except (VoxelPipelineError, ModelSpecError, ValueError) as exc:
        print(f"INVALID PLAN: {exc}", file=sys.stderr)
        return EXIT_INVALID

    if args.dry_run:
        preview = preview_plan(plan)
        compiled_rows = int(len(plan.analysis_table))
        resolved = {
            "dry_run": True,
            "writes": "none",
            "plan_fingerprint": plan_fingerprint(plan),
            "output_dir": str(plan.output_dir),
            "allowed_root": str(plan.allowed_root),
            "mask_path": str(plan.mask_path),
            "manifest_rows": compiled_rows,
            "map_count": len(plan.map_paths),
            "inference": plan.inference,
            "alpha": plan.alpha,
            "ptfce_directions": list(plan.ptfce_directions),
            "nonfinite_policy": plan.nonfinite_policy,
            "overwrite": plan.overwrite,
            "research_acknowledged": bool(plan.research_acknowledged),
            "preview": preview,
        }
        print(json.dumps(resolved, indent=2, sort_keys=True, default=str))
        if not preview.get("valid"):
            for error in preview.get("errors", []):
                print(
                    f"DRY RUN FAILED: [{error.get('code')}] {error.get('message')}",
                    file=sys.stderr,
                )
            return EXIT_INVALID
        return EXIT_OK

    try:
        compiled = compile_plan(plan)
    except VoxelPipelineError as exc:
        print(f"INVALID PLAN: {exc}", file=sys.stderr)
        return EXIT_INVALID

    workload = estimate_workload(compiled.estimator, 0)
    print(
        json.dumps(
            {
                "estimator": compiled.estimator,
                "inference": plan.inference,
                "contrasts": [c.name for c in compiled.contrasts],
                "plan_fingerprint": plan_fingerprint(plan),
                "workload_note": workload["note"],
            },
            indent=2,
            sort_keys=True,
        ),
        file=sys.stderr,
    )

    try:
        summary = execute_plan(plan)
    except (VoxelPipelineError, ValueError) as exc:
        print(f"RUN FAILED: {exc}", file=sys.stderr)
        return EXIT_FAILED

    print(json.dumps(summary, indent=2, sort_keys=True, default=str))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
