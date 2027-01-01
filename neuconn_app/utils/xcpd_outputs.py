"""XCP-D output discovery utility.

Discovers outputs produced by XCP-D under::

    <bids_root>/derivatives/preprocessing/xcpd/<pipeline>/sub-XX/ses-YY/func/

Supported pipelines: fc, fc_gsr, ec.

Atlas-keyed outputs are discovered **dynamically** from the filenames on disk
rather than from a hardcoded atlas list, so project-local and custom atlas IDs
(for example ``LongevitySchaefer200`` or a newly registered custom atlas) are
reported by :meth:`XcpdOutputs.list_atlases` and readable through
:meth:`XcpdOutputs.parcel_labels`.  Only files in the requested XCP-D space /
stat / suffix slot are considered.  When more than one file matches a single
``(atlas, stat, suffix)`` slot the discovery refuses to guess and raises
:class:`AmbiguousXcpdAtlasOutputError` instead of silently picking one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pandas as pd

#: Legacy list of the atlas IDs this module used to look for.  Kept for callers
#: and tests that still import it; discovery itself no longer depends on it.
KNOWN_ATLASES = ["4S256Parcels", "4S456Parcels", "Glasser", "Gordon", "Tian"]
KNOWN_PIPELINES = ["fc", "fc_gsr", "ec"]

XCPD_SPACE = "MNI152NLin6Asym"


class AmbiguousXcpdAtlasOutputError(ValueError):
    """Raised when several files match one ``(atlas, stat, suffix)`` slot.

    Choosing one of them silently would make the discovered path depend on
    filesystem ordering, so discovery fails loudly instead.
    """


def _first_match(directory: Path, pattern: str) -> Optional[Path]:
    """Return the first file matching *pattern* in *directory*, or None."""
    matches = sorted(directory.glob(pattern))
    return matches[0] if matches else None


def _atlas_output_regex(space: str, stat: str, suffix: str) -> re.Pattern[str]:
    """Regex for ``..._space-<space>_atlas-<atlas>_stat-<stat>_<suffix>.tsv``.

    The atlas ID is captured greedily between ``_atlas-`` and the anchored
    ``_stat-<stat>_<suffix>.tsv`` tail, so an ID that contains characters the
    BIDS specification would not allow is still reported rather than dropped.
    """
    return re.compile(
        r"_space-" + re.escape(space)
        + r"_atlas-(?P<atlas>.+)_stat-" + re.escape(stat)
        + r"_" + re.escape(suffix)
        + r"\.tsv$"
    )


def _atlas_dict(
    func_dir: Path,
    stat: str,
    suffix: str,
    space: str = XCPD_SPACE,
) -> dict[str, Path]:
    """Build atlas -> Path dict for a given space/stat/suffix combination.

    Every atlas ID present on disk in that slot is discovered, whatever the ID
    is.  Ambiguous duplicates raise :class:`AmbiguousXcpdAtlasOutputError`.
    """
    if not func_dir.is_dir():
        return {}

    pattern = f"*_space-{space}_atlas-*_stat-{stat}_{suffix}.tsv"
    regex = _atlas_output_regex(space, stat, suffix)

    grouped: dict[str, list[Path]] = {}
    for path in sorted(func_dir.glob(pattern)):
        if not path.is_file():
            continue
        match = regex.search(path.name)
        if match is None:
            continue
        grouped.setdefault(match.group("atlas"), []).append(path)

    ambiguous = {atlas: paths for atlas, paths in grouped.items() if len(paths) > 1}
    if ambiguous:
        details = "; ".join(
            f"{atlas}: " + ", ".join(sorted(p.name for p in paths))
            for atlas, paths in sorted(ambiguous.items())
        )
        raise AmbiguousXcpdAtlasOutputError(
            f"Ambiguous XCP-D atlas outputs in {func_dir} for "
            f"space-{space}/stat-{stat}/{suffix} — refusing to pick one: {details}"
        )

    return {atlas: paths[0] for atlas, paths in grouped.items()}


@dataclass
class XcpdOutputs:
    """All discovered XCP-D outputs for a single (subject, session, pipeline)."""

    subject: str
    session: str
    pipeline: str
    func_dir: Path
    figures_dir: Path

    alff_map: Optional[Path]
    reho_map: Optional[Path]
    denoised_bold: Optional[Path]
    denoised_smoothed_bold: Optional[Path]

    motion_tsv: Optional[Path]
    outliers_tsv: Optional[Path]
    design_tsv: Optional[Path]

    # atlas-keyed dicts
    alff_parcel: dict[str, Path] = field(default_factory=dict)
    reho_parcel: dict[str, Path] = field(default_factory=dict)
    coverage_parcel: dict[str, Path] = field(default_factory=dict)
    mean_timeseries: dict[str, Path] = field(default_factory=dict)
    pearson_relmat: dict[str, Path] = field(default_factory=dict)

    def has_local_measures(self) -> bool:
        """Return True if both alff_map and reho_map exist."""
        return self.alff_map is not None and self.reho_map is not None

    def list_atlases(self) -> list[str]:
        """Return sorted list of atlases for which mean_timeseries is available."""
        return sorted(self.mean_timeseries.keys())

    def parcel_labels(self, atlas: str) -> list[str]:
        """Return parcel labels by parsing the TSV header for *atlas*.

        Raises KeyError if the atlas is not available.
        """
        tsv = self.mean_timeseries.get(atlas)
        if tsv is None:
            raise KeyError(f"Atlas '{atlas}' not found in mean_timeseries for "
                           f"{self.subject}/{self.session}/{self.pipeline}")
        with tsv.open() as fh:
            header = fh.readline().rstrip("\n")
        return header.split("\t")


class XcpdDiscovery:
    """Discover XCP-D outputs under a BIDS project root."""

    def __init__(self, bids_root: Path, pipeline: str = "fc") -> None:
        self.bids_root = Path(bids_root)
        self.default_pipeline = pipeline
        self._xcpd_root = self.bids_root / "derivatives" / "preprocessing" / "xcpd"

    # ------------------------------------------------------------------
    # Listing helpers
    # ------------------------------------------------------------------

    def list_pipelines(self) -> list[str]:
        """Return pipeline names that exist on disk."""
        if not self._xcpd_root.exists():
            return []
        return sorted(
            d.name
            for d in self._xcpd_root.iterdir()
            if d.is_dir() and d.name in KNOWN_PIPELINES
        )

    def list_subjects(self, pipeline: str | None = None) -> list[str]:
        """Return subject IDs available in *pipeline*."""
        pl = pipeline or self.default_pipeline
        pl_dir = self._xcpd_root / pl
        if not pl_dir.exists():
            return []
        return sorted(
            d.name
            for d in pl_dir.iterdir()
            if d.is_dir() and d.name.startswith("sub-")
        )

    def list_sessions(self, subject: str, pipeline: str | None = None) -> list[str]:
        """Return session IDs available for *subject* in *pipeline*."""
        pl = pipeline or self.default_pipeline
        sub_dir = self._xcpd_root / pl / subject
        if not sub_dir.exists():
            return []
        return sorted(
            d.name
            for d in sub_dir.iterdir()
            if d.is_dir() and d.name.startswith("ses-")
        )

    # ------------------------------------------------------------------
    # Core discovery
    # ------------------------------------------------------------------

    def get(
        self,
        subject: str,
        session: str,
        pipeline: str | None = None,
    ) -> XcpdOutputs:
        """Discover all XCP-D outputs for *(subject, session, pipeline)*.

        Returns an :class:`XcpdOutputs` even if the directory does not exist;
        all optional fields will be ``None`` in that case.
        """
        pl = pipeline or self.default_pipeline
        ses_dir = self._xcpd_root / pl / subject / session
        func_dir = ses_dir / "func"
        figures_dir = ses_dir / "figures"

        def _find(pattern: str) -> Optional[Path]:
            if not func_dir.exists():
                return None
            return _first_match(func_dir, pattern)

        def _atlas_d(stat: str, suffix: str) -> dict[str, Path]:
            if not func_dir.exists():
                return {}
            return _atlas_dict(func_dir, stat, suffix)

        return XcpdOutputs(
            subject=subject,
            session=session,
            pipeline=pl,
            func_dir=func_dir,
            figures_dir=figures_dir,
            alff_map=_find(f"*_space-{XCPD_SPACE}_res-2_stat-alff_boldmap.nii.gz"),
            reho_map=_find(f"*_space-{XCPD_SPACE}_res-2_stat-reho_boldmap.nii.gz"),
            denoised_bold=_find(
                f"*_space-{XCPD_SPACE}_res-2_desc-denoised_bold.nii.gz"
            ),
            denoised_smoothed_bold=_find(
                f"*_space-{XCPD_SPACE}_res-2_desc-denoisedSmoothed_bold.nii.gz"
            ),
            motion_tsv=_find("*_task-rest_motion.tsv"),
            outliers_tsv=_find("*_task-rest_outliers.tsv"),
            design_tsv=_find("*_task-rest_desc-preproc_design.tsv"),
            alff_parcel=_atlas_d("alff", "bold"),
            reho_parcel=_atlas_d("reho", "bold"),
            coverage_parcel=_atlas_d("coverage", "bold"),
            mean_timeseries=_atlas_d("mean", "timeseries"),
            pearson_relmat=_atlas_d("pearsoncorrelation", "relmat"),
        )

    # ------------------------------------------------------------------
    # Coverage table
    # ------------------------------------------------------------------

    def coverage_table(self, pipeline: str | None = None) -> pd.DataFrame:
        """Return a DataFrame summarising output availability.

        Rows are indexed by (subject, session).
        Columns:

        * ``alff_map`` – bool
        * ``reho_map`` – bool
        * ``denoised`` – bool
        * ``motion_tsv`` – bool
        * ``atlases_present`` – list[str] (atlases with mean_timeseries)
        """
        pl = pipeline or self.default_pipeline
        records = []
        for sub in self.list_subjects(pl):
            for ses in self.list_sessions(sub, pl):
                out = self.get(sub, ses, pl)
                records.append(
                    {
                        "subject": sub,
                        "session": ses,
                        "alff_map": out.alff_map is not None,
                        "reho_map": out.reho_map is not None,
                        "denoised": out.denoised_bold is not None,
                        "motion_tsv": out.motion_tsv is not None,
                        "atlases_present": out.list_atlases(),
                    }
                )
        df = pd.DataFrame(records)
        if df.empty:
            return pd.DataFrame(
                columns=["subject", "session", "alff_map", "reho_map",
                         "denoised", "motion_tsv", "atlases_present"]
            ).set_index(["subject", "session"])
        return df.set_index(["subject", "session"])


def discover_custom_volumetric_atlases(
    bids_root: Path,
) -> dict[str, tuple[Path, Path]]:
    """Discover staged 2 mm ``MNI152NLin6Asym`` volumetric dseg atlases.

    Looks under ``<bids_root>/atlases/*/`` for paired files matching::

        <Atlas>_MNI152NLin6Asym_2mm.nii.gz
        <Atlas>_labels.tsv

    Returns ``{atlas_name: (dseg_nifti_path, labels_tsv_path)}``.  Returns an
    empty dict when ``<bids_root>/atlases`` does not exist.
    """
    atlases_root = Path(bids_root) / "atlases"
    if not atlases_root.is_dir():
        return {}
    suffix = f"_{XCPD_SPACE}_2mm.nii.gz"
    found: dict[str, tuple[Path, Path]] = {}
    for dseg_path in sorted(atlases_root.glob(f"*/*{suffix}")):
        if not dseg_path.is_file():
            continue
        atlas_name = dseg_path.name[: -len(suffix)]
        if not atlas_name:
            continue
        labels_path = dseg_path.parent / f"{atlas_name}_labels.tsv"
        if labels_path.is_file():
            found[atlas_name] = (dseg_path, labels_path)
    return found


