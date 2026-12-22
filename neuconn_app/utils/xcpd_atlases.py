"""
Atlas catalog and dataset helpers for XCP-D runs.

XCP-D v26+ ships 16 built-in atlases.  This module catalogues them all, keeps
the historical project-local custom atlases so existing selections still
resolve, and adds the space-validated custom resources recorded in
``neuconn_app/config/atlas_selection.yaml``.

Registration is **availability only**: nothing here changes a default atlas
selection.  The selection roles, the space status and the provenance of every
registered resource live in the YAML file and are documented in
``docs/developer/atlas-selection-protocol.md``.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import nibabel as nib
import numpy as np
import yaml


PROJECT_ATLAS_DATASET_KEY = "longevity"
PROJECT_ATLAS_DATASET_DIRNAME = "xcpd_project_atlases"

#: Single source of truth for registered custom resources and selection roles.
#: Resolved relative to this module so no user path is ever hardcoded.
ATLAS_SELECTION_CONFIG_PATH = (
    Path(__file__).resolve().parent.parent / "config" / "atlas_selection.yaml"
)

#: Label table formats understood by :func:`load_spec_labels`.
LABEL_FORMAT_PAIRS = "pairs"            # legacy: "<name>" line then "<index> ..." line
LABEL_FORMAT_INDEX_NAME = "index_name"  # one "<index><sep><name>" per line
LABEL_FORMAT_TSV = "tsv"                # headered TSV with index/name columns


@dataclass(frozen=True)
class XCPDAtlasSpec:
    atlas_id: str
    label: str
    description: str
    source_type: str  # "builtin" or "custom"
    source_relpath: Optional[str] = None
    label_relpath: Optional[str] = None
    image_suffix: str = "dseg"
    template: str = "MNI152NLin2009cAsym"
    resolution: str = "02"
    # --- optional registration metadata (all defaulted: backwards compatible) --
    label_format: str = LABEL_FORMAT_PAIRS
    label_index_column: str = "index"
    label_name_column: str = "name"
    label_variant_column: Optional[str] = None
    label_variant_value: Optional[str] = None
    label_min_index: int = 1
    n_parcels: Optional[int] = None
    space_status: Optional[str] = None
    role: Optional[str] = None
    provenance: Optional[str] = None
    caveats: Optional[str] = None
    require_consistent_header: bool = False
    grid_shape: Optional[Tuple[int, ...]] = None
    grid_affine: Optional[Tuple[Tuple[float, ...], ...]] = None


# Legacy aliases so old config values still resolve
ATLAS_ALIASES = {
    "DiFuMo256": "LongevityDiFuMo256",
    "difumo256": "LongevityDiFuMo256",
    "Schaefer200x17": "LongevitySchaefer200",
    "Schaefer200x7": "LongevitySchaefer200",
    "Schaefer200_7net": "LongevitySchaefer200",
    "Schaefer400x7": "LongevitySchaefer400",
    "Schaefer400_7net": "LongevitySchaefer400",
}

# ── XCP-D built-in atlas definitions ──────────────────────────────────────
# Ordered by type: 4S (combined cortical+subcortical), cortical, subcortical.

_4S_DESCRIPTION = (
    "Combined Schaefer cortical + CIT168 subcortical + Diedrichsen cerebellar "
    "+ HCP thalamic + amygdala/hippocampus parcels.  Shipped with XCP-D."
)

XCPD_BUILTIN_ATLASES: Dict[str, XCPDAtlasSpec] = {}
for _n_parcels in (156, 256, 356, 456, 556, 656, 756, 856, 956, 1056):
    _schaefer_n = _n_parcels - 56  # 56 subcortical parcels in every 4S variant
    _id = f"4S{_n_parcels}Parcels"
    XCPD_BUILTIN_ATLASES[_id] = XCPDAtlasSpec(
        atlas_id=_id,
        label=f"4S {_n_parcels} (Schaefer {_schaefer_n} + subcortical)",
        description=f"Schaefer {_schaefer_n} cortical parcels (7-network) + 56 subcortical. {_4S_DESCRIPTION}",
        source_type="builtin",
    )

XCPD_BUILTIN_ATLASES.update({
    "Glasser": XCPDAtlasSpec(
        atlas_id="Glasser",
        label="Glasser 360 (cortical)",
        description="HCP Multi-Modal Parcellation (MMP1.0) — 360 cortical areas. Shipped with XCP-D.",
        source_type="builtin",
    ),
    "Gordon": XCPDAtlasSpec(
        atlas_id="Gordon",
        label="Gordon 333 (cortical)",
        description="Gordon 333 cortical parcellation based on resting-state boundary maps. Shipped with XCP-D.",
        source_type="builtin",
    ),
    "HCP": XCPDAtlasSpec(
        atlas_id="HCP",
        label="HCP (subcortical)",
        description="CIFTI subcortical parcellation from the HCP. Shipped with XCP-D.",
        source_type="builtin",
    ),
    "MIDB": XCPDAtlasSpec(
        atlas_id="MIDB",
        label="MIDB",
        description="MIDB precision functional atlas. Shipped with XCP-D.",
        source_type="builtin",
    ),
    "MyersLabonte": XCPDAtlasSpec(
        atlas_id="MyersLabonte",
        label="Myers-Labonté",
        description="Myers-Labonté infant parcellation. Shipped with XCP-D.",
        source_type="builtin",
    ),
    "Tian": XCPDAtlasSpec(
        atlas_id="Tian",
        label="Tian (subcortical)",
        description="Tian subcortical atlas. Shipped with XCP-D.",
        source_type="builtin",
    ),
})


#: Historical project-local custom atlases.  Kept exactly as before so existing
#: selections and staged datasets keep resolving.
LEGACY_PROJECT_CUSTOM_ATLASES: Dict[str, XCPDAtlasSpec] = {
    "LongevityDiFuMo256": XCPDAtlasSpec(
        atlas_id="LongevityDiFuMo256",
        label="DiFuMo 256 (project atlas)",
        description="Project-local DiFuMo 256 atlas sourced from atlases/difumo256_4D.nii.",
        source_type="custom",
        source_relpath="difumo256_4D.nii",
        label_relpath="difumo256.txt",
        image_suffix="probseg",
    ),
    "LongevitySchaefer200": XCPDAtlasSpec(
        atlas_id="LongevitySchaefer200",
        label="Schaefer 200 / 7 networks (project atlas)",
        description="Project-local Schaefer 200 parcel atlas. Consider using built-in 4S256Parcels instead.",
        source_type="custom",
        source_relpath="schaefer200_7net.nii",
        label_relpath="schaefer200_7net.txt",
    ),
    "LongevitySchaefer400": XCPDAtlasSpec(
        atlas_id="LongevitySchaefer400",
        label="Schaefer 400 / 7 networks (project atlas)",
        description="Project-local Schaefer 400 parcel atlas. Consider using built-in 4S456Parcels instead.",
        source_type="custom",
        source_relpath="schaefer400_7net.nii",
        label_relpath="schaefer400_7net.txt",
    ),
    "LongevitySchaeferTian200S2": XCPDAtlasSpec(
        atlas_id="LongevitySchaeferTian200S2",
        label="Schaefer-Tian S2 200 (project atlas)",
        description="Combined Schaefer-Tian S2 in MNI152NLin6Asym. Consider using built-in 4S256Parcels instead.",
        source_type="custom",
        source_relpath="tian/Schaefer2018_200Parcels_7Networks_order_Tian_Subcortex_S2_MNI152NLin6Asym_2mm.nii.gz",
        label_relpath="tian/Schaefer2018_200Parcels_7Networks_order_Tian_Subcortex_S2_label.txt",
        template="MNI152NLin6Asym",
    ),
    "LongevitySchaeferTian400S2": XCPDAtlasSpec(
        atlas_id="LongevitySchaeferTian400S2",
        label="Schaefer-Tian S2 400 (project atlas)",
        description="Combined Schaefer-Tian S2 in MNI152NLin6Asym. Consider using built-in 4S456Parcels instead.",
        source_type="custom",
        source_relpath="tian/Schaefer2018_400Parcels_7Networks_order_Tian_Subcortex_S2_MNI152NLin6Asym_2mm.nii.gz",
        label_relpath="tian/Schaefer2018_400Parcels_7Networks_order_Tian_Subcortex_S2_label.txt",
        template="MNI152NLin6Asym",
    ),
}


def recommended_xcpd_atlases() -> List[str]:
    """Practical default subset of built-in atlases for NeuConn runs."""
    return ["4S256Parcels", "4S456Parcels", "Glasser", "Gordon", "Tian"]


def all_builtin_atlas_ids() -> List[str]:
    """All 16 XCP-D built-in atlas IDs (XCP-D's own default)."""
    return list(XCPD_BUILTIN_ATLASES.keys())


# ── registration config ────────────────────────────────────────────────────

_ATLAS_SELECTION_CACHE: Dict[Tuple[str, float], Dict[str, Any]] = {}


def load_atlas_selection(path: Optional[Path] = None) -> Dict[str, Any]:
    """Load ``atlas_selection.yaml``.

    Returns an empty mapping when the file is absent so a deployment without the
    registration file keeps the previous catalog.  The result is cached on
    (path, mtime) so repeated catalog builds do not re-read the file.
    """
    config_path = Path(path) if path is not None else ATLAS_SELECTION_CONFIG_PATH
    if not config_path.is_file():
        return {}
    key = (str(config_path), config_path.stat().st_mtime)
    cached = _ATLAS_SELECTION_CACHE.get(key)
    if cached is not None:
        return cached
    with config_path.open() as fh:
        payload = yaml.safe_load(fh) or {}
    if not isinstance(payload, dict):
        raise ValueError(f"{config_path} must contain a mapping at the top level")
    _ATLAS_SELECTION_CACHE[key] = payload
    return payload


def _spec_from_entry(entry: Dict[str, Any], config_path: Path) -> XCPDAtlasSpec:
    try:
        atlas_id = str(entry["atlas_id"]).strip()
        source_relpath = str(entry["source_relpath"]).strip()
    except KeyError as exc:  # pragma: no cover - config authoring error
        raise ValueError(f"{config_path}: registered atlas is missing {exc}") from exc
    if not atlas_id or not source_relpath:
        raise ValueError(f"{config_path}: registered atlas needs atlas_id and source_relpath")
    if Path(source_relpath).is_absolute() or ".." in Path(source_relpath).parts:
        raise ValueError(
            f"{config_path}: source_relpath must be relative to the atlases directory: "
            f"{source_relpath}"
        )
    label_relpath = entry.get("label_relpath")
    if label_relpath:
        label_relpath = str(label_relpath).strip()
        if Path(label_relpath).is_absolute() or ".." in Path(label_relpath).parts:
            raise ValueError(
                f"{config_path}: label_relpath must be relative to the atlases directory: "
                f"{label_relpath}"
            )
    label_format = str(entry.get("label_format", LABEL_FORMAT_PAIRS))
    if label_format not in (LABEL_FORMAT_PAIRS, LABEL_FORMAT_INDEX_NAME, LABEL_FORMAT_TSV):
        raise ValueError(f"{config_path}: unknown label_format {label_format!r} for {atlas_id}")
    n_parcels = entry.get("n_parcels")

    grid_shape: Optional[Tuple[int, ...]] = None
    grid_affine: Optional[Tuple[Tuple[float, ...], ...]] = None
    fingerprint = entry.get("grid_fingerprint")
    if fingerprint is not None:
        if not isinstance(fingerprint, dict):
            raise ValueError(f"{config_path}: grid_fingerprint must be a mapping for {atlas_id}")
        raw_shape = fingerprint.get("shape")
        raw_affine = fingerprint.get("affine")
        if raw_shape is None or raw_affine is None:
            raise ValueError(
                f"{config_path}: grid_fingerprint needs both 'shape' and 'affine' for {atlas_id}"
            )
        grid_shape = tuple(int(v) for v in raw_shape)
        grid_affine = tuple(tuple(float(v) for v in row) for row in raw_affine)
        if len(grid_shape) != 3 or len(grid_affine) != 4 or any(len(r) != 4 for r in grid_affine):
            raise ValueError(
                f"{config_path}: grid_fingerprint must be a 3-length shape and a 4x4 affine "
                f"for {atlas_id}"
            )

    return XCPDAtlasSpec(
        atlas_id=atlas_id,
        label=str(entry.get("label", atlas_id)),
        description=str(entry.get("description", "")),
        source_type="custom",
        source_relpath=source_relpath,
        label_relpath=label_relpath or None,
        image_suffix=str(entry.get("image_suffix", "dseg")),
        template=str(entry.get("template", "MNI152NLin2009cAsym")),
        resolution=str(entry.get("resolution", "02")),
        label_format=label_format,
        label_index_column=str(entry.get("label_index_column", "index")),
        label_name_column=str(entry.get("label_name_column", "name")),
        label_variant_column=entry.get("label_variant_column") or None,
        label_variant_value=entry.get("label_variant_value") or None,
        label_min_index=int(entry.get("label_min_index", 1)),
        n_parcels=int(n_parcels) if n_parcels is not None else None,
        space_status=entry.get("space_status") or None,
        role=entry.get("role") or None,
        provenance=json.dumps(entry.get("provenance"), sort_keys=True)
        if entry.get("provenance") is not None
        else None,
        caveats=entry.get("caveats") or None,
        require_consistent_header=bool(entry.get("require_consistent_header", False)),
        grid_shape=grid_shape,
        grid_affine=grid_affine,
    )


def registered_custom_atlas_specs(path: Optional[Path] = None) -> Dict[str, XCPDAtlasSpec]:
    """Custom atlases registered in ``atlas_selection.yaml``.

    Raises when a registered ID collides with a built-in or a legacy project
    atlas: a registration must never silently shadow an existing entry.
    """
    config_path = Path(path) if path is not None else ATLAS_SELECTION_CONFIG_PATH
    payload = load_atlas_selection(config_path)
    specs: Dict[str, XCPDAtlasSpec] = {}
    for entry in payload.get("registered_custom_atlases", []) or []:
        spec = _spec_from_entry(entry, config_path)
        if spec.atlas_id in XCPD_BUILTIN_ATLASES:
            raise ValueError(
                f"{config_path}: {spec.atlas_id} collides with an XCP-D built-in atlas"
            )
        if spec.atlas_id in LEGACY_PROJECT_CUSTOM_ATLASES:
            raise ValueError(
                f"{config_path}: {spec.atlas_id} collides with a legacy project atlas"
            )
        if spec.atlas_id in specs:
            raise ValueError(f"{config_path}: {spec.atlas_id} is registered twice")
        specs[spec.atlas_id] = spec
    return specs


def blocked_atlas_selection_entries(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Resources that are deliberately **not** registered, with their reasons."""
    payload = load_atlas_selection(path)
    entries = payload.get("not_registered", []) or []
    return [dict(entry) for entry in entries]


def get_xcpd_atlas_catalog(config: Dict) -> Dict[str, XCPDAtlasSpec]:
    """Return the full atlas catalog: built-in + project-local + registered."""
    catalog: Dict[str, XCPDAtlasSpec] = {}
    catalog.update(XCPD_BUILTIN_ATLASES)
    catalog.update(LEGACY_PROJECT_CUSTOM_ATLASES)
    catalog.update(registered_custom_atlas_specs())
    return catalog


def normalize_xcpd_atlas_selection(atlas_ids: Optional[Iterable[str]]) -> List[str]:
    normalized: List[str] = []
    for atlas_id in atlas_ids or []:
        text = str(atlas_id).strip()
        if not text:
            continue
        mapped = ATLAS_ALIASES.get(text, text)
        if mapped not in normalized:
            normalized.append(mapped)
    return normalized


def atlas_option_ids(config: Dict, current_values: Optional[Iterable[str]] = None) -> List[str]:
    catalog_ids = list(get_xcpd_atlas_catalog(config).keys())
    current_ids = normalize_xcpd_atlas_selection(current_values)
    for atlas_id in current_ids:
        if atlas_id not in catalog_ids:
            catalog_ids.append(atlas_id)
    return catalog_ids


def format_xcpd_atlas_label(config: Dict, atlas_id: str) -> str:
    spec = get_xcpd_atlas_catalog(config).get(atlas_id)
    if not spec:
        return atlas_id
    tag = "🔧" if spec.source_type == "custom" else "📦"
    return f"{tag} {spec.label}"


def missing_xcpd_atlas_resources(config: Dict, atlas_ids: Optional[Iterable[str]]) -> List[Path]:
    catalog = get_xcpd_atlas_catalog(config)
    atlases_dir = Path(config["paths"]["atlases_dir"])
    missing: List[Path] = []
    for atlas_id in normalize_xcpd_atlas_selection(atlas_ids):
        spec = catalog.get(atlas_id)
        if spec is None or spec.source_type != "custom":
            continue
        for relpath in (spec.source_relpath, spec.label_relpath):
            if not relpath:
                continue
            candidate = atlases_dir / relpath
            if not candidate.exists():
                missing.append(candidate)
    return missing


def build_xcpd_atlas_status_rows(
    config: Dict,
    atlas_ids: Optional[Iterable[str]],
) -> List[Dict[str, str]]:
    catalog = get_xcpd_atlas_catalog(config)
    atlases_dir = Path(config["paths"]["atlases_dir"])
    rows: List[Dict[str, str]] = []
    for atlas_id in normalize_xcpd_atlas_selection(atlas_ids):
        spec = catalog.get(atlas_id)
        if spec is None:
            rows.append(
                {
                    "Atlas": atlas_id,
                    "Source": "Unknown",
                    "Status": "Uncatalogued",
                    "Local file": "-",
                }
            )
            continue
        local_file = "-"
        status = "Built-in"
        if spec.source_type == "custom":
            local_path = atlases_dir / str(spec.source_relpath)
            local_file = str(local_path)
            status = "Ready" if local_path.exists() else "Missing"
        rows.append(
            {
                "Atlas": spec.label,
                "Source": spec.source_type,
                "Status": status,
                "Local file": local_file,
            }
        )
    return rows


def custom_xcpd_atlas_ids(config: Dict, atlas_ids: Optional[Iterable[str]]) -> List[str]:
    catalog = get_xcpd_atlas_catalog(config)
    return [
        atlas_id
        for atlas_id in normalize_xcpd_atlas_selection(atlas_ids)
        if catalog.get(atlas_id) and catalog[atlas_id].source_type == "custom"
    ]


def local_xcpd_atlas_dataset_path(config: Dict) -> Path:
    return Path(config["paths"]["atlases_dir"]) / PROJECT_ATLAS_DATASET_DIRNAME


def remote_xcpd_atlas_dataset_path(remote_base: str) -> str:
    return str(Path(remote_base) / "atlases" / PROJECT_ATLAS_DATASET_DIRNAME)


# ── label loading ──────────────────────────────────────────────────────────

def _full_suffix(path: Path) -> str:
    return "".join(path.suffixes)


def _load_labels(label_path: Path) -> List[Dict[str, str]]:
    """Legacy parser: ``<name>`` line followed by an ``<index> ...`` line."""
    lines = [line.strip() for line in label_path.read_text(errors="ignore").splitlines() if line.strip()]
    labels: List[Dict[str, str]] = []
    idx = 0
    while idx < len(lines):
        current = lines[idx]
        next_line = lines[idx + 1] if idx + 1 < len(lines) else ""
        parts = next_line.split()
        if parts and parts[0].isdigit():
            labels.append({"index": parts[0], "name": current})
            idx += 2
            continue
        labels.append({"index": str(len(labels) + 1), "name": current})
        idx += 1
    return labels


def _load_labels_index_name(label_path: Path, min_index: int = 1) -> List[Dict[str, str]]:
    """Parse ``<index><whitespace><name>`` lines (no header)."""
    labels: List[Dict[str, str]] = []
    for line in label_path.read_text(errors="ignore").splitlines():
        text = line.strip()
        if not text:
            continue
        parts = text.split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            raise ValueError(f"{label_path}: expected '<index> <name>' lines, got {text!r}")
        index = int(parts[0])
        if index < min_index:
            continue
        labels.append({"index": str(index), "name": parts[1].strip()})
    return labels


def _load_labels_tsv(
    label_path: Path,
    index_column: str,
    name_column: str,
    variant_column: Optional[str] = None,
    variant_value: Optional[str] = None,
    min_index: int = 1,
) -> List[Dict[str, str]]:
    """Parse a headered TSV label table (optionally filtered by a variant)."""
    with label_path.open(newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        fieldnames = reader.fieldnames or []
        for column in (index_column, name_column):
            if column not in fieldnames:
                raise ValueError(f"{label_path}: missing column {column!r} (has {fieldnames})")
        if variant_column and variant_column not in fieldnames:
            raise ValueError(f"{label_path}: missing variant column {variant_column!r}")
        labels: List[Dict[str, str]] = []
        for row in reader:
            if variant_column:
                if variant_value is None:
                    raise ValueError(f"{label_path}: variant column requires a variant value")
                if (row.get(variant_column) or "").strip() != variant_value:
                    continue
            raw_index = (row.get(index_column) or "").strip()
            if not raw_index.isdigit():
                raise ValueError(f"{label_path}: non-integer index {raw_index!r}")
            index = int(raw_index)
            if index < min_index:
                continue
            name = (row.get(name_column) or "").strip()
            if not name:
                raise ValueError(f"{label_path}: empty name for index {index}")
            labels.append({"index": str(index), "name": name})
    return labels


def load_spec_labels(spec: XCPDAtlasSpec, label_path: Path) -> List[Dict[str, str]]:
    """Load the label table for *spec* using its declared format."""
    if spec.label_format == LABEL_FORMAT_PAIRS:
        labels = _load_labels(label_path)
    elif spec.label_format == LABEL_FORMAT_INDEX_NAME:
        labels = _load_labels_index_name(label_path, min_index=spec.label_min_index)
    elif spec.label_format == LABEL_FORMAT_TSV:
        labels = _load_labels_tsv(
            label_path,
            index_column=spec.label_index_column,
            name_column=spec.label_name_column,
            variant_column=spec.label_variant_column,
            variant_value=spec.label_variant_value,
            min_index=spec.label_min_index,
        )
    else:  # pragma: no cover - guarded by _spec_from_entry
        raise ValueError(f"Unknown label_format {spec.label_format!r} for {spec.atlas_id}")
    return labels


# ── resource validation ────────────────────────────────────────────────────

def file_sha256(path: Path) -> str:
    """sha256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def spec_provenance(spec: XCPDAtlasSpec) -> Dict[str, Any]:
    """The registration's provenance mapping (empty when none is declared)."""
    if not spec.provenance:
        return {}
    try:
        payload = json.loads(spec.provenance)
    except (TypeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _verify_declared_checksums(spec: XCPDAtlasSpec, source_path: Path, label_path: Path) -> None:
    """Recompute and compare the checksums the registration declares."""
    provenance = spec_provenance(spec)
    for key, path in (("source_sha256", source_path), ("label_sha256", label_path)):
        expected = provenance.get(key)
        if not expected:
            continue
        actual = file_sha256(path)
        if actual != str(expected):
            raise ValueError(
                f"{spec.atlas_id}: {key} mismatch for {path} — declared {expected}, "
                f"found {actual}; the registered resource changed on disk"
            )


def _volume_label_indices(image: "nib.spatialimages.SpatialImage") -> List[int]:
    data = np.asanyarray(image.dataobj)
    if data.ndim == 4 and data.shape[3] == 1:
        data = data[..., 0]
    if data.ndim != 3:
        raise ValueError(f"expected a 3-D label volume, got shape {data.shape}")
    values = np.unique(data)
    return [int(v) for v in values if v != 0]


def validate_atlas_spec_resources(
    spec: XCPDAtlasSpec,
    source_path: Path,
    label_path: Path,
) -> List[Dict[str, str]]:
    """Validate a custom atlas resource before it is staged.

    Checks, in order:

    * the checksums declared in the registration provenance match the files on
      disk (recomputed, never trusted);
    * the label table parses and (when declared) has exactly ``n_parcels`` rows;
    * label indices are unique and contiguous from ``label_min_index``;
    * the volume header is not ambiguous (qform must not contradict sform) when
      ``require_consistent_header`` is set;
    * the volume grid equals the declared ``grid_fingerprint`` (shape + affine)
      when one is declared;
    * the volume's non-zero label set equals the label table's index set.

    Returns the parsed labels so the caller does not have to read them twice.
    """
    _verify_declared_checksums(spec, source_path, label_path)

    labels = load_spec_labels(spec, label_path)

    # Strict index/count checks only apply to registrations that declare a parcel
    # count, so the historical project atlases keep their previous behaviour.
    strict = spec.n_parcels is not None
    indices = [int(row["index"]) for row in labels]
    if strict:
        if len(set(indices)) != len(indices):
            raise ValueError(f"{spec.atlas_id}: duplicate label indices in {label_path}")
        ordered = sorted(indices)
        if ordered and ordered != list(range(ordered[0], ordered[0] + len(ordered))):
            raise ValueError(f"{spec.atlas_id}: label indices are not contiguous in {label_path}")
        if len(labels) != spec.n_parcels:
            raise ValueError(
                f"{spec.atlas_id}: expected {spec.n_parcels} labels, found {len(labels)} "
                f"in {label_path}"
            )

    image = nib.load(str(source_path))
    header = image.header
    if spec.require_consistent_header:
        qform, sform = header.get_qform(), header.get_sform()
        if not np.allclose(qform, sform, atol=1e-6):
            raise ValueError(
                f"{spec.atlas_id}: ambiguous header in {source_path} — qform contradicts "
                f"sform (qform_code={int(header['qform_code'])}, "
                f"sform_code={int(header['sform_code'])}); use a header-validated derivative"
            )

    if spec.n_parcels is not None:
        volume_indices = _volume_label_indices(image)
        if sorted(volume_indices) != sorted(indices):
            missing = sorted(set(indices) - set(volume_indices))
            extra = sorted(set(volume_indices) - set(indices))
            raise ValueError(
                f"{spec.atlas_id}: volume labels and label table disagree for {source_path} "
                f"(only in table: {missing[:10]}; only in volume: {extra[:10]})"
            )

    if spec.grid_shape is not None:
        actual_shape = tuple(int(v) for v in image.shape[:3])
        if actual_shape != tuple(spec.grid_shape):
            raise ValueError(
                f"{spec.atlas_id}: grid shape mismatch for {source_path} — declared "
                f"{tuple(spec.grid_shape)}, found {actual_shape}"
            )
    if spec.grid_affine is not None:
        expected_affine = np.array(spec.grid_affine, dtype=float)
        if not np.allclose(image.affine, expected_affine, atol=1e-4):
            raise ValueError(
                f"{spec.atlas_id}: grid affine mismatch for {source_path} — declared "
                f"{expected_affine.tolist()}, found {np.asarray(image.affine).tolist()}"
            )

    return labels


# ── staging ────────────────────────────────────────────────────────────────

def _atlas_file_pattern(atlas_id: str) -> "re.Pattern[str]":
    """Match any dataset filename that belongs to *atlas_id*.

    The trailing delimiter keeps an ID from matching a longer ID that starts
    with it (``…S3`` must not match ``…S30``).
    """
    return re.compile(r"(?:^|_)atlas-" + re.escape(atlas_id) + r"(?:_|\.)")


def prune_stale_atlas_files(
    dataset_root: Path,
    atlas_id: str,
    expected_relpaths: Sequence[str],
) -> List[Path]:
    """Delete dataset files that belong to *atlas_id* but are not expected.

    A template or resolution change would otherwise leave a second image for the
    same atlas ID in the dataset.  Only files inside *dataset_root* whose name
    belongs to *atlas_id* are considered; files of other atlases are untouched.
    Returns the removed paths.
    """
    if not dataset_root.is_dir():
        return []
    pattern = _atlas_file_pattern(atlas_id)
    expected = {Path(rel) for rel in expected_relpaths}
    removed: List[Path] = []
    for path in sorted(dataset_root.rglob("*")):
        if not path.is_file():
            continue
        relpath = path.relative_to(dataset_root)
        if relpath in expected:
            continue
        if not pattern.search(path.name):
            continue
        path.unlink()
        removed.append(path)

    # Drop directories that only held pruned files, so a stale template
    # directory cannot survive an empty-handed rename.
    for path in sorted({p.parent for p in removed}, reverse=True):
        if path == dataset_root:
            continue
        try:
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()
        except OSError:  # pragma: no cover - best effort
            pass
    return removed


def _stage_image(source_path: Path, dest_path: Path) -> None:
    """Stage *source_path* at *dest_path*, comparing content, never mtime.

    A staged file is replaced when its bytes differ from what staging the source
    produces, so a stale staged image is repaired even when its mtime is newer
    than the source's.
    """
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".staging-{dest_path.name}")
    if _full_suffix(source_path) == ".nii.gz":
        # Byte-exact copy: a re-save could rewrite a validated header.
        shutil.copyfile(source_path, tmp_path)
    else:
        nib.save(nib.load(str(source_path)), str(tmp_path))

    staged_digest = file_sha256(tmp_path)
    if dest_path.exists() and file_sha256(dest_path) == staged_digest:
        tmp_path.unlink()
        return
    tmp_path.replace(dest_path)


def ensure_xcpd_atlas_dataset(
    config: Dict,
    atlas_ids: Optional[Iterable[str]],
) -> Optional[Path]:
    """Stage the selected custom atlases as an XCP-D atlas dataset.

    Every selected resource is resolved and validated **before** the dataset
    root is created or any file is written, so a failure on the second atlas
    leaves no first-atlas output behind.
    """
    selected_custom_ids = custom_xcpd_atlas_ids(config, atlas_ids)
    if not selected_custom_ids:
        return None

    catalog = get_xcpd_atlas_catalog(config)
    atlases_dir = Path(config["paths"]["atlases_dir"])
    dataset_root = local_xcpd_atlas_dataset_path(config)

    # ── phase 1: resolve + validate everything, write nothing ──────────────
    plans: List[Tuple[XCPDAtlasSpec, Path, Path, List[Dict[str, str]]]] = []
    for atlas_id in selected_custom_ids:
        spec = catalog[atlas_id]
        source_path = atlases_dir / str(spec.source_relpath)
        label_path = atlases_dir / str(spec.label_relpath)
        if not source_path.exists():
            raise FileNotFoundError(f"Missing XCP-D atlas file: {source_path}")
        if not label_path.exists():
            raise FileNotFoundError(f"Missing XCP-D atlas labels: {label_path}")
        labels = validate_atlas_spec_resources(spec, source_path, label_path)
        plans.append((spec, source_path, label_path, labels))

    # ── phase 2: write ─────────────────────────────────────────────────────
    dataset_root.mkdir(parents=True, exist_ok=True)

    dataset_description = {
        "Name": "Longevity XCP-D atlas dataset",
        "BIDSVersion": "1.8.0",
        "DatasetType": "derivative",
    }
    with open(dataset_root / "dataset_description.json", "w") as f:
        json.dump(dataset_description, f, indent=2, sort_keys=True)

    staged: List[Tuple[XCPDAtlasSpec, Path, str, List[Dict[str, str]]]] = []
    for spec, source_path, _label_path, labels in plans:
        stem = (
            f"tpl-{spec.template}_atlas-{spec.atlas_id}_res-{spec.resolution}_{spec.image_suffix}"
        )
        template_dir = dataset_root / f"tpl-{spec.template}"
        # Always stage as .nii.gz so XCP-D can read/resample without compression
        # errors.
        image_name = f"{stem}.nii.gz"
        expected = [
            str(Path(f"tpl-{spec.template}") / image_name),
            str(Path(f"tpl-{spec.template}") / f"{stem}.tsv"),
            str(Path(f"tpl-{spec.template}") / f"{stem}.json"),
            f"atlas-{spec.atlas_id}_description.json",
        ]
        prune_stale_atlas_files(dataset_root, spec.atlas_id, expected)
        staged.append((spec, source_path, stem, labels))

    for spec, source_path, stem, labels in staged:
        template_dir = dataset_root / f"tpl-{spec.template}"
        template_dir.mkdir(parents=True, exist_ok=True)
        _stage_image(source_path, template_dir / f"{stem}.nii.gz")
        _write_label_tsv(template_dir / f"{stem}.tsv", labels)
        _write_sidecar_json(template_dir / f"{stem}.json", spec)
        _write_sidecar_json(dataset_root / f"atlas-{spec.atlas_id}_description.json", spec)

    return dataset_root


def atlas_cli_dataset_args(
    config: Dict,
    atlas_ids: Optional[Iterable[str]],
    dataset_root: Optional[str] = None,
) -> List[str]:
    if not custom_xcpd_atlas_ids(config, atlas_ids):
        return []
    root = dataset_root or str(local_xcpd_atlas_dataset_path(config))
    return ["--datasets", f"{PROJECT_ATLAS_DATASET_KEY}={root}"]


def _write_label_tsv(output_path: Path, labels: List[Dict[str, str]]) -> None:
    with open(output_path, "w") as f:
        f.write("index\tname\n")
        for row in labels:
            name = str(row["name"]).replace("\t", " ").strip()
            f.write(f"{row['index']}\t{name}\n")


def _write_sidecar_json(output_path: Path, spec: XCPDAtlasSpec) -> None:
    payload: Dict[str, Any] = {
        "Name": spec.atlas_id,
        "Description": spec.description,
    }
    optional = {
        "Template": spec.template,
        "Resolution": spec.resolution,
        "SpaceStatus": spec.space_status,
        "Role": spec.role,
        "Provenance": spec.provenance,
        "Caveats": spec.caveats,
        "NumberOfParcels": spec.n_parcels,
    }
    for key, value in optional.items():
        if value is not None:
            payload[key] = value
    with open(output_path, "w") as f:
        json.dump(payload, f, indent=2, sort_keys=True)
