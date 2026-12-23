"""Hermetic synthetic XCP-D project fixtures for the unified seed catalog.

``SeedCatalog`` discovers parcels by reading the **column header** of every
``*_atlas-<id>_stat-mean_timeseries.tsv`` file under
``<bids_root>/derivatives/preprocessing/xcpd/<pipeline>/**/func/``.  The tests
that used to exercise that behaviour pointed at whatever XCP-D outputs happened
to be present in the developer's checkout, so they were silently empty (and
failed) everywhere else.

This module builds a small, deterministic, fully synthetic project tree that
goes through exactly the same discovery, label parsing, parcel counting,
network inference, seed-ID, filtering and grouping code paths:

* the on-disk layout, BIDS entities and file names are the ones XCP-D writes
  (``sub-<id>_ses-<id>_task-rest_space-MNI152NLin6Asym_atlas-<id>_stat-mean_timeseries.tsv``
  plus the ``.json`` sidecar, plus per-atlas ``stat-alff_bold`` decoys);
* the parcel label vocabularies are compact reconstructions of the real atlas
  label tables, so the fixture carries the real parcel counts (256 / 456 / 360 /
  333 / 50) and the real label shapes that network inference has to cope with:
  plain ``LH_Vis_1``, region-tagged ``LH_Cont_Par_1``, dash-style subcortical
  ``LH-Pu``, ``LH_Hippocampus``, ``Cerebellar_Region1``, Gordon ``L_Default_1``
  (including the ``L_None_*`` parcels), Glasser ``Right_V1`` and Tian
  ``HIP-head-m-rh``.

Provenance of the label vocabularies (nomenclature only - no imaging data and
no prepared atlas pack is read at test time):

* 4S256Parcels / 4S456Parcels - Schaefer 2018 cortical parcels plus the 56
  non-cortical 4S components, as published in the PennLINC AtlasPack label
  tables.
* Gordon - Gordon et al. 2016 333-parcel cortical parcellation labels.
* Glasser - HCP-MMP1 (Glasser et al. 2016) 360 cortical area names.
* Tian - Tian et al. 2020 subcortical atlas, 3T Scale III (50 regions), which is
  the label set the project's XCP-D ``atlas-Tian`` outputs carry.

What the fixture does **not** prove is documented in
``docs/developer/seed-catalog-test-fixtures.md``; the opt-in real-data
integration coverage lives in ``tests/test_seed_catalog_real_data_integration.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

PIPELINE = "fc"
SPACE = "MNI152NLin6Asym"
TASK = "rest"
SUBJECT = "sub-901"
SESSION = "ses-01"

ATLAS_IDS = ("4S256Parcels", "4S456Parcels", "Glasser", "Gordon", "Tian")

_FOUR_S_CORTICAL_SLOTS = {
    "4S256Parcels": {
        "LH": (
            ("Vis", None, 14),
            ("SomMot", None, 16),
            ("DorsAttn", "Post", 10),
            ("DorsAttn", "FEF", 2),
            ("DorsAttn", "PrCv", 1),
            ("SalVentAttn", "ParOper", 3),
            ("SalVentAttn", "FrOperIns", 4),
            ("SalVentAttn", "PFCl", 1),
            ("SalVentAttn", "Med", 3),
            ("Limbic", "OFC", 2),
            ("Limbic", "TempPole", 4),
            ("Cont", "Par", 3),
            ("Cont", "Temp", 1),
            ("Cont", "OFC", 1),
            ("Cont", "PFCl", 5),
            ("Cont", "pCun", 1),
            ("Cont", "Cing", 2),
            ("Default", "Temp", 5),
            ("Default", "Par", 4),
            ("Default", "PFC", 13),
            ("Default", "pCunPCC", 4),
            ("Default", "PHC", 1),
        ),
        "RH": (
            ("Vis", None, 15),
            ("SomMot", None, 19),
            ("DorsAttn", "Post", 10),
            ("DorsAttn", "FEF", 2),
            ("DorsAttn", "PrCv", 1),
            ("SalVentAttn", "TempOccPar", 3),
            ("SalVentAttn", "PrC", 1),
            ("SalVentAttn", "FrOperIns", 4),
            ("SalVentAttn", "Med", 3),
            ("Limbic", "OFC", 3),
            ("Limbic", "TempPole", 3),
            ("Cont", "Par", 3),
            ("Cont", "Temp", 1),
            ("Cont", "PFCv", 1),
            ("Cont", "PFCl", 7),
            ("Cont", "pCun", 1),
            ("Cont", "Cing", 2),
            ("Cont", "PFCmp", 2),
            ("Default", "Par", 3),
            ("Default", "Temp", 5),
            ("Default", "PFCv", 1),
            ("Default", "PFCdPFCm", 7),
            ("Default", "pCunPCC", 3),
        ),
    },
    "4S456Parcels": {
        "LH": (
            ("Vis", None, 31),
            ("SomMot", None, 37),
            ("DorsAttn", "Post", 17),
            ("DorsAttn", "FEF", 4),
            ("DorsAttn", "PrCv", 2),
            ("SalVentAttn", "ParOper", 4),
            ("SalVentAttn", "TempOcc", 1),
            ("SalVentAttn", "FrOperIns", 9),
            ("SalVentAttn", "PFCl", 1),
            ("SalVentAttn", "Med", 7),
            ("Limbic", "OFC", 5),
            ("Limbic", "TempPole", 8),
            ("Cont", "Par", 6),
            ("Cont", "Temp", 1),
            ("Cont", "OFC", 1),
            ("Cont", "PFCl", 8),
            ("Cont", "PFCv", 1),
            ("Cont", "pCun", 2),
            ("Cont", "Cing", 2),
            ("Cont", "PFCmp", 1),
            ("Default", "Temp", 10),
            ("Default", "Par", 7),
            ("Default", "PFC", 24),
            ("Default", "pCunPCC", 11),
        ),
        "RH": (
            ("Vis", None, 30),
            ("SomMot", None, 40),
            ("DorsAttn", "Post", 19),
            ("DorsAttn", "FEF", 3),
            ("DorsAttn", "PrCv", 1),
            ("SalVentAttn", "TempOccPar", 7),
            ("SalVentAttn", "PrC", 1),
            ("SalVentAttn", "FrOperIns", 8),
            ("SalVentAttn", "PFCl", 1),
            ("SalVentAttn", "Med", 8),
            ("Limbic", "OFC", 6),
            ("Limbic", "TempPole", 7),
            ("Cont", "Par", 6),
            ("Cont", "Temp", 2),
            ("Cont", "PFCv", 1),
            ("Cont", "PFCl", 15),
            ("Cont", "pCun", 2),
            ("Cont", "Cing", 2),
            ("Cont", "PFCmp", 2),
            ("Default", "Par", 5),
            ("Default", "Temp", 8),
            ("Default", "PFCv", 4),
            ("Default", "PFCdPFCm", 13),
            ("Default", "pCunPCC", 9),
        ),
    },
}
_FOUR_S_NONCORTICAL = (
    "LH-Pu", "LH-Ca", "LH-NAC", "LH-EXA",
    "LH-GPe", "LH-GPi", "LH-SNc_PBP_VTA", "LH-RN",
    "LH-SNr", "LH-VeP", "LH-HN", "LH-HTH",
    "LH-MN", "LH-STH", "RH-Pu", "RH-Ca",
    "RH-NAC", "RH-EXA", "RH-GPe", "RH-GPi",
    "RH-SNc_PBP_VTA", "RH-RN", "RH-SNr", "RH-VeP",
    "RH-HN", "RH-HTH", "RH-MN", "RH-STH",
    "LH-Pulvinar", "LH-Anterior", "LH-Medio_Dorsal", "LH-Ventral_Latero_Dorsal",
    "LH-Central_Lateral-Lateral_Posterior-Medial_Pulvinar", "LH-Ventral_Anterior", "LH-Ventral_Latero_Ventral", "RH-Pulvinar",
    "RH-Anterior", "RH-Medio_Dorsal", "RH-Ventral_Latero_Dorsal", "RH-Central_Lateral-Lateral_Posterior-Medial_Pulvinar",
    "RH-Ventral_Anterior", "RH-Ventral_Latero_Ventral", "LH_Hippocampus", "LH_Amygdala",
    "RH_Hippocampus", "RH_Amygdala", "Cerebellar_Region1", "Cerebellar_Region2",
    "Cerebellar_Region3", "Cerebellar_Region4", "Cerebellar_Region5", "Cerebellar_Region6",
    "Cerebellar_Region7", "Cerebellar_Region8", "Cerebellar_Region9", "Cerebellar_Region10",
)

_GORDON_NETWORK_SEQUENCE = {
    "L": (
        "Default", "SMhand", "SMmouth", "Default", "Visual", "Default",
        "FrontoParietal", "Visual", "FrontoParietal", "Auditory", "None", "MedialParietal",
        "ParietoOccip", "ParietoOccip", "Visual", "Visual", "Visual", "None",
        "None", "Visual", "CinguloOperc", "CinguloOperc", "VentralAttn", "FrontoParietal",
        "Default", "Default", "CinguloOperc", "CinguloOperc", "Salience", "SMhand",
        "SMhand", "SMhand", "SMhand", "CinguloOperc", "SMhand", "SMhand",
        "SMhand", "SMhand", "SMmouth", "CinguloOperc", "DorsalAttn", "DorsalAttn",
        "DorsalAttn", "Default", "SMhand", "SMhand", "SMhand", "SMhand",
        "DorsalAttn", "SMhand", "DorsalAttn", "DorsalAttn", "SMmouth", "SMhand",
        "DorsalAttn", "SMhand", "SMhand", "SMhand", "SMmouth", "VentralAttn",
        "VentralAttn", "VentralAttn", "CinguloOperc", "Auditory", "Auditory", "Auditory",
        "Auditory", "Auditory", "Auditory", "Auditory", "CinguloOperc", "CinguloOperc",
        "None", "DorsalAttn", "VentralAttn", "CinguloOperc", "Auditory", "FrontoParietal",
        "VentralAttn", "VentralAttn", "CinguloOperc", "CinguloOperc", "Salience", "CinguloOperc",
        "VentralAttn", "VentralAttn", "DorsalAttn", "DorsalAttn", "MedialParietal", "Visual",
        "DorsalAttn", "DorsalAttn", "MedialParietal", "Default", "DorsalAttn", "FrontoParietal",
        "Visual", "Visual", "Visual", "DorsalAttn", "CinguloOperc", "Auditory",
        "CinguloOperc", "Auditory", "CinguloOperc", "DorsalAttn", "DorsalAttn", "FrontoParietal",
        "FrontoParietal", "DorsalAttn", "CinguloOperc", "CinguloOperc", "DorsalAttn", "Default",
        "None", "Default", "Default", "None", "None", "None",
        "None", "None", "None", "None", "None", "Default",
        "Default", "None", "None", "ParietoOccip", "Visual", "Visual",
        "None", "None", "None", "Visual", "Visual", "Visual",
        "Visual", "Visual", "Visual", "None", "ParietoOccip", "None",
        "Default", "Default", "CinguloOperc", "FrontoParietal", "FrontoParietal", "Default",
        "Default", "Default", "CinguloOperc", "Default", "DorsalAttn", "Default",
        "Default", "VentralAttn", "None", "Auditory", "VentralAttn",
    ),
    "R": (
        "Default", "SMhand", "SMmouth", "Default", "Visual", "FrontoParietal",
        "FrontoParietal", "Visual", "FrontoParietal", "Auditory", "None", "MedialParietal",
        "ParietoOccip", "Visual", "Visual", "Visual", "None", "None",
        "CinguloOperc", "CinguloOperc", "FrontoParietal", "Salience", "Default", "CinguloOperc",
        "Default", "CinguloOperc", "CinguloOperc", "DorsalAttn", "SMhand", "SMhand",
        "CinguloOperc", "SMhand", "SMhand", "SMhand", "CinguloOperc", "SMmouth",
        "CinguloOperc", "DorsalAttn", "Default", "SMhand", "SMhand", "DorsalAttn",
        "SMhand", "SMhand", "SMhand", "SMhand", "DorsalAttn", "SMhand",
        "SMhand", "DorsalAttn", "SMmouth", "SMhand", "SMhand", "SMhand",
        "SMhand", "SMhand", "SMmouth", "CinguloOperc", "Default", "VentralAttn",
        "VentralAttn", "CinguloOperc", "Auditory", "Default", "VentralAttn", "Auditory",
        "VentralAttn", "VentralAttn", "Auditory", "VentralAttn", "Auditory", "Auditory",
        "CinguloOperc", "CinguloOperc", "DorsalAttn", "VentralAttn", "CinguloOperc", "Auditory",
        "FrontoParietal", "VentralAttn", "VentralAttn", "VentralAttn", "Auditory", "CinguloOperc",
        "CinguloOperc", "Salience", "CinguloOperc", "CinguloOperc", "DorsalAttn", "Visual",
        "DorsalAttn", "DorsalAttn", "MedialParietal", "Visual", "Visual", "Default",
        "Visual", "Default", "FrontoParietal", "FrontoParietal", "DorsalAttn", "Visual",
        "Visual", "Visual", "DorsalAttn", "Visual", "Auditory", "Auditory",
        "SMhand", "DorsalAttn", "FrontoParietal", "FrontoParietal", "CinguloOperc", "DorsalAttn",
        "FrontoParietal", "FrontoParietal", "Default", "Default", "None", "None",
        "None", "None", "None", "None", "None", "None",
        "None", "None", "Default", "None", "None", "Visual",
        "ParietoOccip", "ParietoOccip", "None", "None", "Visual", "Visual",
        "None", "None", "None", "None", "None", "None",
        "None", "Visual", "Visual", "Visual", "Visual", "Visual",
        "None", "ParietoOccip", "None", "Default", "Default", "CinguloOperc",
        "CinguloOperc", "FrontoParietal", "FrontoParietal", "Default", "Default", "Default",
        "Default", "Default", "Default", "FrontoParietal", "FrontoParietal", "Auditory",
        "Auditory", "Default", "VentralAttn", "VentralAttn",
    ),
}

_GLASSER_AREAS = (
    "V1", "MST", "V6", "V2", "V3", "V4",
    "V8", "4", "3b", "FEF", "PEF", "55b",
    "V3A", "RSC", "POS2", "V7", "IPS1", "FFC",
    "V3B", "LO1", "LO2", "PIT", "MT", "A1",
    "PSL", "SFL", "PCV", "STV", "7Pm", "7m",
    "POS1", "23d", "v23ab", "d23ab", "31pv", "5m",
    "5mv", "23c", "5L", "24dd", "24dv", "7AL",
    "SCEF", "6ma", "7Am", "7PL", "7PC", "LIPv",
    "VIP", "MIP", "1", "2", "3a", "6d",
    "6mp", "6v", "p24pr", "33pr", "a24pr", "p32pr",
    "a24", "d32", "8BM", "p32", "10r", "47m",
    "8Av", "8Ad", "9m", "8BL", "9p", "10d",
    "8C", "44", "45", "47l", "a47r", "6r",
    "IFJa", "IFJp", "IFSp", "IFSa", "p9-46v", "46",
    "a9-46v", "9-46d", "9a", "10v", "a10p", "10pp",
    "11l", "13l", "OFC", "47s", "LIPd", "6a",
    "i6-8", "s6-8", "43", "OP4", "OP1", "OP2-3",
    "52", "RI", "PFcm", "PoI2", "TA2", "FOP4",
    "MI", "Pir", "AVI", "AAIC", "FOP1", "FOP3",
    "FOP2", "PFt", "AIP", "EC", "PreS", "H",
    "ProS", "PeEc", "STGa", "PBelt", "A5", "PHA1",
    "PHA3", "STSda", "STSdp", "STSvp", "TGd", "TE1a",
    "TE1p", "TE2a", "TF", "TE2p", "PHT", "PH",
    "TPOJ1", "TPOJ2", "TPOJ3", "DVT", "PGp", "IP2",
    "IP1", "IP0", "PFop", "PF", "PFm", "PGi",
    "PGs", "V6A", "VMV1", "VMV3", "PHA2", "V4t",
    "FST", "V3CD", "LO3", "VMV2", "31pd", "31a",
    "VVC", "25", "s32", "pOFC", "PoI1", "Ig",
    "FOP5", "p10p", "p47r", "TGv", "MBelt", "LBelt",
    "A4", "STSva", "TE1m", "PI", "a32pr", "p24",
)

_TIAN_LABELS = (
    "HIP-head-m-rh", "HIP-head-l-rh", "HIP-body-rh", "HIP-tail-rh",
    "THA-VPm-rh", "THA-VPl-rh", "THA-VAi-rh", "THA-VAs-rh",
    "THA-DAm-rh", "THA-DAl-rh", "PUT-VA-rh", "PUT-DA-rh",
    "PUT-VP-rh", "PUT-DP-rh", "CAU-VA-rh", "CAU-DA-rh",
    "CAU-body-rh", "CAU-tail-rh", "lAMY-rh", "mAMY-rh",
    "THA-DP-rh", "NAc-shell-rh", "NAc-core-rh", "pGP-rh",
    "aGP-rh", "HIP-head-m-lh", "HIP-head-l-l", "HIP-body-l",
    "HIP-tail-lh", "THA-VPm-lh", "THA-VPl-lh", "THA-VAi-lh",
    "THA-VAs-lh", "THA-DAm-lh", "THA-DAl-lh", "PUT-VA-lh",
    "PUT-DA-l", "PUT-VP-lh", "PUT-DP-lh", "CAU-VA-lh",
    "CAU-DA-lh", "CAU-body-lh", "CAU-tail-lh", "lAMY-lh",
    "mAMY-lh", "THA-DP-lh", "NAc-shell-lh", "NAc-core-lh",
    "pGP-lh", "aGP-lh",
)

def _four_s_labels(atlas: str) -> list[str]:
    """Schaefer-style cortical block (LH then RH) followed by the 56 4S non-cortical parcels."""
    labels: list[str] = []
    slots = _FOUR_S_CORTICAL_SLOTS[atlas]
    for hemisphere in ("LH", "RH"):
        for network, region_tag, count in slots[hemisphere]:
            for index in range(1, count + 1):
                if region_tag is None:
                    labels.append(f"{hemisphere}_{network}_{index}")
                else:
                    labels.append(f"{hemisphere}_{network}_{region_tag}_{index}")
    labels.extend(_FOUR_S_NONCORTICAL)
    return labels


def _gordon_labels() -> list[str]:
    """Gordon parcels keep a per-network counter that runs on across hemispheres."""
    counters: dict[str, int] = {}
    labels: list[str] = []
    for hemisphere in ("L", "R"):
        for network in _GORDON_NETWORK_SEQUENCE[hemisphere]:
            counters[network] = counters.get(network, 0) + 1
            labels.append(f"{hemisphere}_{network}_{counters[network]}")
    return labels


def _glasser_labels() -> list[str]:
    """HCP-MMP1 areas are ordered right hemisphere first, then left."""
    return [f"Right_{area}" for area in _GLASSER_AREAS] + [
        f"Left_{area}" for area in _GLASSER_AREAS
    ]


def _tian_labels() -> list[str]:
    return list(_TIAN_LABELS)


_LABEL_BUILDERS = {
    "4S256Parcels": _four_s_labels,
    "4S456Parcels": _four_s_labels,
    "Gordon": lambda _atlas: _gordon_labels(),
    "Glasser": lambda _atlas: _glasser_labels(),
    "Tian": lambda _atlas: _tian_labels(),
}


def atlas_labels(atlas: str) -> list[str]:
    """Return the ordered parcel labels the fixture writes for *atlas*."""
    try:
        builder = _LABEL_BUILDERS[atlas]
    except KeyError:
        raise KeyError(f"unknown fixture atlas: {atlas!r}") from None
    return builder(atlas)


#: Parcel counts of the real atlases the fixture reconstructs.
EXPECTED_PARCEL_COUNTS = {
    "4S256Parcels": 256,
    "4S456Parcels": 456,
    "Glasser": 360,
    "Gordon": 333,
    "Tian": 50,
}


def timeseries_filename(
    atlas: str,
    *,
    subject: str = SUBJECT,
    session: str = SESSION,
    space: str = SPACE,
    task: str = TASK,
) -> str:
    """Return the XCP-D mean-timeseries file name for *atlas*."""
    return (
        f"{subject}_{session}_task-{task}_space-{space}"
        f"_atlas-{atlas}_stat-mean_timeseries.tsv"
    )


def func_dir(
    root: Path,
    *,
    pipeline: str = PIPELINE,
    subject: str = SUBJECT,
    session: str = SESSION,
) -> Path:
    """Return the XCP-D ``func`` directory for one subject/session under *root*."""
    return (
        Path(root)
        / "derivatives"
        / "preprocessing"
        / "xcpd"
        / pipeline
        / subject
        / session
        / "func"
    )


def write_timeseries_tsv(path: Path, labels: list[str], *, n_timepoints: int = 3) -> Path:
    """Write a compact XCP-D atlas timeseries table plus its JSON sidecar."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["\t".join(labels)]
    for row in range(n_timepoints):
        lines.append(
            "\t".join(
                f"{((column * 7 + row * 13) % 100) / 100:.2f}"
                for column in range(len(labels))
            )
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # XCP-D writes a JSON sidecar next to every atlas table; it must never be
    # mistaken for a timeseries table.
    path.with_suffix(".json").write_text(
        json.dumps({"AtlasName": path.name.split("_atlas-")[1].split("_stat-")[0]}) + "\n",
        encoding="utf-8",
    )
    return path


def build_xcpd_project(
    root: Path,
    *,
    pipeline: str = PIPELINE,
    subject: str = SUBJECT,
    session: str = SESSION,
    atlases: tuple[str, ...] = ATLAS_IDS,
    n_timepoints: int = 3,
    write_decoys: bool = True,
) -> Path:
    """Build a synthetic XCP-D project under *root* and return its ``func`` directory.

    Only the mean-timeseries tables carry parcel labels; the ``stat-alff_bold``
    decoys exist because real XCP-D runs write them and the catalog must keep
    ignoring them.
    """
    directory = func_dir(root, pipeline=pipeline, subject=subject, session=session)
    directory.mkdir(parents=True, exist_ok=True)
    for atlas in atlases:
        write_timeseries_tsv(
            directory / timeseries_filename(atlas, subject=subject, session=session),
            atlas_labels(atlas),
            n_timepoints=n_timepoints,
        )
        if write_decoys:
            (directory / (
                f"{subject}_{session}_task-{TASK}_space-{SPACE}"
                f"_atlas-{atlas}_stat-alff_bold.tsv"
            )).write_text("index\tname\n", encoding="utf-8")
    return directory
