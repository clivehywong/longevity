#!/usr/bin/env python3
"""Package one discrete atlas volume as a BIDS-Atlas dataset on a target grid.

The tool is deliberately generic and fail-closed.  It never guesses a path, a
template space or a resampling strategy, it never falls back to an affine-only
resample between two different templates, and it writes **nothing** unless every
check passes.  All work happens in a temporary staging directory; the finished
atlas directory is moved into place only at the very end.

What it produces (inside ``--output-root``)::

    dataset_description.json                              DatasetType "atlas"
    atlas-<id>/
        atlas-<id>_space-<space>_res-<res>_dseg.nii.gz    integer labels
        atlas-<id>_space-<space>_res-<res>_dseg.json      sidecar
        atlas-<id>_space-<space>_res-<res>_dseg.tsv       index + label
        atlas-<id>_description.json                       BIDS-Atlas metadata
        packaging_manifest.json                           provenance + checks

Method resolution (never negotiable in the cross-template case):

* same template space **and** identical grid  -> ``identity`` (the label values are
  copied verbatim, with no interpolation; the output file itself is rewritten
  with the reference affine, the reference-derived xform codes and an unsigned
  integer dtype, so it is **not** byte-identical to the source);
* same template space, different grid          -> ``world-affine-nearest``
  (world-affine nearest neighbour, order 0);
* different template space (e.g. MNI152NLin6Asym -> MNI152NLin2009cAsym) ->
  ``ants-nearest-neighbor`` with an explicitly supplied **nonlinear**
  transform; missing transform, affine-only transform, transform that does not
  target the reference grid, or a missing ``antsApplyTransforms`` all refuse.

Nothing here validates QSIRecon itself: the tool packages files, it does not run
QSIRecon and it does not read any QSIRecon output.

Fail-closed guards added in 1.0.1 (each refuses with **no** output written):

* negative label-table indices are refused unconditionally, including under
  ``--allow-empty-labels`` (index 0 stays background, parcels must be positive);
* an ITK affine rotation centre must be exactly three numeric values - a
  missing, short, long or non-numeric centre is refused instead of being
  silently replaced by zeros;
* a NIfTI displacement-field transform must have an unambiguous header **and**
  needs the explicit ``--acknowledge-itk-displacement-vector-convention`` flag,
  because the vector convention is not encoded in a NIfTI header;
* the output xform code must be 1, 2 or 3;
* placeholder licences (``UNRESOLVED``, ``unknown``, ``N/A``, ``none``,
  ``TODO``, empty) are refused unless ``--allow-unresolved-license`` is given,
  and the override is recorded as ``license_status: unresolved_override``.

Fail-closed guards added in 1.0.2 (each refuses with **no** output written):

* the NIfTI-only ``--acknowledge-itk-displacement-vector-convention``
  acknowledgement is **refused** when it is irrelevant - i.e. when no
  ``--transform`` was given at all, or when the transform is an HDF5 ITK
  transform.  Nothing in the manifest or the summary may claim a NIfTI
  displacement-vector acknowledgement for a run that has no NIfTI warp;
* an ITK affine component must carry **exactly twelve** parameters.  A shorter
  vector was already refused; a **longer** one used to be silently truncated to
  its first twelve values, so any other count is now refused too.  The rotation
  centre rules (exactly three finite values) and the ``F @ M @ F`` conversion
  are unchanged.

Relocation-safe references added in 1.0.3 (a pack no longer carries a path that
only resolves on the machine that produced it):

* the dseg sidecar ``SpatialReference`` is a **stable TemplateFlow URI** naming
  the template that defines the resolved reference space at the resolved
  resolution, taken from a table whose entries were verified upstream.  A
  space/resolution pair that is not in that table is **refused** rather than
  guessed, unless the caller states the URI explicitly with
  ``--spatial-reference-uri``;
* the dseg sidecar ``Sources`` lists ``packaging_manifest.json`` - a
  pack-relative file that really travels with the pack - followed by any
  upstream URI given with ``--source-uri``.  A machine-local path, a ``file:``
  URI or a bare relative path is refused in either key;
* every path in the manifest that points **inside** the pack (``outputs`` and
  ``dataset_description``) is now relative to the directory that contains the
  manifest, so the manifest stays true after the pack is copied.  The original
  machine-local **input** paths and their checksums stay in the manifest, and
  only there, as provenance.

Nothing in 1.0.3 changes the voxels, the method resolution, the guards or the
``qsirecon_execution_validated`` claim, and nothing here rewrites a pack that
an earlier version produced.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import nibabel as nib
import numpy as np
from nibabel.processing import resample_from_to

SCRIPT_NAME = "package_qsirecon_atlas.py"
SCRIPT_VERSION = "1.0.3"
BIDS_VERSION = "1.9.0"

# The only NIfTI xform codes an output may carry.  0 (unknown), 4 (MNI_152) and
# anything above 3 are refused: downstream readers disagree about what they mean
# for a packaged atlas, so the tool never writes one.
ALLOWED_OUTPUT_XFORM_CODES = (1, 2, 3)

# Licence values that are placeholders rather than statements.  Compared against
# the whole value and against its first token, after stripping and casefolding.
# A licence that merely *mentions* an unresolved component inside a prose
# sentence is not a placeholder and is not matched here.
UNRESOLVED_LICENSE_TOKENS = frozenset({
    "unresolved",
    "unknown",
    "n/a",
    "na",
    "none",
    "todo",
    "tbd",
    "null",
    "-",
    "?",
    "??",
})

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_REFUSED = 3

METHOD_AUTO = "auto"
METHOD_IDENTITY = "identity"
METHOD_WORLD_AFFINE = "world-affine-nearest"
METHOD_ANTS_NN = "ants-nearest-neighbor"
METHODS = (METHOD_AUTO, METHOD_IDENTITY, METHOD_WORLD_AFFINE, METHOD_ANTS_NN)

# Spaces that share one world coordinate system.  Anything not listed here is
# unknown and therefore refuses: an unknown space cannot be packaged safely.
SPACE_CLASS: dict[str, str] = {
    "MNI152NLin6Asym": "MNI152NLin6Asym",
    # Diedrichsen cerebellar-only crop of the full-brain NLin6 template: same
    # world space, different voxel sampling.
    "MNI152NLin6AsymC": "MNI152NLin6Asym",
    "MNI152NLin6Sym": "MNI152NLin6Sym",
    "MNI152NLin2009aAsym": "MNI152NLin2009aAsym",
    "MNI152NLin2009aSym": "MNI152NLin2009aSym",
    "MNI152NLin2009bAsym": "MNI152NLin2009bAsym",
    "MNI152NLin2009bSym": "MNI152NLin2009bSym",
    "MNI152NLin2009cAsym": "MNI152NLin2009cAsym",
    "MNI152NLin2009cSym": "MNI152NLin2009cSym",
    # Diedrichsen cerebellar-only crop of the 2009c symmetric template.
    "MNI152NLin2009cSymC": "MNI152NLin2009cSym",
}

# Tokens that name a template family but not a template.  They are refused
# explicitly so the message says what to do instead of silently guessing.
AMBIGUOUS_SPACES = {
    "MNI",
    "MNI152",
    "MNISym",
    "MNI152NLin6",
    "MNI152NLin2009a",
    "MNI152NLin2009b",
    "MNI152NLin2009c",
}

NONLINEAR_TRANSFORM_MARKERS = ("displacementfield", "bspline", "warp", "velocityfield")
AFFINE_ONLY_EXTENSIONS = (".mat", ".txt", ".aff", ".tfm", ".xfm")

BIDS_LABEL_RE = re.compile(r"^[A-Za-z0-9]+$")

CLAIMS = {
    "qsirecon_execution_validated": False,
    "qsirecon_output_inspected": False,
    "statement": (
        "This tool packages an atlas volume onto an explicitly supplied reference grid. "
        "QSIRecon was not run, no QSIRecon output was read and no QSIRecon version was "
        "checked. Grid, header and label-set agreement with the supplied reference was "
        "validated; anatomical correctness of the resampled labels was not."
    ),
}


class PackagingRefused(RuntimeError):
    """Raised whenever packaging must stop without writing anything."""


# --------------------------------------------------------------------------- helpers
def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def file_record(path: Path) -> dict:
    return {
        "path": str(path),
        "sha256": sha256(path),
        "size_bytes": path.stat().st_size,
    }


def normalise_space(raw: str) -> str:
    value = raw.strip()
    for prefix in ("space-", "tpl-"):
        if value.lower().startswith(prefix):
            value = value[len(prefix):]
    return value


def filename_entity(path: Path, key: str) -> str | None:
    name = path.name
    for suffix in (".nii.gz", ".nii"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    m = re.search(rf"(?:^|_){re.escape(key)}-([A-Za-z0-9]+)(?:_|$)", name)
    return m.group(1) if m else None


def require_bids_label(value: str, what: str) -> str:
    if not BIDS_LABEL_RE.match(value):
        raise PackagingRefused(
            f"{what} {value!r} is not a valid BIDS label (only [A-Za-z0-9] is allowed)"
        )
    return value


def sidecar_path_for(path: Path) -> Path:
    name = path.name
    for suffix in (".nii.gz", ".nii"):
        if name.endswith(suffix):
            return path.with_name(name[: -len(suffix)] + ".json")
    return path.with_suffix(".json")


def load_3d(path: Path, what: str) -> tuple[nib.Nifti1Image, np.ndarray]:
    """Load a volume, refusing anything that is not a single 3D volume."""
    try:
        img = nib.load(str(path))
    except Exception as exc:  # noqa: BLE001 - surfaced as a refusal
        raise PackagingRefused(f"{what} could not be read as NIfTI: {path} ({exc})")
    if not isinstance(img, nib.Nifti1Image):
        raise PackagingRefused(f"{what} must be a NIfTI-1 volume: {path}")
    data = np.asanyarray(img.dataobj)
    if data.ndim == 4 and data.shape[3] == 1:
        data = data[..., 0]
    if data.ndim != 3:
        raise PackagingRefused(
            f"{what} must be a 3D volume, got shape {tuple(data.shape)}: {path}"
        )
    if not np.isfinite(np.asarray(data, dtype=np.float64)).all():
        raise PackagingRefused(f"{what} contains NaN or infinite values: {path}")
    return img, data


def require_unambiguous_header(img: nib.Nifti1Image, what: str) -> dict:
    """Refuse volumes whose qform and sform disagree (placement is ambiguous)."""
    hdr = img.header
    qform = np.asarray(hdr.get_qform(), dtype=float)
    sform = np.asarray(hdr.get_sform(), dtype=float)
    qform_code = int(hdr["qform_code"])
    sform_code = int(hdr["sform_code"])
    agree = bool(np.allclose(qform, sform, atol=1e-5, rtol=0))
    if not agree:
        raise PackagingRefused(
            f"{what} has an ambiguous header: the qform and sform affines disagree, so the "
            f"world placement of the volume cannot be trusted (qform_code={qform_code}, "
            f"sform_code={sform_code}). Normalize the header first; this tool never picks one."
        )
    note = None
    if qform_code != sform_code:
        note = (
            "qform_code and sform_code differ but the two affines are numerically identical, "
            "so the world placement is unambiguous for both qform- and sform-preferring readers"
        )
    return {
        "qform_code": qform_code,
        "sform_code": sform_code,
        "qform_equals_sform": agree,
        "note": note,
    }


def header_facts(img: nib.Nifti1Image) -> dict:
    hdr = img.header
    return {
        "shape": [int(x) for x in img.shape[:3]],
        "affine": [[float(v) for v in row] for row in np.asarray(img.affine, dtype=float)],
        "voxel_sizes_mm": [float(z) for z in hdr.get_zooms()[:3]],
        "axcodes": "".join(nib.aff2axcodes(img.affine)),
        "dtype": str(img.get_data_dtype()),
        "xyzt_units": [str(u) for u in hdr.get_xyzt_units()],
    }


def require_integer_labels(data: np.ndarray, what: str) -> np.ndarray:
    """Labels must be discrete integers; floats are accepted only if integral."""
    arr = np.asarray(data)
    if arr.dtype.kind in "iu":
        values = arr.astype(np.int64)
    elif arr.dtype.kind == "b":
        values = arr.astype(np.int64)
    elif arr.dtype.kind == "f":
        as_float = arr.astype(np.float64)
        if not np.all(np.equal(np.mod(as_float, 1), 0)):
            raise PackagingRefused(
                f"{what} contains non-integral values; a discrete label volume is required "
                "(this usually means the source was interpolated at some point)"
            )
        values = as_float.astype(np.int64)
    else:
        raise PackagingRefused(f"{what} has an unsupported label dtype {arr.dtype}")
    if values.size and int(values.min()) < 0:
        raise PackagingRefused(f"{what} contains negative labels (min {int(values.min())})")
    return values


def label_counts(values: np.ndarray) -> dict[int, int]:
    uniq, counts = np.unique(values, return_counts=True)
    return {int(u): int(c) for u, c in zip(uniq, counts)}


def grids_identical(a_img: nib.Nifti1Image, b_img: nib.Nifti1Image) -> bool:
    if tuple(a_img.shape[:3]) != tuple(b_img.shape[:3]):
        return False
    if not np.allclose(np.asarray(a_img.affine, dtype=float),
                       np.asarray(b_img.affine, dtype=float), atol=1e-5, rtol=0):
        return False
    return nib.aff2axcodes(a_img.affine) == nib.aff2axcodes(b_img.affine)


# --------------------------------------------------------------------------- labels
KNOWN_LABEL_COLUMNS = ("label", "name", "lut_name")


def _split_row(line: str, tab_mode: bool) -> list[str]:
    """Split one label-table row; tab mode keeps empty fields, whitespace mode does not."""
    if tab_mode:
        return [f.strip() for f in line.split("\t")]
    return line.split()


def _looks_like_header(fields: list[str]) -> bool:
    """A header row never starts with an integer index."""
    first = fields[0].strip() if fields else ""
    return not re.fullmatch(r"[+-]?\d+", first)


def parse_labels(path: Path) -> tuple[dict[int, str], dict]:
    """Read an index -> label table.

    Two layouts are accepted, and the layout is decided by an explicit rule
    rather than by trying the first row as data:

    * **header table** - the first non-comment row does not start with an integer
      index, so it is a header. The header must contain an ``index`` column and
      one of the known label columns ``label`` / ``name`` / ``lut_name``
      (case-insensitive; precedence in that order). Every row must have exactly
      as many tab-separated fields as the header.
    * **headerless table** - the first row starts with an integer index. The row
      kind is then decided by the first row - ``lut`` when it has five or more
      fields whose fields 2-4 are numeric, otherwise ``index-label`` - and
      **every row in the file must have that same kind**. A file that mixes the
      two kinds is refused.

    Anything else (unknown label column, ragged rows, mixed row formats,
    duplicate indices, non-integer indices, negative indices, empty labels) is
    refused.
    """
    if not path.is_file():
        raise PackagingRefused(f"--labels file does not exist: {path}")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except Exception as exc:  # noqa: BLE001
        raise PackagingRefused(f"--labels file could not be read: {path} ({exc})")

    raw_lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not raw_lines:
        raise PackagingRefused(f"--labels file is empty: {path}")

    tab_mode = "\t" in raw_lines[0]
    first_fields = _split_row(raw_lines[0], tab_mode)
    labels: dict[int, str] = {}
    info: dict[str, Any] = {
        "path": str(path),
        "sha256": sha256(path),
        "delimiter": "tab" if tab_mode else "whitespace",
    }

    def add(index: int, label: str, lineno: int) -> None:
        if index < 0:
            raise PackagingRefused(
                f"--labels line {lineno} declares the negative index {index}; index 0 is "
                "background and parcels must be positive, so no negative index is ever "
                "packaged (--allow-empty-labels does not relax this): " + str(path)
            )
        if index in labels:
            raise PackagingRefused(
                f"--labels line {lineno} repeats index {index}, already declared as "
                f"{labels[index]!r}: {path}"
            )
        labels[index] = label

    if _looks_like_header(first_fields):
        header = first_fields
        lowered = [h.lower() for h in header]
        if "index" not in lowered:
            raise PackagingRefused(
                f"the label table header {header} has no 'index' column: {path}"
            )
        chosen = next((col for col in KNOWN_LABEL_COLUMNS if col in lowered), None)
        if chosen is None:
            raise PackagingRefused(
                f"the label table header {header} has no recognised label column; one of "
                f"{list(KNOWN_LABEL_COLUMNS)} is required (case-insensitive): {path}"
            )
        idx_pos = lowered.index("index")
        lab_pos = lowered.index(chosen)
        rows = raw_lines[1:]
        if not rows:
            raise PackagingRefused(f"--labels file declares a header but no rows: {path}")
        for lineno, line in enumerate(rows, start=2):
            parts = _split_row(line, tab_mode)
            if len(parts) != len(header):
                raise PackagingRefused(
                    f"--labels row {lineno} has {len(parts)} fields but the header has "
                    f"{len(header)}: {path}"
                )
            add(_parse_index(parts[idx_pos], lineno, path),
                _parse_label(parts[lab_pos], lineno, path), lineno)
        info["format"] = "header-table"
        info["columns"] = header
        info["label_column"] = header[lab_pos]
    else:
        parsed: list[tuple[int, int, str]] = []
        kinds: set[str] = set()
        for lineno, line in enumerate(raw_lines, start=1):
            parts = _split_row(line, tab_mode)
            if len(parts) < 2:
                raise PackagingRefused(
                    f"--labels line {lineno} has fewer than two fields: {path}"
                )
            index = _parse_index(parts[0], lineno, path)
            if len(parts) >= 5 and _all_float(parts[1:4]):
                kind = "lut"
                label = " ".join(parts[4:])
            else:
                kind = "index-label"
                label = " ".join(parts[1:])
            kinds.add(kind)
            parsed.append((lineno, index, label))
        if len(kinds) > 1:
            raise PackagingRefused(
                f"--labels mixes row formats ({sorted(kinds)}); every row must use the same "
                f"layout so the label column is unambiguous: {path}"
            )
        for lineno, index, label in parsed:
            add(index, _parse_label(label, lineno, path), lineno)
        info["format"] = kinds.pop()
        info["columns"] = ["index", "label"]

    if not labels:
        raise PackagingRefused(f"--labels file declares no labels: {path}")

    info["n_rows"] = len(labels)
    info["background_index_present"] = 0 in labels
    return labels, info


def _all_float(fields: list[str]) -> bool:
    try:
        for f in fields:
            float(f)
        return True
    except ValueError:
        return False


def _parse_index(raw: str, lineno: int, path: Path) -> int:
    token = raw.strip()
    if not re.fullmatch(r"[+-]?\d+", token):
        raise PackagingRefused(
            f"--labels line {lineno} has a non-integer index {raw!r}: {path}"
        )
    return int(token)


def _parse_label(raw: str, lineno: int, path: Path) -> str:
    label = raw.strip()
    if not label:
        raise PackagingRefused(f"--labels line {lineno} has an empty label: {path}")
    return label


# --------------------------------------------------------------------------- metadata
def resolve_reference_metadata(reference: Path, args: argparse.Namespace, ref_img: nib.Nifti1Image) -> dict:
    """Space / resolution of the target grid: sidecar -> filename -> explicit."""
    sidecar = sidecar_path_for(reference)
    sidecar_meta: dict = {}
    if sidecar.is_file():
        try:
            sidecar_meta = json.loads(sidecar.read_text())
        except Exception as exc:  # noqa: BLE001
            raise PackagingRefused(f"reference sidecar is not valid JSON: {sidecar} ({exc})")

    def pick(explicit: str | None, keys: tuple[str, ...], entity: str) -> tuple[str | None, str | None]:
        if explicit:
            return explicit, "cli"
        for key in keys:
            if key in sidecar_meta and isinstance(sidecar_meta[key], str):
                return sidecar_meta[key], f"sidecar:{key}"
        token = filename_entity(reference, entity)
        if token:
            return token, "filename"
        return None, None

    space_raw, space_src = pick(args.reference_space, ("Space", "space"), "space")
    res_raw, res_src = pick(args.reference_res, ("Resolution", "resolution"), "res")
    if not space_raw:
        raise PackagingRefused(
            "the reference space could not be determined from --reference-space, the reference "
            "sidecar or the reference filename; it must be supplied explicitly"
        )
    if not res_raw:
        raise PackagingRefused(
            "the reference resolution could not be determined from --reference-res, the reference "
            "sidecar or the reference filename; it must be supplied explicitly"
        )
    res_token = str(res_raw)
    res_note = None
    if re.fullmatch(r"\d+", res_token):
        declared_mm = float(int(res_token))
        zooms = [float(z) for z in ref_img.header.get_zooms()[:3]]
        if not all(abs(z - declared_mm) <= 1e-3 for z in zooms):
            raise PackagingRefused(
                f"the reference resolution token res-{res_token} ({declared_mm} mm) disagrees with "
                f"the reference voxel sizes {zooms}; the metadata and the grid contradict each other"
            )
        res_note = f"res-{res_token} matches the reference voxel sizes"
    else:
        res_note = f"res-{res_token} is not a millimetre value; no voxel-size cross-check possible"
    return {
        "space": normalise_space(space_raw),
        "space_source": space_src,
        "res": res_token,
        "res_source": res_src,
        "res_note": res_note,
        "sidecar": str(sidecar) if sidecar.is_file() else None,
        "sidecar_sha256": sha256(sidecar) if sidecar.is_file() else None,
    }


def resolve_source_space(source: Path, explicit: str | None) -> dict:
    if explicit:
        return {"space": normalise_space(explicit), "space_source": "cli"}
    token = filename_entity(source, "space")
    if token:
        return {"space": normalise_space(token), "space_source": "filename"}
    raise PackagingRefused(
        "the source space could not be determined from --source-space or the source filename; "
        "it must be supplied explicitly"
    )


def classify_spaces(source_space: str, reference_space: str) -> dict:
    """Decide whether the two volumes live in the same template space."""
    for label, space in (("source", source_space), ("reference", reference_space)):
        if space in AMBIGUOUS_SPACES:
            raise PackagingRefused(
                f"the {label} space token {space!r} names a template family, not a template; "
                "supply the exact template (for example MNI152NLin6Asym or "
                "MNI152NLin2009cAsym) so the relation between the two grids can be decided"
            )
    if source_space == reference_space:
        return {"same_space": True, "relation": "same-template", "source_class": source_space,
                "reference_class": reference_space}
    src_class = SPACE_CLASS.get(source_space)
    ref_class = SPACE_CLASS.get(reference_space)
    if src_class is None or ref_class is None:
        unknown = [s for s, c in ((source_space, src_class), (reference_space, ref_class)) if c is None]
        raise PackagingRefused(
            f"cannot decide whether {source_space!r} and {reference_space!r} are the same "
            f"template space (unknown: {unknown}); packaging across an unknown relation is refused"
        )
    same = src_class == ref_class
    return {
        "same_space": same,
        "relation": "same-template-world-space" if same else "cross-template",
        "source_class": src_class,
        "reference_class": ref_class,
    }


# ------------------------------------------------------- portable pack references
# The sidecar must stay valid when the pack is copied to another machine, so it
# may only name things that travel with the pack or that resolve from anywhere.
MANIFEST_FILENAME = "packaging_manifest.json"

# URI schemes a pack reference may use.  ``file`` is deliberately absent, and so
# is anything without a scheme: a reference that resolves only on the machine
# that produced the pack is exactly what 1.0.3 removes.
ALLOWED_URI_SCHEMES = ("http", "https", "bids", "s3", "gs", "ftp", "doi")

TEMPLATEFLOW_BASE_URL = "https://templateflow.s3.amazonaws.com"

# (space, res token) pairs whose TemplateFlow T1w file was verified to exist.
#
# Every entry below was checked with an HTTP HEAD request against the public
# TemplateFlow bucket on TEMPLATEFLOW_TABLE_VERIFIED_UTC and answered ``200``.
# Pairs that answered ``404`` are absent on purpose - for example the Diedrichsen
# cerebellar crops (``MNI152NLin6AsymC`` / ``MNI152NLin2009cSymC``), which are
# not TemplateFlow templates, and res tokens that do not exist upstream for a
# given template.  An absent pair is **refused**: the tool never writes a URI it
# could not confirm, and never normalises a res token into a different one.
#
# The table says nothing about the grid of the volume the caller supplied as
# ``--reference``: this tool verifies the packaged volume against *that* grid,
# not against TemplateFlow.  The manifest records that limitation explicitly.
TEMPLATEFLOW_TABLE_VERIFIED_UTC = "2026-12-21"
TEMPLATEFLOW_T1W_RESOLUTIONS: dict[str, tuple[str, ...]] = {
    "MNI152NLin6Asym": ("01", "02", "1", "2", "03"),
    "MNI152NLin6Sym": ("01", "1"),
    "MNI152NLin2009aAsym": ("1",),
    "MNI152NLin2009aSym": ("1",),
    "MNI152NLin2009bAsym": ("1",),
    "MNI152NLin2009bSym": ("1",),
    "MNI152NLin2009cAsym": ("01", "02", "1", "2"),
    "MNI152NLin2009cSym": ("1",),
}

_URI_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*):(.+)$", re.DOTALL)


def templateflow_t1w_uri(space: str, res: str) -> str | None:
    """Return the verified TemplateFlow T1w URI for a space/res pair, else None."""
    if res not in TEMPLATEFLOW_T1W_RESOLUTIONS.get(space, ()):
        return None
    return f"{TEMPLATEFLOW_BASE_URL}/tpl-{space}/tpl-{space}_res-{res}_T1w.nii.gz"


def looks_like_local_path(value: str) -> bool:
    """True for anything that names a location on the machine that wrote it."""
    candidate = value.strip()
    if not candidate:
        return False
    if candidate.startswith(("/", "\\", "~")):
        return True
    return bool(re.match(r"^[A-Za-z]:[\\/]", candidate))


_TOKEN_TRIM = " \t\"'`(),;:[]{}<>"


def contains_local_path(value: str) -> bool:
    """True when ``value`` is, or embeds, a machine-local filesystem path.

    Free text is checked token by token so that a path quoted inside a
    description or a citation is caught too, while a URI such as
    ``https://example.org/home/x`` is not: a URI token starts with its scheme.
    """
    if looks_like_local_path(value):
        return True
    for token in value.split():
        candidate = token.strip(_TOKEN_TRIM)
        if candidate and looks_like_local_path(candidate):
            return True
    return False


def require_portable_uri(value: str, what: str) -> str:
    """Return ``value`` when it is a URI that does not name a local file."""
    candidate = (value or "").strip()
    if not candidate:
        raise PackagingRefused(f"{what} must be a non-empty URI")
    if re.search(r"[\s\x00-\x1f\x7f]", candidate):
        raise PackagingRefused(
            f"{what} must not contain whitespace or control characters: {value!r}"
        )
    if looks_like_local_path(candidate):
        raise PackagingRefused(
            f"{what} must not be a filesystem path ({value!r}); a pack reference has to stay "
            "valid when the pack is copied to another machine"
        )
    match = _URI_RE.match(candidate)
    if not match:
        raise PackagingRefused(
            f"{what} must be a URI with an explicit scheme (one of "
            f"{list(ALLOWED_URI_SCHEMES)}); the path-like value {value!r} would dangle as soon "
            "as the pack is moved"
        )
    scheme = match.group(1).lower()
    if scheme not in ALLOWED_URI_SCHEMES:
        raise PackagingRefused(
            f"{what} uses the scheme {scheme!r}, which is not allowed (allowed: "
            f"{list(ALLOWED_URI_SCHEMES)}); machine-local schemes such as 'file' are refused "
            "because the reference must survive relocation of the pack"
        )
    return candidate


def resolve_spatial_reference(args: argparse.Namespace, ref_meta: dict) -> dict:
    """Decide the sidecar ``SpatialReference``; never a local path."""
    explicit = getattr(args, "spatial_reference_uri", None)
    if explicit:
        value = require_portable_uri(explicit, "--spatial-reference-uri")
        return {
            "value": value,
            "source": "cli",
            "derived_from": {"space": ref_meta["space"], "res": ref_meta["res"]},
            "templateflow_table_verified_utc": None,
            "grid_verified_against_templateflow": False,
            "note": (
                "caller-supplied URI; this tool did not check that it resolves and did not "
                "check that it describes the grid of the supplied --reference"
            ),
        }
    uri = templateflow_t1w_uri(ref_meta["space"], ref_meta["res"])
    if uri is None:
        known = ", ".join(
            f"{space} res-{'/res-'.join(tokens)}"
            for space, tokens in sorted(TEMPLATEFLOW_T1W_RESOLUTIONS.items())
        )
        raise PackagingRefused(
            f"no verified TemplateFlow reference exists for space {ref_meta['space']!r} at "
            f"res-{ref_meta['res']}, so no portable SpatialReference can be written; the tool "
            "never guesses a template URI. Pass --spatial-reference-uri with the stable URI of "
            f"the template that defines this grid. Verified pairs: {known}"
        )
    return {
        "value": uri,
        "source": "templateflow-table",
        "derived_from": {"space": ref_meta["space"], "res": ref_meta["res"],
                         "space_source": ref_meta.get("space_source"),
                         "res_source": ref_meta.get("res_source")},
        "templateflow_table_verified_utc": TEMPLATEFLOW_TABLE_VERIFIED_UTC,
        "grid_verified_against_templateflow": False,
        "note": (
            "URI names the TemplateFlow template of the declared space at the declared "
            "resolution; its existence was verified upstream on "
            f"{TEMPLATEFLOW_TABLE_VERIFIED_UTC}. The grid of the supplied --reference was NOT "
            "compared against that template, so this is a template identifier, not a "
            "grid-equality claim"
        ),
    }


def resolve_sources(args: argparse.Namespace) -> dict:
    """Decide the sidecar ``Sources``: pack-relative manifest first, then URIs."""
    upstream: list[str] = []
    for raw in (getattr(args, "source_uri", None) or []):
        uri = require_portable_uri(raw, "--source-uri")
        if uri not in upstream:
            upstream.append(uri)
    return {
        "entries": [MANIFEST_FILENAME, *upstream],
        "pack_relative": [MANIFEST_FILENAME],
        "upstream_uris": upstream,
        "note": (
            f"{MANIFEST_FILENAME} travels inside the pack and carries the full input paths and "
            "checksums; upstream URIs are declared by the caller. No entry may be a path that "
            "only resolves where the pack was produced"
        ),
    }


def _iter_strings(value: Any, prefix: str = ""):
    if isinstance(value, str):
        yield prefix, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _iter_strings(item, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(value, (list, tuple)):
        for pos, item in enumerate(value):
            yield from _iter_strings(item, f"{prefix}[{pos}]")


def require_relocation_safe_sidecar(sidecar: dict, local_needles: list[str]) -> None:
    """Refuse a sidecar that would stop being true once the pack is moved."""
    spatial = sidecar.get("SpatialReference")
    if not isinstance(spatial, str):
        raise PackagingRefused("the sidecar SpatialReference must be a string URI")
    require_portable_uri(spatial, "sidecar SpatialReference")

    sources = sidecar.get("Sources")
    if not isinstance(sources, list) or not sources:
        raise PackagingRefused("the sidecar Sources must be a non-empty list")
    for entry in sources:
        if not isinstance(entry, str):
            raise PackagingRefused(f"sidecar Sources entry {entry!r} is not a string")
        if entry == MANIFEST_FILENAME:
            continue
        require_portable_uri(entry, "sidecar Sources entry")

    for where, value in _iter_strings(sidecar):
        if contains_local_path(value):
            raise PackagingRefused(
                f"sidecar value {where} = {value!r} is or embeds a filesystem path; a packaged "
                "sidecar must not carry a machine-local path"
            )
    text = json.dumps(sidecar, sort_keys=True)
    for needle in local_needles:
        if needle and needle in text:
            raise PackagingRefused(
                f"the sidecar still contains the machine-local path {needle!r}; a packaged "
                "sidecar must stay valid when the pack is copied elsewhere"
            )


def local_path_needles(*values: Any) -> list[str]:
    """Absolute spellings of the machine-local inputs, for the sidecar guard."""
    needles: list[str] = []
    for value in values:
        if value is None:
            continue
        text = str(value)
        if not text:
            continue
        candidates = [text]
        try:
            candidates.append(str(Path(text).resolve()))
        except Exception:  # noqa: BLE001 - a needle is best-effort, never fatal
            pass
        for candidate in candidates:
            if candidate and Path(candidate).is_absolute() and candidate not in needles:
                needles.append(candidate)
    return needles


# --------------------------------------------------------------------------- transform
# ITK stores physical coordinates in LPS, NIfTI/ANTs users read RAS.
LPS_TO_RAS = np.diag([-1.0, -1.0, 1.0])


def _itk_grid_from_fixed_params(fp: np.ndarray) -> dict:
    """Convert ITK displacement-field fixed parameters to a RAS grid description.

    ``[size(3), origin(3), spacing(3), direction(9)]`` describes an image grid:

        p_lps[i] = origin_lps[i] + sum_j direction[i][j] * spacing[j] * index[j]

    The direction cosines therefore map **index -> physical**, so only the
    physical side changes convention::

        D_ras = F @ D_lps          (F = diag(-1, -1, 1))
        origin_ras = F @ origin_lps

    The double flip ``F @ D @ F`` belongs to *point-to-point* maps (an ITK affine
    transform matrix), not to direction cosines - see :func:`_itk_affine_to_ras`.
    Applying ``F @ D @ F`` here would return a mirrored direction and the
    reference-grid check would reject a perfectly good transform.
    """
    if fp.size < 18:
        raise PackagingRefused(
            f"displacement-field fixed parameters have {fp.size} values; 18 are required"
        )
    size = fp[0:3]
    origin = fp[3:6]
    spacing = fp[6:9]
    direction = fp[9:18].reshape(3, 3)
    return {
        "size": [int(round(v)) for v in size],
        "spacing": [float(v) for v in spacing],
        "origin_ras": [float(v) for v in (LPS_TO_RAS @ origin)],
        "direction_ras": [[float(v) for v in row] for row in (LPS_TO_RAS @ direction)],
    }


def _itk_affine_to_ras(params: np.ndarray, center: np.ndarray) -> dict:
    """Convert an ITK affine transform (a point-to-point map) to RAS.

    ITK: ``y_lps = M (x_lps - c) + c + t``. Substituting ``x_lps = F x_ras``
    gives ``y_ras = (F M F) x_ras + [F t + F c - (F M F)(F c)]``, i.e. the matrix
    conversion really is the double flip ``F @ M @ F``.

    The rotation centre ``c`` must be **exactly three numeric values**.  A
    missing, short, long or non-numeric fixed-parameter vector is refused: a
    silently substituted zero centre would change the RAS offset whenever the
    matrix is not the identity, and nothing downstream could detect it.

    ``params`` must be **exactly twelve** values (nine matrix entries followed by
    three translation entries).  A shorter vector was always refused; a longer
    one used to be silently truncated to its first twelve values, which would
    package a transform that is not the transform that was supplied.  Any other
    count is refused instead.
    """
    if params is None:
        raise PackagingRefused(
            "the affine transform declares no parameters; exactly 12 numeric values are "
            "required (9 matrix entries followed by 3 translation entries)"
        )
    try:
        params = np.asarray(params, dtype=float).ravel()
    except (TypeError, ValueError) as exc:
        raise PackagingRefused(
            f"affine transform parameters are not numeric ({exc}); exactly 12 numeric "
            "values are required (9 matrix entries followed by 3 translation entries)"
        )
    if params.size != 12:
        raise PackagingRefused(
            f"affine transform parameters have {params.size} values; exactly 12 are required "
            "(9 matrix entries followed by 3 translation entries). A longer vector is "
            "never silently truncated to its first 12 values, because that would package "
            "a transform that is not the transform that was supplied"
        )
    matrix_lps = params[0:9].reshape(3, 3)
    translation_lps = params[9:12]
    centre = _require_itk_centre(center)
    matrix_ras = LPS_TO_RAS @ matrix_lps @ LPS_TO_RAS
    centre_ras = LPS_TO_RAS @ centre
    offset_ras = (LPS_TO_RAS @ translation_lps) + centre_ras - (matrix_ras @ centre_ras)
    return {
        "matrix_ras": [[float(v) for v in row] for row in matrix_ras],
        "offset_ras": [float(v) for v in offset_ras],
        "centre_ras": [float(v) for v in centre_ras],
    }


def _require_itk_centre(center: Any) -> np.ndarray:
    """Return the ITK affine rotation centre, refusing anything but 3 finite numbers."""
    if center is None:
        raise PackagingRefused(
            "the affine transform declares no fixed parameters, so its rotation centre "
            "cannot be read; the centre is never silently assumed to be the origin"
        )
    try:
        centre = np.asarray(center, dtype=float).ravel()
    except (TypeError, ValueError) as exc:
        raise PackagingRefused(
            f"the affine transform rotation centre is not numeric ({exc}); it must be "
            "exactly three numeric values and is never silently replaced by zeros"
        )
    if centre.size != 3:
        raise PackagingRefused(
            f"the affine transform rotation centre has {centre.size} values; exactly 3 are "
            "required and a malformed centre is never silently replaced by zeros"
        )
    if not np.isfinite(centre).all():
        raise PackagingRefused(
            "the affine transform rotation centre contains NaN or infinite values"
        )
    return centre


def _grid_matches_reference(grid: dict, ref_img: nib.Nifti1Image, tol: float = 1e-4) -> bool:
    if list(grid["size"]) != [int(x) for x in ref_img.shape[:3]]:
        return False
    zooms = [float(z) for z in ref_img.header.get_zooms()[:3]]
    if not np.allclose(grid["spacing"], zooms, atol=tol, rtol=0):
        return False
    affine = np.asarray(ref_img.affine, dtype=float)
    if not np.allclose(grid["origin_ras"], affine[:3, 3], atol=tol, rtol=0):
        return False
    ref_dir = affine[:3, :3] / np.asarray(zooms, dtype=float)
    if not np.allclose(np.asarray(grid["direction_ras"], dtype=float), ref_dir, atol=tol, rtol=0):
        return False
    return True


def inspect_transform(path: Path, ref_img: nib.Nifti1Image,
                      acknowledge_nifti_displacement_convention: bool = False) -> dict:
    """Verify that the transform is nonlinear and targets the reference grid.

    A NIfTI displacement field additionally requires
    ``acknowledge_nifti_displacement_convention``: the vector component
    convention of a plain NIfTI warp (ITK LPS vs NIfTI RAS, and whether the
    field is stored as a pull or a push field) is **not** encoded in the header,
    so the tool refuses to use one unless the caller states the convention
    explicitly.  HDF5 transforms carry their ITK type and fixed parameters and
    are unaffected.

    The acknowledgement is **NIfTI-only**, so passing it for an HDF5 transform
    is refused rather than recorded: an acknowledgement that was never needed
    must never end up in a manifest or a summary claiming a NIfTI
    displacement-vector convention for a run that has no NIfTI warp.
    """
    if not path.is_file():
        raise PackagingRefused(f"--transform file does not exist: {path}")
    lower = path.name.lower()
    record: dict[str, Any] = {"path": str(path), "sha256": sha256(path)}

    if lower.endswith(AFFINE_ONLY_EXTENSIONS):
        raise PackagingRefused(
            f"--transform {path.name} is an affine-only transform; a nonlinear transform is "
            "required for cross-template packaging and an affine fallback is never used"
        )

    if lower.endswith(".h5"):
        if acknowledge_nifti_displacement_convention:
            raise PackagingRefused(
                f"--acknowledge-itk-displacement-vector-convention was given but "
                f"--transform {path.name} is an HDF5 ITK transform, not a NIfTI displacement "
                "field. The acknowledgement is NIfTI-only and is never recorded for an HDF5 "
                "transform, so passing it is refused instead of being silently ignored: drop "
                "the flag, or supply the NIfTI displacement field the acknowledgement is for."
            )
        try:
            import h5py  # noqa: PLC0415 - optional dependency, only needed here
        except Exception as exc:  # noqa: BLE001
            raise PackagingRefused(
                f"h5py is not available, so {path.name} cannot be verified to be nonlinear ({exc})"
            )
        types: list[str] = []
        grids: list[dict] = []
        affine_components: list[dict] = []
        try:
            with h5py.File(path, "r") as fh:
                if "TransformGroup" not in fh:
                    raise PackagingRefused(f"{path.name} has no TransformGroup; not an ITK transform")
                group = fh["TransformGroup"]
                for key in sorted(group.keys(), key=lambda k: (len(k), k)):
                    entry = group[key]
                    ttype = None
                    for candidate in ("TransformType", "TranformType"):
                        if candidate in entry:
                            raw = entry[candidate][()]
                            ttype = _decode(raw)
                            break
                    types.append(ttype or "unknown")
                    if ttype and "displacementfield" in ttype.lower():
                        fp_key = next(
                            (k for k in ("TransformFixedParameters", "TranformFixedParameters")
                             if k in entry),
                            None,
                        )
                        if fp_key is None:
                            raise PackagingRefused(
                                f"{path.name} displacement field has no fixed parameters, so its "
                                "target grid cannot be verified"
                            )
                        grids.append(_itk_grid_from_fixed_params(
                            np.asarray(entry[fp_key][()], dtype=float).ravel()))
                    elif ttype and "affinetransform" in ttype.lower():
                        param_key = next(
                            (k for k in ("TransformParameters", "TranformParameters")
                             if k in entry),
                            None,
                        )
                        fp_key = next(
                            (k for k in ("TransformFixedParameters", "TranformFixedParameters")
                             if k in entry),
                            None,
                        )
                        if param_key is None:
                            continue
                        params = np.asarray(entry[param_key][()], dtype=float).ravel()
                        if fp_key is None:
                            raise PackagingRefused(
                                f"{path.name} affine component {key!r} has no fixed parameters, "
                                "so its rotation centre cannot be read; the centre is never "
                                "silently assumed to be the origin"
                            )
                        affine_components.append({
                            "entry": key,
                            "type": ttype,
                            **_itk_affine_to_ras(params, entry[fp_key][()]),
                        })
        except PackagingRefused:
            raise
        except Exception as exc:  # noqa: BLE001
            raise PackagingRefused(f"{path.name} could not be read as an ITK HDF5 transform ({exc})")

        nonlinear = [t for t in types if any(m in t.lower() for m in NONLINEAR_TRANSFORM_MARKERS)]
        if not nonlinear:
            raise PackagingRefused(
                f"--transform {path.name} contains no nonlinear component (types: {types}); "
                "an affine-only resample across templates is never used"
            )
        if not grids:
            raise PackagingRefused(
                f"{path.name} declares a nonlinear component but no displacement-field grid could "
                "be read, so the transform direction cannot be verified"
            )
        matches = [g for g in grids if _grid_matches_reference(g, ref_img)]
        record.update({
            "kind": "itk-hdf5",
            "types": types,
            "nonlinear": True,
            "displacement_grids": grids,
            "affine_components_ras": affine_components,
            "itk_displacement_vector_convention_acknowledged": None,
            "convention_note": (
                "not applicable: an HDF5 ITK transform declares its own transform types and "
                "fixed parameters, so no convention acknowledgement is required"
            ),
            "target_grid_matches_reference": bool(matches),
        })
        if not matches:
            raise PackagingRefused(
                f"--transform {path.name} is defined on {[g['size'] for g in grids]}, which is not "
                f"the reference grid {list(ref_img.shape[:3])}; the transform does not map onto the "
                "reference and applying it would silently produce a wrong volume"
            )
        return record

    if lower.endswith((".nii", ".nii.gz")):
        if not acknowledge_nifti_displacement_convention:
            raise PackagingRefused(
                f"--transform {path.name} is a NIfTI displacement field; the displacement "
                "vector convention of a plain NIfTI warp (ITK LPS vs NIfTI RAS, pull vs push "
                "field) is not encoded in the header and cannot be verified here. Pass "
                "--acknowledge-itk-displacement-vector-convention to state that the file "
                "follows the ITK LPS displacement-vector convention used by antsApplyTransforms."
            )
        try:
            warp = nib.load(str(path))
        except Exception as exc:  # noqa: BLE001
            raise PackagingRefused(f"--transform could not be read as NIfTI: {path} ({exc})")
        warp_header = require_unambiguous_header(warp, f"--transform {path.name}")
        arr = np.asanyarray(warp.dataobj)
        if arr.ndim != 4 or arr.shape[3] != 3:
            raise PackagingRefused(
                f"{path.name} is not a 3-component displacement field (shape {tuple(arr.shape)})"
            )
        matches = grids_identical(warp, ref_img)
        record.update({
            "kind": "nifti-displacement-field",
            "types": ["DisplacementFieldTransform"],
            "nonlinear": True,
            "header": warp_header,
            "itk_displacement_vector_convention_acknowledged": True,
            "convention_note": (
                "caller acknowledged that the vectors follow the ITK LPS displacement-vector "
                "convention; this cannot be verified from the NIfTI header"
            ),
            "target_grid_matches_reference": bool(matches),
        })
        if not matches:
            raise PackagingRefused(
                f"--transform {path.name} is not defined on the reference grid; the transform "
                "direction cannot be verified"
            )
        return record

    raise PackagingRefused(
        f"--transform {path.name} has an unrecognised extension; supply an ITK .h5 composite "
        "containing a displacement field, or a NIfTI displacement field on the reference grid"
    )


def nifti_convention_acknowledgement(transform_record: dict | None) -> bool | None:
    """NIfTI displacement-vector acknowledgement actually claimed by this run.

    ``True`` only when the transform really is a NIfTI displacement field.
    ``None`` (not applicable) for every other run - no transform at all, or an
    HDF5 ITK transform - so neither the manifest nor the summary can ever claim
    a NIfTI acknowledgement that was not needed and not given.
    """
    if not transform_record:
        return None
    if transform_record.get("kind") == "nifti-displacement-field":
        return bool(transform_record.get("itk_displacement_vector_convention_acknowledged"))
    return None


def _decode(raw: Any) -> str:
    value = raw
    if isinstance(value, np.ndarray):
        value = value.ravel()[0] if value.size else b""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def resolve_ants(explicit: str | None) -> Path:
    if explicit:
        candidate = Path(explicit)
        if candidate.is_dir():
            candidate = candidate / "antsApplyTransforms"
        if not candidate.is_file():
            raise PackagingRefused(f"--ants-apply-transforms does not exist: {candidate}")
        return candidate
    found = shutil.which("antsApplyTransforms")
    if not found:
        raise PackagingRefused(
            "antsApplyTransforms was not found on PATH and --ants-apply-transforms was not "
            "given; cross-template packaging is refused rather than downgraded to an affine resample"
        )
    return Path(found)


# --------------------------------------------------------------------------- resampling
def resample_world_affine_nearest(src_img: nib.Nifti1Image, src_values: np.ndarray,
                                  ref_img: nib.Nifti1Image) -> np.ndarray:
    """Nearest-neighbour resample in world space (never index space)."""
    holder = nib.Nifti1Image(src_values.astype(np.int32), src_img.affine)
    try:
        resampled = resample_from_to(
            holder,
            (tuple(ref_img.shape[:3]), np.asarray(ref_img.affine, dtype=float)),
            order=0,
            mode="constant",
            cval=0,
        )
    except Exception as exc:  # noqa: BLE001
        raise PackagingRefused(f"world-affine nearest-neighbour resample failed: {exc}")
    data = np.asanyarray(resampled.dataobj)
    return require_integer_labels(data, "the world-affine nearest-neighbour result")


def run_ants_nearest(ants: Path, source: Path, reference: Path, transform: Path,
                     out_path: Path) -> dict:
    cmd = [
        str(ants),
        "-d", "3",
        "-i", str(source),
        "-r", str(reference),
        "-t", str(transform),
        "-n", "NearestNeighbor",
        "-o", str(out_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
    except Exception as exc:  # noqa: BLE001
        raise PackagingRefused(f"antsApplyTransforms could not be started: {exc}")
    record = {
        "executable": str(ants),
        "executable_sha256": sha256(ants) if ants.is_file() else None,
        "command": cmd,
        "returncode": int(proc.returncode),
        "stdout_tail": (proc.stdout or "")[-2000:],
        "stderr_tail": (proc.stderr or "")[-2000:],
    }
    if proc.returncode != 0:
        raise PackagingRefused(
            f"antsApplyTransforms failed with exit code {proc.returncode}: "
            f"{(proc.stderr or '').strip()[-500:]}"
        )
    if not out_path.is_file():
        raise PackagingRefused("antsApplyTransforms reported success but wrote no output file")
    return record


# --------------------------------------------------------------------------- outputs
def choose_output_dtype(max_label: int) -> np.dtype:
    if max_label <= np.iinfo(np.uint8).max:
        return np.dtype(np.uint8)
    if max_label <= np.iinfo(np.uint16).max:
        return np.dtype(np.uint16)
    if max_label <= np.iinfo(np.uint32).max:
        return np.dtype(np.uint32)
    raise PackagingRefused(f"label value {max_label} does not fit an unsigned integer dtype")


def write_dseg(path: Path, values: np.ndarray, ref_img: nib.Nifti1Image, xform_code: int) -> None:
    affine = np.asarray(ref_img.affine, dtype=float)
    dtype = choose_output_dtype(int(values.max()) if values.size else 0)
    img = nib.Nifti1Image(values.astype(dtype), affine)
    img.header.set_data_dtype(dtype)
    img.set_sform(affine, code=int(xform_code))
    img.set_qform(affine, code=int(xform_code))
    try:
        units = ref_img.header.get_xyzt_units()
        if units and units[0] not in ("unknown",):
            img.header.set_xyzt_units(units[0], units[1] if len(units) > 1 else "unknown")
    except Exception:  # noqa: BLE001 - units are cosmetic
        pass
    nib.save(img, str(path))


def build_tsv(path: Path, labels: dict[int, str], counts: dict[int, int]) -> None:
    lines = ["index\tlabel\tvoxel_count"]
    for index in sorted(labels):
        lines.append(f"{index}\t{labels[index]}\t{counts.get(index, 0)}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def precheck_dataset_description(output_root: Path, dataset_name: str) -> dict | None:
    """Read-only check of an existing dataset root before anything is written."""
    path = output_root / "dataset_description.json"
    if not path.is_file():
        return None
    try:
        existing = json.loads(path.read_text())
    except Exception as exc:  # noqa: BLE001
        raise PackagingRefused(
            f"existing dataset_description.json is not valid JSON: {path} ({exc})"
        )
    if existing.get("DatasetType") != "atlas":
        raise PackagingRefused(
            f"{path} exists with DatasetType {existing.get('DatasetType')!r}; refusing to mix a "
            "BIDS-Atlas dataset into another dataset type"
        )
    if existing.get("Name") != dataset_name:
        raise PackagingRefused(
            f"{path} already declares Name {existing.get('Name')!r}; pass a matching "
            "--dataset-name or use a different --output-root"
        )
    return existing


def write_dataset_description(output_root: Path, dataset_name: str,
                              existing: dict | None) -> dict:
    """Write the dataset root description.

    The root file deliberately carries **no** licence or citation: one dataset
    root can hold several atlases with different licences, so those live in each
    ``atlas-<id>_description.json``, in the dseg sidecar and in the manifest.
    """
    desc = {
        "Name": dataset_name,
        "BIDSVersion": BIDS_VERSION,
        "DatasetType": "atlas",
        "GeneratedBy": [
            {
                "Name": SCRIPT_NAME,
                "Version": SCRIPT_VERSION,
                "Description": (
                    "Generic BIDS-Atlas packaging of discrete atlas volumes onto an explicitly "
                    "supplied reference grid. QSIRecon was not run. Per-atlas licence and "
                    "citation are recorded in atlas-<id>_description.json."
                ),
            }
        ],
    }
    path = output_root / "dataset_description.json"
    if existing is not None:
        # keep the root file byte-stable when a second atlas is packaged into the
        # same dataset root
        return {"path": path, "written": False, "content": existing}
    path.write_text(json.dumps(desc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"path": path, "written": True, "content": desc}


def load_source_atlases(path: Path | None) -> list[dict]:
    """Read optional per-component licence / citation metadata.

    The file must be a JSON list of objects (or ``{"source_atlases": [...]}``).
    Each object needs non-empty string ``name``, ``license`` and ``citation``;
    ``description``, ``url`` and ``version`` are optional. Anything else is
    refused: this metadata is what makes the packaged atlas redistributable
    with correct attribution.
    """
    if path is None:
        return []
    if not Path(path).is_file():
        raise PackagingRefused(f"--source-atlas-json file does not exist: {path}")
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise PackagingRefused(f"--source-atlas-json is not valid JSON: {path} ({exc})")
    entries = payload.get("source_atlases") if isinstance(payload, dict) else payload
    if not isinstance(entries, list) or not entries:
        raise PackagingRefused(
            f"--source-atlas-json must contain a non-empty list of source-atlas objects: {path}"
        )
    out: list[dict] = []
    for pos, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise PackagingRefused(f"--source-atlas-json entry {pos} is not an object: {path}")
        record: dict[str, Any] = {}
        for key in ("name", "license", "citation"):
            value = entry.get(key)
            if not isinstance(value, str) or not value.strip():
                raise PackagingRefused(
                    f"--source-atlas-json entry {pos} is missing a non-empty {key!r} string: {path}"
                )
            record[key] = value.strip()
        for key in ("description", "url", "version"):
            value = entry.get(key)
            if value is None:
                continue
            if not isinstance(value, str) or not value.strip():
                raise PackagingRefused(
                    f"--source-atlas-json entry {pos} has an empty or non-string {key!r}: {path}"
                )
            record[key] = value.strip()
        out.append(record)
    names = [r["name"] for r in out]
    if len(set(names)) != len(names):
        raise PackagingRefused(f"--source-atlas-json declares duplicate source-atlas names: {path}")
    return out


def _normalise_license_token(value: str) -> str:
    """Casefold and strip decoration so ``"UNRESOLVED."`` and ``" n/a "`` compare equal."""
    token = value.strip().casefold()
    token = re.sub(r"\s+", " ", token)
    return token.strip(" \t\"'`.,;:!()[]{}<>")


def unresolved_license_token(value: str) -> str | None:
    """Return the placeholder token when ``value`` is not a real licence statement.

    A value is a placeholder when the whole value, or its first whitespace
    separated token, normalises to one of :data:`UNRESOLVED_LICENSE_TOKENS`
    (``UNRESOLVED``, ``unknown``, ``N/A``, ``none``, ``TODO``, …).  A prose
    sentence that merely *mentions* an unresolved component is **not** a
    placeholder and is not matched.
    """
    if value is None:
        return None
    whole = _normalise_license_token(str(value))
    if not whole:
        return "empty"
    if whole in UNRESOLVED_LICENSE_TOKENS:
        return whole
    first = _normalise_license_token(whole.split(" ", 1)[0])
    if first in UNRESOLVED_LICENSE_TOKENS:
        return first
    return None


def require_metadata(args: argparse.Namespace) -> dict:
    """Licence and citation are mandatory; an empty string is as bad as absence.

    Placeholder licences (``UNRESOLVED``, ``unknown``, ``N/A``, ``none``,
    ``TODO``, …) are refused by default for the mandatory atlas licence **and**
    for every ``--source-atlas-json`` component licence.
    ``--allow-unresolved-license`` is the single explicit override and is
    recorded in the manifest; it never claims that redistribution is allowed.
    """
    license_ = (args.license or "").strip()
    citation = (args.citation or "").strip()
    if not license_:
        raise PackagingRefused("--license must be a non-empty licence statement")
    if not citation:
        raise PackagingRefused("--citation must be a non-empty citation or reference")
    components = load_source_atlases(args.source_atlas_json)

    allow_unresolved = bool(getattr(args, "allow_unresolved_license", False))
    unresolved_fields: list[str] = []

    token = unresolved_license_token(license_)
    if token is not None:
        unresolved_fields.append(f"--license ({token})")
    for pos, comp in enumerate(components, start=1):
        comp_token = unresolved_license_token(comp["license"])
        if comp_token is not None:
            unresolved_fields.append(
                f"--source-atlas-json entry {pos} {comp['name']!r} license ({comp_token})"
            )

    if unresolved_fields and not allow_unresolved:
        raise PackagingRefused(
            "the licence metadata is unresolved or a placeholder: "
            + "; ".join(unresolved_fields)
            + ". Resolve the licence, or pass --allow-unresolved-license to package a "
              "local-only artefact. The override is recorded in the manifest and does not "
              "mean the packaged atlas may be redistributed."
        )

    return {
        "license": license_,
        "citation": citation,
        "source_atlases": components,
        "license_status": "unresolved_override" if unresolved_fields else "resolved",
        "allow_unresolved_license": allow_unresolved,
        "unresolved_license_fields": unresolved_fields,
    }


def _citation_links(metadata: dict) -> list[str]:
    """Overall citation first, then every component citation, de-duplicated."""
    links = [metadata["citation"]]
    for comp in metadata["source_atlases"]:
        if comp["citation"] not in links:
            links.append(comp["citation"])
    return links


def validate_output(dseg_path: Path, ref_img: nib.Nifti1Image, source_labels: set[int],
                    declared: dict[int, str], allow_empty: bool) -> dict:
    """Re-read the written file and check every promise the packaging makes."""
    out_img, out_data = load_3d(dseg_path, "the packaged dseg")
    checks: list[dict] = []

    ref_shape = [int(x) for x in ref_img.shape[:3]]
    out_shape = [int(x) for x in out_img.shape[:3]]
    checks.append({"check": "shape equals the reference grid", "pass": out_shape == ref_shape,
                   "output": out_shape, "reference": ref_shape})

    out_affine = np.asarray(out_img.affine, dtype=float)
    ref_affine = np.asarray(ref_img.affine, dtype=float)
    checks.append({"check": "affine equals the reference affine",
                   "pass": bool(np.allclose(out_affine, ref_affine, atol=1e-5, rtol=0)),
                   "output": [[float(v) for v in row] for row in out_affine],
                   "reference": [[float(v) for v in row] for row in ref_affine]})

    qform = np.asarray(out_img.header.get_qform(), dtype=float)
    sform = np.asarray(out_img.header.get_sform(), dtype=float)
    qcode = int(out_img.header["qform_code"])
    scode = int(out_img.header["sform_code"])
    checks.append({"check": "qform equals sform and both equal the reference affine",
                   "pass": bool(np.allclose(qform, sform, atol=1e-5, rtol=0)
                                and np.allclose(sform, ref_affine, atol=1e-5, rtol=0)),
                   "qform_code": qcode, "sform_code": scode})
    checks.append({"check": "qform_code equals sform_code and is set",
                   "pass": qcode == scode and qcode > 0})
    checks.append({"check": f"output xform codes are in {list(ALLOWED_OUTPUT_XFORM_CODES)}",
                   "pass": qcode in ALLOWED_OUTPUT_XFORM_CODES
                            and scode in ALLOWED_OUTPUT_XFORM_CODES,
                   "qform_code": qcode, "sform_code": scode})

    checks.append({"check": "storage orientation equals the reference orientation",
                   "pass": nib.aff2axcodes(out_img.affine) == nib.aff2axcodes(ref_img.affine),
                   "output": "".join(nib.aff2axcodes(out_img.affine)),
                   "reference": "".join(nib.aff2axcodes(ref_img.affine))})

    dtype = str(out_img.get_data_dtype())
    checks.append({"check": "output dtype is an integer type",
                   "pass": np.dtype(dtype).kind in "iu", "dtype": dtype})

    values = require_integer_labels(out_data, "the packaged dseg")
    out_labels = set(label_counts(values)) - {0}
    checks.append({"check": "every output label exists in the source volume",
                   "pass": out_labels <= source_labels,
                   "unexpected": sorted(out_labels - source_labels)})

    declared_indices = set(declared)
    undeclared = sorted(out_labels - declared_indices)
    checks.append({"check": "every label in the volume is declared in the labels table",
                   "pass": not undeclared, "undeclared": undeclared})

    counts = label_counts(values)
    empty = sorted(i for i in declared_indices if counts.get(i, 0) == 0)
    checks.append({"check": "no declared label is empty in the packaged volume",
                   "pass": not empty or allow_empty, "empty_labels": empty,
                   "override": bool(allow_empty)})

    return {
        "checks": checks,
        "all_pass": all(c["pass"] for c in checks),
        "counts": counts,
        "labels_in_volume": sorted(out_labels),
        "empty_labels": empty,
        "undeclared_labels": undeclared,
    }


# --------------------------------------------------------------------------- CLI
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=SCRIPT_NAME,
        description=__doc__.split("\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--atlas-id", required=True,
                   help="BIDS label for the atlas (letters and digits only).")
    p.add_argument("--source", required=True, type=Path,
                   help="source discrete label volume. No default.")
    p.add_argument("--labels", required=True, type=Path,
                   help="index/label table for the source volume. No default.")
    p.add_argument("--reference", required=True, type=Path,
                   help="volume that defines the target grid/affine/orientation. No default.")
    p.add_argument("--output-root", required=True, type=Path,
                   help="BIDS-Atlas dataset root to write. No default.")
    p.add_argument("--transform", type=Path, default=None,
                   help="nonlinear transform, required for cross-template packaging.")
    p.add_argument("--method", choices=METHODS, default=METHOD_AUTO,
                   help="resampling method; 'auto' derives it from the space/grid relation.")
    p.add_argument("--source-space", default=None,
                   help="template space of the source (required when the filename is ambiguous).")
    p.add_argument("--reference-space", default=None,
                   help="override the reference space taken from the sidecar or filename.")
    p.add_argument("--reference-res", default=None,
                   help="override the reference resolution taken from the sidecar or filename.")
    p.add_argument("--ants-apply-transforms", default=None,
                   help="path to antsApplyTransforms (or its bin directory); default: PATH lookup.")
    p.add_argument("--output-xform-code", type=int, default=None,
                   help="NIfTI xform code for the output; must be 1, 2 or 3 "
                        "(default: the reference sform code, which must itself be 1, 2 or 3).")
    p.add_argument("--allow-empty-labels", action="store_true",
                   help="explicit override: keep declared labels that have no voxels.")
    p.add_argument("--allow-unresolved-license", action="store_true",
                   help="explicit override: package even though a licence value is an "
                        "unresolved placeholder (UNRESOLVED / unknown / N/A / none / TODO / "
                        "empty). Local-only packaging; recorded in the manifest as "
                        "license_status=unresolved_override and never a redistribution claim.")
    p.add_argument("--acknowledge-itk-displacement-vector-convention", action="store_true",
                   help="required before a NIfTI displacement-field --transform is used: the "
                        "caller states that the vectors follow the ITK LPS displacement-vector "
                        "convention, which cannot be verified from a NIfTI header. "
                        "HDF5 transforms do not need it, and passing this flag without a "
                        "NIfTI displacement-field --transform is refused.")
    p.add_argument("--overwrite", action="store_true",
                   help="replace an existing non-empty atlas directory.")
    p.add_argument("--dataset-name", default="QSIRecon BIDS-Atlas pack",
                   help="Name field of dataset_description.json.")
    p.add_argument("--atlas-name", default=None, help="human-readable atlas name.")
    p.add_argument("--description", default=None, help="atlas description text.")
    p.add_argument("--license", required=True,
                   help="licence of the packaged atlas (required; empty is refused).")
    p.add_argument("--citation", required=True,
                   help="citation / reference for the packaged atlas (required; empty is refused).")
    p.add_argument("--source-atlas-json", type=Path, default=None,
                   help="JSON list of component source atlases, each with name, license and "
                        "citation (used for composite atlases).")
    p.add_argument("--spatial-reference-uri", default=None,
                   help="stable URI written as the sidecar SpatialReference. Default: the "
                        "TemplateFlow T1w URI of the resolved reference space/resolution, taken "
                        "from a table whose entries were verified upstream; a pair that is not "
                        "in that table is refused unless this option supplies the URI. A "
                        "filesystem path or a file: URI is always refused.")
    p.add_argument("--source-uri", action="append", default=None, metavar="URI",
                   help="upstream URI of a source volume, appended to the sidecar Sources after "
                        f"{MANIFEST_FILENAME}. Repeatable. Must be a URI with an allowed scheme "
                        f"({', '.join(ALLOWED_URI_SCHEMES)}); a path is refused.")
    return p


def _validate_inputs(args: argparse.Namespace) -> None:
    for flag, value in (("--source", args.source), ("--reference", args.reference)):
        if not Path(value).is_file():
            raise PackagingRefused(f"{flag} file does not exist: {value}")
    require_bids_label(args.atlas_id, "--atlas-id")
    if args.transform is None and args.acknowledge_itk_displacement_vector_convention:
        raise PackagingRefused(
            "--acknowledge-itk-displacement-vector-convention was given but no --transform "
            "was supplied. The acknowledgement is NIfTI-only and is never recorded for a run "
            "without a NIfTI displacement field, so passing it is refused instead of being "
            "silently ignored: drop the flag, or supply the NIfTI displacement field the "
            "acknowledgement is for."
        )
    if args.transform is not None and args.method in (METHOD_IDENTITY, METHOD_WORLD_AFFINE):
        raise PackagingRefused(
            f"--transform was given together with --method {args.method}; a transform is only "
            "used by ants-nearest-neighbor"
        )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = package(args)
        print(json.dumps(result["summary"], indent=2, sort_keys=True))
        return EXIT_OK
    except PackagingRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR


def _make_staging() -> Path:
    return Path(tempfile.mkdtemp(prefix="qsirecon-atlas-staging-"))


def package(args: argparse.Namespace, staging_root=_make_staging) -> dict:
    """Run the whole packaging; the staging directory is always removed."""
    staging = staging_root()
    try:
        return _package(args, staging)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _package(args: argparse.Namespace, staging: Path) -> dict:
    _validate_inputs(args)
    metadata = require_metadata(args)

    source = Path(args.source)
    reference = Path(args.reference)
    output_root = Path(args.output_root)
    atlas_id = require_bids_label(args.atlas_id, "--atlas-id")
    atlas_dirname = f"atlas-{atlas_id}"
    final_dir = output_root / atlas_dirname
    if final_dir.exists() and any(final_dir.iterdir()) and not args.overwrite:
        raise PackagingRefused(
            f"{final_dir} already exists and is not empty; pass --overwrite to replace it"
        )

    # ---- inputs -------------------------------------------------------------
    source_img, source_raw = load_3d(source, "--source")
    source_header = require_unambiguous_header(source_img, "--source")
    source_values = require_integer_labels(source_raw, "--source")
    ref_img, _ref_raw = load_3d(reference, "--reference")
    ref_header = require_unambiguous_header(ref_img, "--reference")

    labels, labels_info = parse_labels(Path(args.labels))
    declared = {i: lab for i, lab in labels.items() if i != 0}
    labels_info["background_index_excluded"] = 0
    labels_info["declared_parcels"] = len(declared)
    source_counts = label_counts(source_values)
    source_labels = set(source_counts) - {0}

    ref_meta = resolve_reference_metadata(reference, args, ref_img)
    src_meta = resolve_source_space(source, args.source_space)
    relation = classify_spaces(src_meta["space"], ref_meta["space"])

    identical = grids_identical(source_img, ref_img)
    if relation["same_space"]:
        resolved = METHOD_IDENTITY if identical else METHOD_WORLD_AFFINE
        reason = ("source and reference share the template space and the identical grid"
                  if identical else
                  "source and reference share the template space but not the grid")
    else:
        resolved = METHOD_ANTS_NN
        reason = ("source and reference are different templates; a nonlinear transform with "
                  "nearest-neighbour interpolation is mandatory")
    if args.method != METHOD_AUTO and args.method != resolved:
        raise PackagingRefused(
            f"--method {args.method} contradicts the measured relation: {reason} (expected "
            f"{resolved})"
        )

    # ---- optional transform / ANTs -----------------------------------------
    transform_record: dict | None = None
    ants_record: dict | None = None
    if resolved == METHOD_ANTS_NN:
        if args.transform is None:
            raise PackagingRefused(
                f"cross-template packaging from {src_meta['space']} to {ref_meta['space']} "
                "requires an explicit nonlinear --transform; an affine-only resample is never "
                "used as a fallback"
            )
        transform_record = inspect_transform(
            Path(args.transform), ref_img,
            acknowledge_nifti_displacement_convention=bool(
                args.acknowledge_itk_displacement_vector_convention),
        )
        ants = resolve_ants(args.ants_apply_transforms)

    # ---- resample -----------------------------------------------------------
    if resolved == METHOD_IDENTITY:
        out_values = source_values.copy()
    elif resolved == METHOD_WORLD_AFFINE:
        out_values = resample_world_affine_nearest(source_img, source_values, ref_img)
    else:
        ants_out = staging / "ants_out.nii.gz"
        ants_record = run_ants_nearest(ants, source, reference, Path(args.transform), ants_out)
        ants_img, ants_raw = load_3d(ants_out, "the antsApplyTransforms output")
        ants_header = require_unambiguous_header(ants_img, "the antsApplyTransforms output")
        ants_record["output_header"] = ants_header
        if not grids_identical(ants_img, ref_img):
            raise PackagingRefused(
                "the antsApplyTransforms output does not sit on the reference grid "
                f"(shape {list(ants_img.shape[:3])}, affine {np.asarray(ants_img.affine).tolist()})"
            )
        out_values = require_integer_labels(ants_raw, "the antsApplyTransforms output")

    out_labels = set(label_counts(out_values)) - {0}
    if not out_labels <= source_labels:
        raise PackagingRefused(
            f"the resampled volume contains labels that are absent from the source "
            f"({sorted(out_labels - source_labels)}); interpolation must never create labels"
        )

    # ---- write into staging -------------------------------------------------
    stem = f"atlas-{atlas_id}_space-{ref_meta['space']}_res-{ref_meta['res']}_dseg"
    staged_atlas = staging / atlas_dirname
    staged_atlas.mkdir(parents=True, exist_ok=True)
    dseg_path = staged_atlas / f"{stem}.nii.gz"
    tsv_path = staged_atlas / f"{stem}.tsv"
    json_path = staged_atlas / f"{stem}.json"
    desc_path = staged_atlas / f"atlas-{atlas_id}_description.json"
    manifest_path = staged_atlas / MANIFEST_FILENAME

    xform_code = args.output_xform_code if args.output_xform_code is not None else \
        int(ref_img.header["sform_code"])
    if xform_code not in ALLOWED_OUTPUT_XFORM_CODES:
        source_of_code = ("--output-xform-code" if args.output_xform_code is not None
                          else "the reference sform code")
        raise PackagingRefused(
            f"{source_of_code} is {xform_code}; the output xform code must be one of "
            f"{list(ALLOWED_OUTPUT_XFORM_CODES)} (1 scanner_anat, 2 aligned_anat, "
            "3 talairach). Code 0 (unknown) and codes above 3 are never written because "
            "readers disagree about what they mean for a packaged atlas."
        )
    write_dseg(dseg_path, out_values, ref_img, xform_code)

    validation = validate_output(dseg_path, ref_img, source_labels, declared,
                                 args.allow_empty_labels)
    if not validation["all_pass"]:
        failed = [c["check"] for c in validation["checks"] if not c["pass"]]
        raise PackagingRefused(
            "the packaged volume failed validation and was not written to the output root: "
            + "; ".join(failed)
        )

    build_tsv(tsv_path, declared, validation["counts"])

    # ---- portable references (1.0.3) ---------------------------------------
    # Resolved here, after every other guard, so a refusal still writes nothing.
    spatial_reference = resolve_spatial_reference(args, ref_meta)
    sources_record = resolve_sources(args)

    sidecar = {
        "Description": args.description
        or f"Discrete parcellation packaged by {SCRIPT_NAME} from {source.name}.",
        "Type": "discrete segmentation",
        "Space": ref_meta["space"],
        "Resolution": ref_meta["res"],
        "SpatialReference": spatial_reference["value"],
        "Sources": list(sources_record["entries"]),
        "LabelMap": tsv_path.name,
        "BackgroundValue": 0,
        "License": metadata["license"],
        "ReferencesAndLinks": _citation_links(metadata),
        "Columns": {
            "index": "Integer label value stored in the dseg volume.",
            "label": "Name of the parcel.",
            "voxel_count": "Number of voxels carrying this label in the packaged volume.",
        },
    }
    require_relocation_safe_sidecar(sidecar, local_path_needles(
        source, reference, args.labels, output_root, final_dir,
        args.source_atlas_json, args.transform,
    ))
    json_path.write_text(json.dumps(sidecar, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    atlas_description = {
        "Name": args.atlas_name or atlas_id,
        "Description": args.description
        or f"BIDS-Atlas packaging of {source.name} onto the {ref_meta['space']} reference grid.",
        "LevelType": "atlas",
        "Species": "Human",
        "License": metadata["license"],
        "ReferencesAndLinks": _citation_links(metadata),
        "SourceAtlases": {
            (comp["name"]): {
                "Name": comp["name"],
                "Description": comp.get("description", ""),
                "License": comp["license"],
                "ReferencesAndLinks": [comp["citation"]],
                **({"URL": comp["url"]} if "url" in comp else {}),
                **({"Version": comp["version"]} if "version" in comp else {}),
            }
            for comp in (metadata["source_atlases"] or [{
                "name": args.atlas_name or atlas_id,
                "license": metadata["license"],
                "citation": metadata["citation"],
                "description": args.description or "",
            }])
        },
    }
    desc_path.write_text(json.dumps(atlas_description, indent=2, sort_keys=True) + "\n",
                         encoding="utf-8")

    # ---- dataset root + manifest -------------------------------------------
    existing_desc = precheck_dataset_description(output_root, args.dataset_name)

    manifest = {
        "atlas_id": atlas_id,
        "generated_by": {"script": SCRIPT_NAME, "version": SCRIPT_VERSION,
                         "python": sys.version.split()[0], "nibabel": nib.__version__,
                         "numpy": np.__version__},
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "method": {"requested": args.method, "resolved": resolved, "reason": reason},
        "spaces": {"source": src_meta, "reference": ref_meta, "relation": relation},
        "source": {
            **file_record(source),
            **header_facts(source_img),
            "header": source_header,
            "labels_in_source": sorted(source_labels),
            "labelled_voxels": int(sum(v for k, v in source_counts.items() if k != 0)),
        },
        "labels_input": labels_info,
        "reference": {**file_record(reference), **header_facts(ref_img), "header": ref_header},
        "transform": transform_record,
        "ants": ants_record,
        # Pack-internal paths are relative to the directory that holds this
        # manifest, so the manifest stays true after the pack is copied (1.0.3).
        "outputs": [
            {"path": p.name, "sha256": sha256(p),
             "size_bytes": p.stat().st_size}
            for p in (dseg_path, tsv_path, json_path, desc_path)
        ],
        "paths": {
            "relative_to": "the directory that contains this manifest (the atlas directory)",
            "outputs": "pack-relative file names of the files written into the atlas directory",
            "dataset_description": (
                "'../dataset_description.json', i.e. the dataset root that travels with the pack"
            ),
            "inputs": (
                "source, reference, labels_input, transform, ants and "
                "metadata.source_atlas_json keep the original machine-local input paths and "
                "their checksums as provenance; no pack reference resolves them, and the pack "
                "stays readable without them"
            ),
        },
        "spatial_reference": spatial_reference,
        "sources": sources_record,
        "output_xform_code": int(xform_code),
        "metadata": {
            "license": metadata["license"],
            "citation": metadata["citation"],
            "source_atlases": metadata["source_atlases"],
            "source_atlas_json": str(args.source_atlas_json) if args.source_atlas_json else None,
            "source_atlas_json_sha256": (sha256(Path(args.source_atlas_json))
                                         if args.source_atlas_json else None),
            "license_status": metadata["license_status"],
            "allow_unresolved_license": metadata["allow_unresolved_license"],
            "unresolved_license_fields": metadata["unresolved_license_fields"],
            "redistribution_claimed": False,
        },
        "validation": validation,
        "claims": CLAIMS,
        "allow_empty_labels": bool(args.allow_empty_labels),
        "allow_unresolved_license": bool(args.allow_unresolved_license),
        # Never mirrors the raw CLI flag: a NIfTI-only acknowledgement is claimed
        # only when the transform really is a NIfTI displacement field, and is
        # null (not applicable) for an HDF5 transform or for a run with no
        # transform at all.
        "acknowledge_itk_displacement_vector_convention": nifti_convention_acknowledgement(
            transform_record),
        "nifti_displacement_vector_convention_note": (
            "applicable: the caller acknowledged the ITK LPS displacement-vector convention "
            "of a NIfTI warp, which cannot be verified from a NIfTI header"
            if transform_record is not None
            and transform_record.get("kind") == "nifti-displacement-field"
            else "not applicable: this run used no NIfTI displacement field, so no "
                 "displacement-vector convention acknowledgement is claimed"
        ),
    }

    # ---- move into place (only now, and only after every check passed) ------
    output_root.mkdir(parents=True, exist_ok=True)
    if final_dir.exists():
        shutil.rmtree(final_dir)
    shutil.move(str(staged_atlas), str(final_dir))
    try:
        ds_record = write_dataset_description(output_root, args.dataset_name, existing_desc)
        manifest["dataset_description"] = {
            # relative to the atlas directory that holds this manifest, so the
            # record keeps resolving when the dataset root is copied elsewhere
            "path": "../" + ds_record["path"].name,
            "sha256": sha256(ds_record["path"]),
            "written_by_this_run": ds_record["written"],
        }
        (final_dir / manifest_path.name).write_text(
            json.dumps(manifest, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    except Exception:
        # never leave a half-written atlas behind
        shutil.rmtree(final_dir, ignore_errors=True)
        if existing_desc is None:
            (output_root / "dataset_description.json").unlink(missing_ok=True)
        raise

    summary = {
        "atlas_id": atlas_id,
        "method": resolved,
        "relation": relation["relation"],
        "output_dir": str(final_dir),
        "dseg": str(final_dir / dseg_path.name),
        "tsv": str(final_dir / tsv_path.name),
        "manifest": str(final_dir / manifest_path.name),
        "labels_declared": len(declared),
        "labels_in_volume": len(validation["labels_in_volume"]),
        "empty_labels": validation["empty_labels"],
        "license_status": metadata["license_status"],
        "spatial_reference": spatial_reference["value"],
        "spatial_reference_source": spatial_reference["source"],
        "sources": list(sources_record["entries"]),
        "nifti_displacement_vector_convention_acknowledged":
            nifti_convention_acknowledgement(transform_record),
        "qsirecon_execution_validated": False,
    }
    return {"summary": summary, "manifest": manifest}


if __name__ == "__main__":
    raise SystemExit(main())