def discover_atlas_ids(
    bids_root: Path,
    pipeline: str = "fc",
    *,
    discovery: "XcpdDiscovery | None" = None,
    include_custom_volumetric: bool = False,
) -> list[str]:
    """Atlas IDs actually present in XCP-D outputs for *pipeline*.

    The result is the sorted union over every subject/session that has
    ``mean_timeseries`` outputs.  It returns an **empty list** when no outputs
    exist: it never falls back to a hardcoded atlas list, because that would
    claim outputs that are not on disk.

    When ``include_custom_volumetric=True`` and at least one session in
    *pipeline* provides unsmoothed ``denoised_bold`` in ``MNI152NLin6Asym``,
    staged volumetric atlases from :func:`discover_custom_volumetric_atlases`
    (such as ``Shen268``) are merged into the returned list.

    Ambiguous duplicates still raise :class:`AmbiguousXcpdAtlasOutputError`;
    the fail-loud behaviour is not relaxed here.
    """
    root = Path(bids_root)
    disc = discovery or XcpdDiscovery(root, pipeline=pipeline)
    found: set[str] = set()
    has_denoised_bold = False
    for sub in disc.list_subjects(pipeline):
        for ses in disc.list_sessions(sub, pipeline):
            out = disc.get(sub, ses, pipeline)
            found.update(out.list_atlases())
            if include_custom_volumetric and out.denoised_bold is not None:
                has_denoised_bold = True
    if include_custom_volumetric and has_denoised_bold:
        found.update(discover_custom_volumetric_atlases(root).keys())
    return sorted(found)
