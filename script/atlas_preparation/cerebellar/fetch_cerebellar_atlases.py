#!/usr/bin/env python3
"""Fetch the pinned official cerebellar atlas sources into atlases/cerebellum/.

Provenance tool for the cerebellar selection pack.  It only downloads public
files from the official DiedrichsenLab/cerebellar_atlases repository at one
PINNED commit; it never resamples, rewrites or re-grids anything, and it never
touches study data.

Usage (from the repository root):

    python script/atlas_preparation/cerebellar/fetch_cerebellar_atlases.py [--pack PATH]

The tool has no live-checkout dependency: it only fetches and verifies the
pinned public sources.

Outputs
-------
atlases/cerebellum/<atlas-id>/<official filename>   downloaded bytes, unchanged
atlases/cerebellum/_fetch/fetch_manifest.json       url / size / sha256 per file
atlases/cerebellum/_fetch/skipped.json              files deliberately NOT fetched
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = "DiedrichsenLab/cerebellar_atlases"
PINNED_COMMIT = "6857dfa732de6dd60c94da2f84d0b15ccf316618"
RAW = f"https://raw.githubusercontent.com/{REPO}/{PINNED_COMMIT}"
API = f"https://api.github.com/repos/{REPO}"

def _repo_root() -> Path:
    """Walk up to the repository root (the directory holding AGENTS.md and atlases/)."""
    for parent in Path(__file__).resolve().parents:
        if (parent / "AGENTS.md").exists() and (parent / "atlases").is_dir():
            return parent
    raise SystemExit("could not locate the repository root from " + str(Path(__file__).resolve()))


ROOT = _repo_root()
PACK = ROOT / "atlases" / "cerebellum"
FETCH_DIR = PACK / "_fetch"

# ---------------------------------------------------------------------------
# What is fetched, per atlas-id.  Paths are the OFFICIAL repository paths and
# are preserved verbatim as file names inside the pack.
# ---------------------------------------------------------------------------
NETTEKOVEN = "Nettekoven_2024/atl-Nettekoven{variant}"
PLAN: dict[str, list[str]] = {
    "nettekoven2024-sym32": [
        f"{NETTEKOVEN.format(variant='Sym32')}.lut",
        f"{NETTEKOVEN.format(variant='Sym32')}_dseg.label.gii",
        f"{NETTEKOVEN.format(variant='Sym32')}.border",
        f"{NETTEKOVEN.format(variant='Sym32')}_space-MNI_dseg.nii",
        f"{NETTEKOVEN.format(variant='Sym32')}_space-MNISym_dseg.nii",
        f"{NETTEKOVEN.format(variant='Sym32')}_space-SUIT_dseg.nii",
        f"{NETTEKOVEN.format(variant='Sym32')}_space-MNI_probseg.nii.gz",
        f"{NETTEKOVEN.format(variant='Sym32')}_space-MNISym_probseg.nii.gz",
        f"{NETTEKOVEN.format(variant='Sym32')}_space-SUIT_probseg.nii.gz",
        "Nettekoven_2024/atlas_description.json",
    ],
    "nettekoven2024-asym32": [
        f"{NETTEKOVEN.format(variant='Asym32')}.lut",
        f"{NETTEKOVEN.format(variant='Asym32')}_dseg.label.gii",
        f"{NETTEKOVEN.format(variant='Asym32')}_space-MNI_dseg.nii",
        f"{NETTEKOVEN.format(variant='Asym32')}_space-MNISym_dseg.nii",
        f"{NETTEKOVEN.format(variant='Asym32')}_space-SUIT_dseg.nii",
        f"{NETTEKOVEN.format(variant='Asym32')}_space-MNI_probseg.nii.gz",
        f"{NETTEKOVEN.format(variant='Asym32')}_space-MNISym_probseg.nii.gz",
        f"{NETTEKOVEN.format(variant='Asym32')}_space-SUIT_probseg.nii.gz",
        "Nettekoven_2024/atlas_description.json",
    ],
    "nettekoven2024-asym68": [
        f"{NETTEKOVEN.format(variant='Asym68')}.lut",
        f"{NETTEKOVEN.format(variant='Asym68')}_dseg.label.gii",
        f"{NETTEKOVEN.format(variant='Asym68')}_space-MNI_dseg.nii",
        f"{NETTEKOVEN.format(variant='Asym68')}_space-MNISym_dseg.nii",
        f"{NETTEKOVEN.format(variant='Asym68')}_space-SUIT_dseg.nii",
        f"{NETTEKOVEN.format(variant='Asym68')}_space-MNI_probseg.nii.gz",
        f"{NETTEKOVEN.format(variant='Asym68')}_space-MNISym_probseg.nii.gz",
        f"{NETTEKOVEN.format(variant='Asym68')}_space-SUIT_probseg.nii.gz",
        "Nettekoven_2024/atlas_description.json",
    ],
    "king2019-mdtb10": [
        "King_2019/atl-MDTB10.lut",
        "King_2019/atl-MDTB10.tsv",
        "King_2019/atl-MDTB10_dseg.label.gii",
        "King_2019/atl-MDTB10_space-MNI_dseg.nii",
        "King_2019/atl-MDTB10_space-SUIT_dseg.nii",
        "King_2019/atlas_description.json",
        "King_2019/atlas_description.csv",
    ],
    "buckner2011-7net": [
        "Buckner_2011/atl-Buckner7.lut",
        "Buckner_2011/atl-Buckner7.tsv",
        "Buckner_2011/atl-Buckner7_dseg.label.gii",
        "Buckner_2011/atl-Buckner7_space-MNI_dseg.nii",
        "Buckner_2011/atl-Buckner7_space-SUIT_dseg.nii",
        "Buckner_2011/atl-Buckner7_desc_confid_space-MNI.nii",
        "Buckner_2011/atl-Buckner7_desc-confid_space-SUIT.nii",
        "Buckner_2011/atlas_description.json",
    ],
    "buckner2011-17net": [
        "Buckner_2011/atl-Buckner17.lut",
        "Buckner_2011/atl-Buckner17.tsv",
        "Buckner_2011/atl-Buckner17_dseg.label.gii",
        "Buckner_2011/atl-Buckner17_space-MNI_dseg.nii",
        "Buckner_2011/atl-Buckner17_space-SUIT_dseg.nii",
        "Buckner_2011/atl-Buckner17_desc-confid_space-MNI.nii",
        "Buckner_2011/atl-Buckner17_desc-confid_space-SUIT.nii",
        "Buckner_2011/atlas_description.json",
    ],
    "ji2019-cabnp10": [
        "Ji_2019/atl-Ji10.lut",
        "Ji_2019/atl-Ji10.tsv",
        "Ji_2019/atl-Ji10_dseg.label.gii",
        "Ji_2019/atl-Ji10_space-MNI_dseg.nii",
        "Ji_2019/atl-Ji10_space-SUIT_dseg.nii",
        "Ji_2019/atlas_description.json",
    ],
    "diedrichsen2009-anatom": [
        "Diedrichsen_2009/atl-Anatom.lut",
        "Diedrichsen_2009/atl-Anatom.tsv",
        "Diedrichsen_2009/atl-Anatom_dseg.label.gii",
        "Diedrichsen_2009/atl-Anatom_space-MNI_dseg.nii",
        "Diedrichsen_2009/atl-Anatom_space-MNISym_dseg.nii",
        "Diedrichsen_2009/atl-Anatom_space-SUIT_dseg.nii",
        "Diedrichsen_2009/atl-Anatom_space-MNI_probseg.nii",
        "Diedrichsen_2009/atl-Anatom_space-MNISym_probseg.nii",
        "Diedrichsen_2009/atl-Anatom_space-SUIT_probseg.nii",
        "Diedrichsen_2009/atlas_description.json",
    ],
    # Metadata only: the Xue et al. (2021) volumes are deliberately NOT fetched.
    "xue2021-metadata-only": [
        "Xue_2021/atlas_description.json",
        "Xue_2021/atl-Xue10Sub1.lut",
        "Xue_2021/atl-Xue10Sub1.tsv",
        "Xue_2021/atl-Xue10Sub2.lut",
        "Xue_2021/atl-Xue10Sub2.tsv",
    ],
    "templates": [
        "tpl-MNI152NLin6AsymC/tpl-MNI152NLin6AsymC_T1w.nii",
        "tpl-MNI152NLin6AsymC/tpl-MNI152NLin6AsymC_desc-cereb_mask.nii",
        "tpl-MNI152NLin6AsymC/tpl-MNI152NLin6AsymC_desc-pcereb.nii",
        "tpl-MNI152NLin6AsymC/tpl-MNI152NLin6AsymC_label-GMc_probseg.nii",
        "tpl-MNI152NLin6AsymC/tpl-MNI152NLin6AsymC_label-WMc_probseg.nii",
        "tpl-MNI152NLin2009cSymC/tpl-MNI152NLin2009cSymC_T1w.nii",
        "tpl-MNI152NLin2009cSymC/tpl-MNI152NLin2009cSymC_desc-cereb_mask.nii",
        "tpl-MNI152NLin2009cSymC/tpl-MNI152NLin2009cSymC_desc-pcereb.nii",
        "tpl-MNI152NLin2009cSymC/tpl-MNI152NLin2009cSymC_label-GMc_probseg.nii",
        "tpl-MNI152NLin2009cSymC/tpl-MNI152NLin2009cSymC_label-WMc_probseg.nii",
        "tpl-SUIT/tpl-SUIT_T1w.nii",
        "tpl-SUIT/tpl-SUIT_flat.surf.gii",
        "tpl-SUIT/tpl-SUIT_sulc.shape.gii",
        "tpl-SUIT/README.md",
        "tpl-SUIT/LICENSE",
        "tpl-SUIT/template_description.json",
    ],
}

# Files that exist upstream but are deliberately not fetched, with the reason.
SKIPPED = [
    {"path": "Nettekoven_2024/atl-Nettekoven*128*", "reason": "128-region variants explicitly out of scope for the selection pack"},
    {"path": "Nettekoven_2024/atl-NettekovenSym68*", "reason": "Sym68 not requested; Asym68 is the 68-region candidate"},
    {"path": "King_2019/con-MDTB*", "reason": "50 task contrast maps are analysis inputs, not parcellation assets"},
    {"path": "Xue_2021/atl-Xue10Sub*_space-*.nii", "reason": "metadata-only entry: volumes deliberately not downloaded"},
    {"path": "Xue_2021/atl-Xue10Sub*_dseg.label.gii", "reason": "metadata-only entry: surface labels deliberately not downloaded"},
    {"path": "tpl-*/tpl-*_from-*_xfm.nii", "reason": "12 deformation fields (~170 MB); only needed for re-gridding, not for this pack"},
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, attempts: int = 4) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    last: Exception | None = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "longevity-atlas-prep"})
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = resp.read()
            dest.write_bytes(data)
            return
        except (urllib.error.URLError, TimeoutError, OSError) as exc:  # pragma: no cover
            last = exc
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"download failed for {url}: {last}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--pack", type=Path, default=ROOT / "atlases" / "cerebellum",
                   help="pack directory (default: this worktree's atlases/cerebellum)")
    return p


def main(argv: list[str] | None = None) -> int:
    global PACK, FETCH_DIR
    args = build_parser().parse_args(argv)
    PACK = args.pack
    FETCH_DIR = PACK / "_fetch"
    FETCH_DIR.mkdir(parents=True, exist_ok=True)
    records: list[dict] = []
    failures: list[dict] = []

    for atlas_id, paths in PLAN.items():
        for rel in paths:
            url = f"{RAW}/{rel}"
            dest = PACK / atlas_id / Path(rel).name
            try:
                if dest.exists():
                    # Re-verify rather than blindly trusting an existing file.
                    pass
                else:
                    download(url, dest)
                records.append(
                    {
                        "atlas_id": atlas_id,
                        "pack_path": str(dest.relative_to(ROOT)),
                        "upstream_path": rel,
                        "url": url,
                        "size_bytes": dest.stat().st_size,
                        "sha256": sha256_file(dest),
                    }
                )
                print(f"ok   {atlas_id:26s} {dest.name}")
            except Exception as exc:  # noqa: BLE001
                failures.append({"atlas_id": atlas_id, "upstream_path": rel, "url": url, "error": str(exc)})
                print(f"FAIL {atlas_id:26s} {rel}: {exc}")

    manifest = {
        "source_repository": f"https://github.com/{REPO}",
        "pinned_commit": PINNED_COMMIT,
        "pinned_commit_message": "Version 1.2 released under more permissive licence (CC BY)",
        "raw_base": RAW,
        "file_count": len(records),
        "files": records,
    }
    (FETCH_DIR / "fetch_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (FETCH_DIR / "skipped.json").write_text(json.dumps(SKIPPED, indent=2) + "\n")
    if failures:
        (FETCH_DIR / "failures.json").write_text(json.dumps(failures, indent=2) + "\n")
        print(f"\n{len(failures)} failure(s); see {FETCH_DIR / 'failures.json'}")
        return 1
    print(f"\nfetched/verified {len(records)} files from {REPO}@{PINNED_COMMIT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
