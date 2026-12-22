"""Explicit research gate for the custom voxelwise group model.

Nothing in this module enables a real analysis.  It exists so that a run which
is **not calibrated** can never be produced, resumed or read back as if it
were.

Two independent gates
---------------------
``requires_research_acknowledgement(estimator, inference)``
    ``True`` for **every** MixedLM run -- ``inference`` ``none``, ``fdr`` and
    ``ptfce`` alike.  A MixedLM run is refused unless the caller passes an
    explicit acknowledgement (``VoxelPlan.research_acknowledged`` /
    ``--research-acknowledgement`` / the UI checkbox).  The acknowledgement is
    **default OFF** everywhere.

    The reason the gate is not limited to the pTFCE path: the MixedLM
    statistic itself is the uncalibrated quantity.  Its downstream form is a
    Wald ratio referenced to an approximate between-within degrees-of-freedom
    value, and no real-cohort-like validation of that correction exists.
    Restricting the gate to pTFCE would let the same uncalibrated statistic
    through an uncorrected or FDR-corrected path without acknowledgement.

``CALIBRATION_STATUS``
    Every output of this engine -- every estimator, every inference method --
    is stamped ``NOT CALIBRATED`` / ``exploratory``.  Passing the synthetic
    pre-registered validation does **not** clear this stamp: that validation is
    synthetic-only and a real-cohort-like residual-smoothness / dilated-MNI
    validation is still outstanding.  The stamp is cleared only by an explicit
    future change to :data:`CALIBRATION_EVIDENCE`.

Even after an acknowledgement the labels stay honest: the MixedLM path is
always described as a large-sample approximation with an approximate
between-within degrees-of-freedom correction, and the ANCOVA / pooled paths
stay ``parametric / approximate / exploratory``.
"""

from __future__ import annotations

from typing import Any, Mapping

__all__ = [
    "RESEARCH_GATE_VERSION",
    "CALIBRATION_STATUS",
    "CALIBRATION_EVIDENCE",
    "RESEARCH_ACKNOWLEDGEMENT_TEXT",
    "GATED_ESTIMATORS",
    "GATED_COMBINATIONS",
    "ResearchGateError",
    "requires_research_acknowledgement",
    "assert_research_gate",
    "calibration_stamp",
]


#: Version of the gate contract.  Bumped when a gated combination or the
#: stamped payload changes.
#:
#: ``/1`` -> ``/2``: the gate now covers **every** MixedLM run, not only the
#: MixedLM + pTFCE combination.
RESEARCH_GATE_VERSION = "group-voxel-research-gate/2"

#: The calibration status stamped into every output of this engine.
CALIBRATION_STATUS = "NOT CALIBRATED"

#: Why the status is what it is.  Kept next to the stamp so an output can never
#: be read without its caveat.
CALIBRATION_EVIDENCE = (
    "Synthetic pre-registered validation only (fresh seeds, pilot-design smooth "
    "mask, known planted effects). No real-cohort-like residual-smoothness / "
    "dilated-MNI validation has been performed, so no real analysis is "
    "enabled by this engine."
)

#: Exact text a user must acknowledge.  Rendered verbatim in the UI and
#: required verbatim-equivalent by the CLI flag.
RESEARCH_ACKNOWLEDGEMENT_TEXT = (
    "I acknowledge this path is RESEARCH ONLY and NOT CALIBRATED: the "
    "MixedLM statistic is a Wald ratio referenced to a documented approximate "
    "between-within degrees-of-freedom correction and a large-sample "
    "approximation, its false-positive rate has only been assessed on "
    "synthetic data, and the output must not be reported as a calibrated or "
    "confirmatory result."
)

#: Estimators whose runs are gated **whatever the inference method is**.
GATED_ESTIMATORS: frozenset[str] = frozenset({"mixedlm"})

#: The explicit ``(estimator, inference)`` enumeration of the gated runs.
#: Derived from :data:`GATED_ESTIMATORS` and the supported inference methods,
#: so the gate cannot silently miss a combination.
GATED_COMBINATIONS: frozenset[tuple[str, str]] = frozenset(
    (estimator, inference)
    for estimator in GATED_ESTIMATORS
    for inference in ("none", "fdr", "ptfce")
)


class ResearchGateError(ValueError):
    """Raised when a gated combination is requested without acknowledgement."""


def requires_research_acknowledgement(estimator: str, inference: str) -> bool:
    """True when ``(estimator, inference)`` needs an explicit acknowledgement.

    Every MixedLM run is gated regardless of the inference method.
    """
    return str(estimator) in GATED_ESTIMATORS


def assert_research_gate(
    estimator: str,
    inference: str,
    acknowledged: Any,
) -> None:
    """Refuse a gated combination that was not explicitly acknowledged.

    ``acknowledged`` must be the boolean ``True``.  A truthy string, an
    integer or ``None`` is refused: only an explicit boolean acknowledgement
    counts.
    """
    if not requires_research_acknowledgement(estimator, inference):
        return
    if acknowledged is not True:
        raise ResearchGateError(
            f"estimator={estimator!r} with inference={inference!r} is gated as "
            "RESEARCH ONLY / NOT CALIBRATED and requires an explicit research "
            "acknowledgement. Pass research_acknowledged=True (CLI: "
            "--research-acknowledgement; UI: the acknowledgement checkbox) to "
            "proceed. " + RESEARCH_ACKNOWLEDGEMENT_TEXT
        )


def calibration_stamp(
    estimator: str,
    inference: str,
    *,
    acknowledged: bool = False,
) -> dict[str, Any]:
    """The payload stamped into every output of this engine."""
    gated = requires_research_acknowledgement(estimator, inference)
    return {
        "research_gate_version": RESEARCH_GATE_VERSION,
        "calibration_status": CALIBRATION_STATUS,
        "calibration_evidence": CALIBRATION_EVIDENCE,
        "use_status": "exploratory",
        "not_for": "confirmatory or calibrated inference",
        "gated_combination": gated,
        "gated_estimator": str(estimator) in GATED_ESTIMATORS,
        "research_acknowledgement_required": gated,
        "research_acknowledgement_given": bool(acknowledged) if gated else None,
        "acknowledgement_text": RESEARCH_ACKNOWLEDGEMENT_TEXT if gated else None,
        "labels": [
            "parametric / approximate",
            "exploratory",
            "NOT CALIBRATED",
        ],
    }


def stamp_into(payload: Mapping[str, Any], stamp: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``payload`` with ``stamp`` merged in under ``calibration``."""
    out = dict(payload)
    out["calibration"] = dict(stamp)
    return out
