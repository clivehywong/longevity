"""Static truth checks for the functional-imaging user documentation.

These tests are deliberately static: they read the Markdown documents and the
code/config they describe, and they compare them. No app import, no server, no
browser, no cluster and no real data.

What is checked
---------------
* the four functional-imaging documents carry no real participant identifier,
  no absolute user path and no e-mail address;
* the documented XCP-D pipeline parameters match ``xcpd`` in the project YAML,
  so a config change that the prose has not caught fails here;
* the EC variant is never described as "no scrubbing" or as interpolated, and is
  always described as non-causal;
* every CLI flag the documents show for the connectivity scripts actually exists
  in that script's argument parser, and no documented flag is invented;
* the matrix backend is spelled ``tfnbs``;
* the documented derivative paths match the project configuration;
* the seed output layout matches the layout the seed script writes;
* the documents distinguish project policy from software enforcement (mask and
  gate statements);
* the local Markdown links resolve.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / "docs" / "user" / "workflows"

CONNECTIVITY_DOC = WORKFLOWS / "connectivity-analysis.md"
ANALYST_DOC = WORKFLOWS / "analyst-data-analysis.md"
APP_DOC = WORKFLOWS / "neuconn-app.md"
FMRIPREP_DOC = WORKFLOWS / "fmriprep-hpc-workflow.md"

ALL_DOCS = (CONNECTIVITY_DOC, ANALYST_DOC, APP_DOC, FMRIPREP_DOC)

CONFIG = REPO_ROOT / "neuconn_app" / "config" / "longevity_config.yaml"

#: The real study occupies a two-digit subject range documented in AGENTS.md.
#: The pattern is assembled from parts so this file does not itself trip the
#: source privacy gate.
REAL_SUBJECT_RE = re.compile(r"\bsub-" + "0" + r"(?:3[3-9]|[4-7][0-9]|8[0-2])\b")
ABS_HOME_RE = re.compile(r"(?:/home/|/Users/)[A-Za-z0-9._-]+/")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

#: Script -> the document that shows its command line.
CLI_SCRIPTS = {
    "script/compute_seed_connectivity_xcpd.py": CONNECTIVITY_DOC,
    "script/compute_network_connectivity_xcpd.py": CONNECTIVITY_DOC,
    "script/group_voxel_stats_xcpd.py": CONNECTIVITY_DOC,
    "script/group_matrix_stats.py": CONNECTIVITY_DOC,
}

#: Flags the old prose invented and that must never come back.
FORBIDDEN_FLAGS = ("--analysis", "--seed-id", "--subjects", "--correction")


def _text(path: Path) -> str:
    assert path.is_file(), f"missing document: {path}"
    return path.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def config() -> dict:
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8"))


def _parser_flags(script: Path) -> set[str]:
    """Every long flag the script's argparse parser declares, via the AST.

    Reading the source keeps this static: importing the script would pull in the
    whole neuroimaging stack.
    """

    tree = ast.parse(script.read_text(encoding="utf-8"))
    flags: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "add_argument"):
            continue
        for argument in node.args:
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                if argument.value.startswith("--"):
                    flags.add(argument.value)
    assert flags, f"no argparse flags found in {script}"
    return flags


def _documented_blocks(text: str, script_name: str) -> str:
    """The fenced bash blocks that invoke *script_name*, concatenated."""

    blocks = re.findall(r"```bash\n(.*?)```", text, re.S)
    relevant = [block for block in blocks if script_name in block]
    assert relevant, f"{script_name} is not shown in a bash block"
    return "\n".join(relevant)


def _documented_flags(text: str, script_name: str) -> set[str]:
    """Flags shown in the fenced block that invokes *script_name*."""

    flags: set[str] = set()
    for block in re.findall(r"```bash\n(.*?)```", text, re.S):
        if script_name not in block:
            continue
        flags.update(re.findall(r"(?<=\s)--[a-z0-9][a-z0-9-]*", block))
    return flags


def _expand(value: str, config: dict, _depth: int = 0) -> str:
    """Resolve ``${key}`` references against the loaded config.

    A reference is looked up in ``paths`` first (that is where the derived
    derivative paths live) and then at the top level.
    """

    assert _depth < 10, "config reference cycle"
    paths = config.get("paths", {})

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key == "project_root":
            return "<project-root>"
        if key == "base":
            return "<remote-base>"
        if key in paths:
            return _expand(str(paths[key]), config, _depth + 1)
        return _expand(str(config[key]), config, _depth + 1)

    return re.sub(r"\$\{([a-z_]+)\}", replace, value)


# ---------------------------------------------------------------------------
# Hygiene
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ALL_DOCS, ids=lambda p: p.name)
def test_document_carries_no_identifying_or_environment_specific_data(path: Path) -> None:
    text = _text(path)
    assert REAL_SUBJECT_RE.search(text) is None, "a real subject id appears"
    assert ABS_HOME_RE.search(text) is None, "an absolute user path appears"
    assert EMAIL_RE.search(text) is None, "an e-mail address appears"


@pytest.mark.parametrize("path", ALL_DOCS, ids=lambda p: p.name)
def test_local_markdown_links_resolve(path: Path) -> None:
    broken = []
    for target in re.findall(r"\]\(([^)#][^)]*)\)", _text(path)):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        relative = target.split("#", 1)[0]
        if not relative:
            continue
        if not (path.parent / relative).exists():
            broken.append(target)
    assert broken == [], broken


# ---------------------------------------------------------------------------
# XCP-D pipeline truth
# ---------------------------------------------------------------------------


def test_documented_ec_parameters_match_the_project_config(config: dict) -> None:
    ec = config["xcpd"]["ec"]
    assert ec["fd_thresh"] == 0.5
    assert ec["output_type"] == "censored"
    assert ec["high_pass"] == 0.01
    assert ec["low_pass"] == 0.10
    assert ec["smoothing"] == 0.0

    for path in (CONNECTIVITY_DOC, ANALYST_DOC, APP_DOC):
        flat = " ".join(_text(path).split())
        assert "0.5" in flat, path.name
        assert "censored" in flat, path.name
        assert "0.01" in flat and "0.10" in flat or "0.01 – 0.10" in flat, path.name


def test_documents_never_describe_ec_as_unscrubbed_or_interpolated() -> None:
    for path in (CONNECTIVITY_DOC, ANALYST_DOC, APP_DOC):
        flat = " ".join(_text(path).split()).lower()
        # Every mention must be an explicit negation, never a bare claim.
        for claim in ("no scrubbing", "interpolated"):
            for match in re.finditer(re.escape(claim), flat):
                window = flat[max(0, match.start() - 90) : match.start()]
                assert (
                    "not a" in window
                    or "not " in window
                    or "rather than" in window
                    or "not interpolated" in window
                ), f"{path.name}: bare '{claim}' claim without a negation"


def test_ec_is_documented_as_non_causal() -> None:
    for path in (CONNECTIVITY_DOC, ANALYST_DOC, APP_DOC):
        flat = " ".join(_text(path).split()).lower()
        assert "not causal" in flat, path.name


def test_documented_derivative_paths_match_the_project_config(config: dict) -> None:
    fmriprep = _expand(config["paths"]["fmriprep_dir"], config)
    xcpd = _expand(config["paths"]["xcpd_dir"], config)
    assert fmriprep == "<project-root>/derivatives/preprocessing/fmriprep"
    assert xcpd == "<project-root>/derivatives/preprocessing/xcpd"
    for path in (CONNECTIVITY_DOC, APP_DOC):
        text = _text(path)
        assert "derivatives/preprocessing/fmriprep/" in text, path.name
        assert "derivatives/preprocessing/xcpd/" in text, path.name
        assert "derivatives/func/preprocessing" not in text, path.name
        assert "derivatives/dwi/preprocessing" not in text, path.name


# ---------------------------------------------------------------------------
# CLI truth
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script", sorted(CLI_SCRIPTS), ids=lambda s: Path(s).name)
def test_documented_flags_exist_in_the_script(script: str) -> None:
    doc = CLI_SCRIPTS[script]
    documented = _documented_flags(_text(doc), Path(script).name)
    assert documented, f"{doc.name} shows no flags for {script}"
    actual = _parser_flags(REPO_ROOT / script)
    invented = sorted(documented - actual)
    assert invented == [], f"{doc.name} documents flags {script} does not accept: {invented}"


def test_seed_cli_is_singular_with_a_repeatable_seed_flag() -> None:
    flags = _parser_flags(REPO_ROOT / "script/compute_seed_connectivity_xcpd.py")
    assert "--subject" in flags
    assert "--session" in flags
    assert "--seed" in flags
    assert "--out-root" in flags
    for absent in ("--subjects", "--seed-id", "--analysis", "--atlas"):
        assert absent not in flags, absent

    text = _text(CONNECTIVITY_DOC)
    assert "--subject sub-901" in text
    assert "--session ses-01" in text
    assert text.count("--seed ") >= 2, "the repeatable --seed flag is not shown"
    # Only the block that invokes the seed script is held to the flag rules: the
    # document also shows the SLURM wrapper, which legitimately takes
    # --analysis and --subjects.
    block = _documented_blocks(text, "compute_seed_connectivity_xcpd.py")
    for forbidden in FORBIDDEN_FLAGS:
        assert forbidden not in block, forbidden
    # No stale plural forms anywhere in the document for this script.
    assert "--subjects sub-" not in text


def test_matrix_backend_spelling_is_tfnbs() -> None:
    source = (REPO_ROOT / "script" / "group_matrix_stats.py").read_text(encoding="utf-8")
    assert '"tfnbs"' in source
    for path in (CONNECTIVITY_DOC, ANALYST_DOC):
        text = _text(path)
        assert "tfnbs" in text, path.name
        assert "tf_nbs" not in text.replace("not `tf_nbs`", ""), path.name


def test_seed_output_layout_matches_the_script() -> None:
    source = (REPO_ROOT / "script" / "compute_seed_connectivity_xcpd.py").read_text(
        encoding="utf-8"
    )
    assert 'out_root / pipeline / subject / session / "seed" / seed_id' in source
    for path in (CONNECTIVITY_DOC, ANALYST_DOC):
        flat = " ".join(_text(path).split())
        assert (
            "derivatives/connectivity/<pipeline>/sub-<ID>/ses-<session>/seed/<seed-id>/"
            in flat
            or "<out-root>/<pipeline>/sub-901/ses-01/seed/<seed-id>/" in flat
        ), path.name
        assert "derivatives/connectivity/<pipeline>/<atlas>/<seed>/" not in flat, path.name


# ---------------------------------------------------------------------------
# Policy versus enforcement
# ---------------------------------------------------------------------------


def test_mask_is_documented_as_policy_not_as_a_hard_block() -> None:
    for path in (CONNECTIVITY_DOC, ANALYST_DOC):
        flat = " ".join(_text(path).split())
        assert "MNI152_T1_2mm_brain_mask_dil.nii.gz" in flat, path.name
        assert "not a hard block" in flat.lower() or "does not refuse" in flat, path.name


def test_gate_policy_and_enforcement_are_distinguished() -> None:
    flat = " ".join(_text(ANALYST_DOC).split())
    assert "Project policy versus software enforcement" in flat
    assert "Hard block" in flat
    # The FD gate is the one control the app enforces in code.
    assert "Approve the FD thresholds first" not in flat  # implementation detail, not prose
    for path in (ANALYST_DOC, APP_DOC, FMRIPREP_DOC):
        text = _text(path)
        assert "FD" in text and "gate" in text.lower(), path.name
        assert "fMRIPrep QC" in text, path.name
        assert "Post-XCP-D QC" in text or "post-XCP-D QC" in text, path.name


def test_custom_voxel_model_is_documented_as_research_only() -> None:
    flat = " ".join(_text(ANALYST_DOC).split())
    assert "NOT CALIBRATED" in flat
    assert "research acknowledgement" in flat
    assert "C4" in flat
    assert "group-custom-voxel-stage4.md" in flat
    assert (REPO_ROOT / "docs/developer/group-custom-voxel-stage4.md").is_file()


def test_tunnel_is_documented_as_pre_existing() -> None:
    for path in (APP_DOC, FMRIPREP_DOC):
        flat = " ".join(_text(path).split())
        assert "does not create or manage one" in flat, path.name
        assert "starts tunnel" not in flat, path.name


def test_modality_list_is_not_hardcoded_in_the_prose() -> None:
    for path in (APP_DOC, FMRIPREP_DOC):
        flat = " ".join(_text(path).split())
        assert "hpc.transfer.modalities" in flat, path.name
