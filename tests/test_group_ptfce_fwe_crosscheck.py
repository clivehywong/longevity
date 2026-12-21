"""Focused tests for the synthetic pTFCE ``fwe_p2z`` / ``fwe_z2p`` R cross-check.

Scope
-----
The cross-check under test (``script/ptfce_fwe_crosscheck.py`` +
``script/ptfce_fwe_crosscheck.R``) compares the corrected Python helpers in
``neuconn_app/utils/group_ptfce_adapter.py`` with the **pinned** R package
``pTFCE`` on a fixed grid of **scalar** cases.

* No map, no mask, no subject data, no inference, no ``smoothest`` and no
  ``randomise`` is involved.
* **No global Python/R parity claim is made.**  The recorded disagreements
  outside the solvable domain are deliberate and are asserted here.
* Nothing in the adapter is modified by this lane.

What these tests need
---------------------
The pure-Python tests need nothing but numpy and PyYAML.  The recorded-report
test needs the evidence written by the recorded run and skips when it is
absent.  The live R test starts a real ``Rscript`` and therefore stays **opt-in**
behind ``NEUCONN_PTFCE_R_CROSSCHECK=1``; the R execution of this lane is done by
the recorded heavy run, not by an ordinary test session.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DRIVER_PATH = REPO_ROOT / "script" / "ptfce_fwe_crosscheck.py"
R_SCRIPT_PATH = REPO_ROOT / "script" / "ptfce_fwe_crosscheck.R"
RECORDED_REPORT = (
    REPO_ROOT
    / "tmp"
    / "test-results"
    / "ptfce-r-review-fixes-20261221"
    / "run"
    / "crosscheck_report.json"
)
LIVE_ENV = "NEUCONN_PTFCE_R_CROSSCHECK"


def _load_driver():
    spec = importlib.util.spec_from_file_location("ptfce_fwe_crosscheck", DRIVER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["ptfce_fwe_crosscheck"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def driver():
    return _load_driver()


@pytest.fixture(scope="module")
def cases(driver):
    return driver.build_cases()


# ---------------------------------------------------------------------------
# Harness shape
# ---------------------------------------------------------------------------


def test_driver_and_r_script_are_shipped() -> None:
    assert DRIVER_PATH.is_file(), "the Python cross-check driver must be shipped"
    assert R_SCRIPT_PATH.is_file(), "the R cross-check script must be shipped"


def test_root_tolerance_is_1e_minus_3_z_and_never_1e_minus_6(driver) -> None:
    """Root comparisons use 1e-3 (in Z units), never 1e-6.

    The pinned R bisection stops when its bracket is 0.001 wide, so its returned
    Z is only guaranteed to lie within that final <= 0.001-wide bracket
    (<= 1e-3).  A 1e-6 tolerance would compare against the solver's stopping
    rule, not against the mathematics.
    """
    assert driver.ROOT_TOLERANCE == 1.0e-3
    assert driver.ROOT_TOLERANCE <= 1.0e-3
    assert driver.ROOT_TOLERANCE > 1.0e-6
    # the closed-form conversion is not a solver, so it is compared far tighter
    assert driver.Z2P_REL_TOLERANCE <= 1.0e-9
    # a collapsed search must miss the target by more than rounding can explain
    assert driver.COLLAPSE_RESIDUAL_MIN == 1.0e-6


def test_case_grid_covers_boundary_ulp_solvable_and_outside_domain(cases, driver) -> None:
    ids = {case.case_id for case in cases}
    assert any("boundary-exact" in case_id for case_id in ids)
    assert any("boundary-minus-1ulp" in case_id for case_id in ids)
    assert any("boundary-plus-1ulp" in case_id for case_id in ids)
    assert any(case_id.startswith("p2z-solvable-") for case_id in ids)
    assert any(case_id.startswith("p2z-unsolvable-") for case_id in ids)
    assert any(case_id.startswith("z2p-") for case_id in ids)

    kinds = {case.kind for case in cases}
    assert kinds == {"p2z", "z2p"}

    expectations = {case.expected for case in cases}
    assert driver.AGREE in expectations
    assert driver.PY_REFUSES_UNSOLVABLE in expectations
    assert driver.PY_REFUSES_INVALID_INPUT in expectations

    # the grid is deterministic and carries no real-data identifier
    assert len(ids) == len(cases)
    for case in cases:
        assert "sub-" not in case.case_id
        assert "derivatives" not in case.case_id


def test_boundary_cases_land_on_exact_float64_targets(cases, driver) -> None:
    """Every boundary case really reproduces the intended float64 target."""
    boundary = driver.adapter.FWE_P2Z_MAX_TARGET
    above = math.nextafter(boundary, math.inf)
    below = math.nextafter(boundary, -math.inf)
    seen = {"exact": 0, "below": 0, "above": 0}
    for case in cases:
        if not case.case_id.startswith("p2z-boundary-"):
            continue
        target = driver.target_of(case.resel_count, case.value)
        if "exact" in case.case_id:
            assert target == boundary
            seen["exact"] += 1
        elif "minus" in case.case_id:
            assert target == below
            seen["below"] += 1
        else:
            assert target == above
            seen["above"] += 1
    assert seen == {"exact": 4, "below": 4, "above": 4}


def test_grid_targets_above_the_boundary_are_exactly_the_refused_ones(cases, driver) -> None:
    """Refusal is decided by the target, not by an arbitrary constant."""
    boundary = driver.adapter.FWE_P2Z_MAX_TARGET
    for case in cases:
        if case.kind != "p2z":
            continue
        target = driver.target_of(case.resel_count, case.value)
        if not (0.0 < case.value < 1.0):
            assert case.expected == driver.PY_REFUSES_INVALID_INPUT
            continue
        unsolvable = target > boundary
        if case.expected == driver.PY_REFUSES_UNSOLVABLE:
            assert unsolvable, case.case_id
        elif case.expected == driver.AGREE:
            assert not unsolvable, case.case_id


# ---------------------------------------------------------------------------
# Python side (no R)
# ---------------------------------------------------------------------------


def test_python_side_expectations_hold(driver, cases) -> None:
    records = driver.compare(cases, None, python_only=True)
    assert records, "the driver must produce records"
    failures = [
        (record["case_id"], record["classification"], record["checks"])
        for record in records
        if not record["ok"]
    ]
    assert failures == []
    assert all(record["r"] is None for record in records)


def test_python_roots_match_the_independent_reference_within_1e_minus_3_z(
    driver, cases
) -> None:
    """Solvable roots agree with an independent reference root within 1e-3."""
    worst = 0.0
    checked = 0
    for case in cases:
        if case.kind != "p2z" or case.expected != driver.AGREE:
            continue
        python = driver.evaluate_python(case)
        assert python["status"] == "ok", case.case_id
        reference = driver.independent_root(python["target"])
        assert reference is not None, case.case_id
        difference = abs(python["result"] - reference)
        assert difference <= driver.ROOT_TOLERANCE, (case.case_id, difference)
        worst = max(worst, difference)
        checked += 1
    assert checked >= 10
    # The adapter returns the bisection's last midpoint, which is only guaranteed
    # to lie inside the final <= 0.001-wide bracket.  A 1e-6 tolerance would
    # therefore be wrong; this assertion documents that the recorded tolerance is
    # the honest one.
    assert worst > 1.0e-6


def test_refused_cases_carry_the_no_solution_message(driver, cases) -> None:
    for case in cases:
        if case.expected != driver.PY_REFUSES_UNSOLVABLE:
            continue
        python = driver.evaluate_python(case)
        assert python["status"] == "refused", case.case_id
        assert "no solution" in python["message"], case.case_id


# ---------------------------------------------------------------------------
# Configuration / hygiene
# ---------------------------------------------------------------------------


def test_driver_uses_only_configured_tool_paths_and_clears_shadowing_libs(
    driver, tmp_path, monkeypatch
) -> None:
    """Tool paths come from the configuration; R_LIBS / R_LIBS_SITE are cleared."""
    for path in (DRIVER_PATH, R_SCRIPT_PATH):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"/home/[A-Za-z0-9._-]+/", text), path.name
        assert "/usr/bin/Rscript" not in text, path.name

    # the durable library is passed through the environment, never hardcoded
    driver_text = DRIVER_PATH.read_text(encoding="utf-8")
    assert 'env["R_LIBS_USER"] = str(r_library)' in driver_text

    tools = driver.load_tool_config()
    assert set(tools) == {"ptfce_rscript", "ptfce_r_library", "ptfce_smoothest"}
    for key, value in tools.items():
        assert Path(value).is_absolute(), key

    # inherited library shadowing is removed before R starts
    assert driver.CLEARED_R_ENV_VARS == ("R_LIBS", "R_LIBS_SITE")
    captured: dict = {}

    class _Completed:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["env"] = kwargs["env"]
        return _Completed()

    monkeypatch.setattr(driver.subprocess, "run", fake_run)
    monkeypatch.setenv("R_LIBS", "/inherited/one")
    monkeypatch.setenv("R_LIBS_SITE", "/inherited/two")

    record = driver.run_r(
        rscript="/configured/Rscript",
        r_library="/configured/library",
        cases_path=tmp_path / "cases.tsv",
        out_path=tmp_path / "out.tsv",
        provenance_path=tmp_path / "provenance.txt",
        sources_path=tmp_path / "sources.txt",
    )

    env = captured["env"]
    assert "R_LIBS" not in env
    assert "R_LIBS_SITE" not in env
    assert env["R_LIBS_USER"] == "/configured/library"
    assert record["cleared_environment"] == ["R_LIBS", "R_LIBS_SITE"]
    assert record["inherited_shadowing_present"] == {
        "R_LIBS": True,
        "R_LIBS_SITE": True,
    }
    assert record["child_environment_library_variables"] == {
        "R_LIBS": "<absent>",
        "R_LIBS_SITE": "<absent>",
        "R_LIBS_USER": "/configured/library",
    }
    assert record["r_libs_user"] == "/configured/library"
    assert record["returncode"] == 0


def test_load_tool_config_refuses_an_unconfigured_tool(driver, tmp_path) -> None:
    payload = tmp_path / "empty.yaml"
    payload.write_text("external_tools:\n  ptfce_rscript: ''\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        driver.load_tool_config(payload)


def _code_only(path: Path) -> str:
    """The file's executable text with comments and string literals removed.

    The docstrings of this lane deliberately *name* the tools it refuses to
    use, so the hygiene checks below must look at code only.
    """
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".R":
        return "\n".join(
            line for line in text.splitlines() if not line.strip().startswith("#")
        )
    import io
    import tokenize

    pieces: list[str] = []
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type in (tokenize.COMMENT, tokenize.STRING):
            continue
        pieces.append(token.string)
    return " ".join(pieces)


def test_r_script_calls_only_the_helpers_and_records_library_provenance() -> None:
    text = R_SCRIPT_PATH.read_text(encoding="utf-8")
    assert "pTFCE::fwe.p2z" in text
    assert "pTFCE::fwe.z2p" in text
    code = _code_only(R_SCRIPT_PATH)
    for forbidden in ("ptfce(", "readNIfTI", "randomise", "smoothest("):
        assert forbidden not in code, forbidden
    # the R side records where the packages really came from
    assert "find.package" in code
    assert ".libPaths()" in code
    assert "getNamespaceInfo" in code
    assert 'env_or_empty("R_LIBS")' in code
    assert 'env_or_empty("R_LIBS_SITE")' in code


def test_driver_touches_no_map_and_no_inference() -> None:
    code = _code_only(DRIVER_PATH)
    for forbidden in ("nibabel", "readNIfTI", "randomise", "run_ptfce_one_sided"):
        assert forbidden not in code, forbidden


# ---------------------------------------------------------------------------
# Recorded evidence
# ---------------------------------------------------------------------------


def _recorded_report() -> dict:
    override = os.environ.get("NEUCONN_PTFCE_R_CROSSCHECK_REPORT")
    path = Path(override) if override else RECORDED_REPORT
    if not path.is_file():
        pytest.skip(f"no recorded cross-check report at {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def test_recorded_report_is_consistent(driver) -> None:
    report = _recorded_report()
    assert report["schema"] == driver.SCHEMA
    assert report["no_global_parity_claim"] is True
    assert report["python_only"] is False

    tools = driver.load_tool_config()
    assert report["tool_config"]["ptfce_rscript"] == tools["ptfce_rscript"]
    assert report["tool_config"]["ptfce_r_library"] == tools["ptfce_r_library"]
    assert report["tool_config"]["ptfce_smoothest"] == tools["ptfce_smoothest"]
    # no map is involved, so FSL smoothest must never have been run
    assert report["tool_config"]["smoothest_used"] is False

    provenance = report["r"]["provenance"]
    assert provenance["r_version_string"]
    assert provenance["ptfce_version"] == report["python"]["pinned_ptfce_version"]
    for dependency in ("oro_nifti_version", "mmand_version", "methods_version"):
        assert provenance[dependency]

    assert report["r"]["invocation"]["returncode"] == 0
    assert report["boundary_cross_check"]["bit_identical"] is True

    assert report["gates"] == {name: True for name in report["gates"]}
    assert report["summary"]["n_unexpected_disagreement"] == 0
    assert report["summary"]["n_not_ok"] == 0
    assert report["summary"]["max_python_r_root_difference"] <= driver.ROOT_TOLERANCE
    assert all(record["ok"] for record in report["cases"])

    # the intentional disagreements are present and classified
    refusals = [
        record
        for record in report["cases"]
        if record["classification"] == driver.PY_REFUSES_UNSOLVABLE
    ]
    assert refusals
    bands = {record["r_band"] for record in refusals}
    assert bands == {"collapsed_on_search_floor", "zero_threshold"}
    for record in refusals:
        assert record["r"]["status"] == "ok"
        assert record["r_target_solvable_on_domain"] is False
        assert record["python"]["status"] == "refused"


    # the disagreement reading is only valid with the recorded preconditions
    preconditions = report["disagreement_preconditions"]
    assert preconditions["r_fwe_p2z_body_recorded"] is True
    assert preconditions["r_fwe_p2z_body_has_expected_guard"] is True
    assert preconditions["r_fwe_p2z_body_has_expected_loop"] is True
    assert preconditions["r_target_bit_identical_for_every_p2z_case"] is True
    assert all(preconditions.values())

    sources = report["r"]["function_sources_text"]
    body = driver._section(
        sources, "---- pTFCE::fwe.p2z ----", "---- pTFCE::fwe.z2p ----"
    )
    assert "if (p > 0.5)" in body
    assert "while (u - l > 0.001)" in body

    library = report["r"]["library_resolution"]
    assert library["lib_paths"]
    assert library["find_package_ptfce"].endswith("pTFCE")
    assert library["ptfce_resolved_from_configured_library"] is True
    assert library["ptfce_namespace_under_configured_library"] is True
    # library shadowing is prevented: the child process was handed neither
    # R_LIBS nor R_LIBS_SITE, and only the configured user library
    child = library["child_environment_library_variables"]
    assert child["R_LIBS"] == "<absent>"
    assert child["R_LIBS_SITE"] == "<absent>"
    assert child["R_LIBS_USER"] == report["tool_config"]["ptfce_r_library"]
    # R's own startup view is provenance only (R repopulates R_LIBS_SITE itself)
    assert set(library["r_startup_library_variables"]) == {
        "R_LIBS",
        "R_LIBS_SITE",
        "R_LIBS_USER",
    }

    gates = report["gates"]
    for name in (
        "r_lib_paths_recorded",
        "r_find_package_ptfce_recorded",
        "r_ptfce_resolved_from_configured_library",
        "r_ptfce_namespace_under_configured_library",
        "r_libs_and_r_libs_site_cleared_before_r_start",
        "r_libs_user_set_to_configured_library",
        "disagreement_preconditions_hold",
    ):
        assert gates[name] is True, name

    # every p2z case must solve for a bit-identical target on both sides
    p2z = [record for record in report["cases"] if record["kind"] == "p2z"]
    assert p2z
    for record in p2z:
        assert record["checks"]["r_target_bit_identical_to_python"] is True, (
            record["case_id"]
        )
        assert record["r_target_bit_identical_to_python"] is True, record["case_id"]

    collapsed = [
        record
        for record in report["cases"]
        if record.get("r_band") == "collapsed_on_search_floor"
    ]
    assert collapsed
    for record in collapsed:
        # a collapse must sit on the search floor and demonstrably miss the target
        assert record["r_result_offset_from_z_min"] <= driver.ROOT_TOLERANCE
        assert record["checks"]["r_result_within_root_tolerance_of_z_min"] is True
        assert record["checks"]["r_result_residual_is_nontrivial"] is True
        assert record["r_result_residual"] > driver.COLLAPSE_RESIDUAL_MIN

    zero = [
        record
        for record in report["cases"]
        if record.get("r_band") == "zero_threshold"
    ]
    assert zero
    for record in zero:
        assert record["r"]["result"] == 0.0
        assert record["checks"]["r_result_is_zero_threshold"] is True

    # the exact-boundary case stays a *solvable* case whose overshoot is inside
    # the final <= 0.001-wide bracket; one ULP above has no root at all
    exact = [
        record for record in report["cases"] if "boundary-exact" in record["case_id"]
    ]
    plus_ulp = [
        record
        for record in report["cases"]
        if "boundary-plus-1ulp" in record["case_id"]
    ]
    assert exact and plus_ulp
    for record in exact:
        assert record["target_solvable_on_domain"] is True
        assert record["r_offset_from_independent_root"] <= driver.ROOT_TOLERANCE
        assert record["classification"] == driver.AGREE
    for record in plus_ulp:
        assert record["r_target_solvable_on_domain"] is False
        assert record["classification"] == driver.PY_REFUSES_UNSOLVABLE


# ---------------------------------------------------------------------------
# Opt-in live R run
# ---------------------------------------------------------------------------


def test_live_r_crosscheck_when_enabled(driver, tmp_path) -> None:
    if os.environ.get(LIVE_ENV) != "1":
        pytest.skip(
            f"set {LIVE_ENV}=1 to run the live R cross-check; the recorded heavy "
            "run is the lane that normally executes R"
        )
    exit_code = driver.main(["--out-dir", str(tmp_path)])
    assert exit_code == 0
    report = json.loads((tmp_path / "crosscheck_report.json").read_text(encoding="utf-8"))
    assert report["summary"]["n_unexpected_disagreement"] == 0
    assert all(report["gates"].values())
    assert report["boundary_cross_check"]["bit_identical"] is True
    assert all(report["disagreement_preconditions"].values())
    library = report["r"]["library_resolution"]
    assert library["ptfce_resolved_from_configured_library"] is True
    assert library["child_environment_library_variables"]["R_LIBS"] == "<absent>"
    assert library["child_environment_library_variables"]["R_LIBS_SITE"] == "<absent>"
