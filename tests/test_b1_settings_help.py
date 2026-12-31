"""Track B Settings, stage B1 static tests.

Scope is exactly ``neuconn_app/pages_settings/settings_page.py``. The tests
enumerate all 28 in-scope high-risk entries from the committed registry and
prove, for each: the exact registered canonical help key, an unconditionally
visible inline guidance caption, the page documentation caption, accurate
on-disk vs in-memory wording, and synthetic-only examples.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT / "script"))

from utils import ui_help  # noqa: E402

HIGH_RISK = REPO_ROOT / "neuconn_app" / "config" / "ui_help" / "high_risk_actions.json"

SOURCE = "neuconn_app/pages_settings/settings_page.py"

REAL_ID_RE = re.compile(r"\bsub-0(?:3[3-9]|[4-7][0-9]|8[0-2])\b")
ABS_HOME_RE = re.compile(r"(?:/home/|/Users/)[A-Za-z0-9._-]+/")

#: The refined section-specific keys that replace the generic
#: ``admin.apply_settings`` / definition keys for this page.
REFINED_KEYS = (
    "admin.apply_section_settings",
    "admin.save_configuration_file",
    "admin.reset_configuration_to_defaults",
    "admin.apply_uploaded_configuration",
    "admin.save_roi_definition",
    "admin.add_roi_definition",
    "admin.delete_roi_definition",
    "admin.update_qc_profile",
    "admin.add_qc_profile",
    "admin.delete_qc_profile",
    "control.set_config_option",
)

#: Keys whose ROI control writes to disk immediately. The main YAML Save is
#: conflict-checked and backup-producing, so its contract is tested separately.
ON_DISK_KEYS = (
    "admin.save_roi_definition",
    "admin.add_roi_definition",
    "admin.delete_roi_definition",
)

#: Keys whose control only changes the configuration held in this session.
IN_MEMORY_KEYS = (
    "admin.apply_section_settings",
    "admin.reset_configuration_to_defaults",
    "admin.apply_uploaded_configuration",
    "admin.update_qc_profile",
    "admin.add_qc_profile",
    "admin.delete_qc_profile",
)


def _literal(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = [_literal(v) for v in node.values]
        concrete = [p for p in parts if p]
        return "".join(concrete) if concrete else None
    return None


def _canonical_tooltip_key(node):
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if not (
        isinstance(func, ast.Attribute)
        and func.attr == "resolve_tooltip"
        and isinstance(func.value, ast.Name)
        and func.value.id == "ui_help"
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ):
        return None
    return node.args[0].value


def _canonical_guidance_key(node):
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if not (
        isinstance(func, ast.Attribute)
        and func.attr == "inline_guidance"
        and isinstance(func.value, ast.Name)
        and func.value.id == "ui_help"
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ):
        return None
    return node.args[0].value


def _entries() -> list[dict]:
    document = json.loads(HIGH_RISK.read_text(encoding="utf-8"))
    return [a for a in document["actions"] if a["anchor"]["source"] == SOURCE]


def _tree():
    return ast.parse((REPO_ROOT / SOURCE).read_text(encoding="utf-8"))


def _find_controls(tree, widget, label, key):
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != widget:
            continue
        nl = _literal(node.args[0]) if node.args else None
        nk = next(
            (_literal(kw.value) for kw in node.keywords if kw.arg == "key"), None
        )
        if nl == label and nk == key:
            out.append(node)
    return out


def _click_only_ids(tree) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if isinstance(test, ast.Call) and isinstance(test.func, ast.Attribute):
            if test.func.attr in {"button", "checkbox", "toggle", "form_submit_button"}:
                for stmt in node.body:
                    for inner in ast.walk(stmt):
                        ids.add(id(inner))
    return ids


def _visible_guidance_keys(tree) -> set[str]:
    hidden = _click_only_ids(tree)
    keys = set()
    for node in ast.walk(tree):
        if id(node) in hidden:
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "caption" and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "st" and node.args:
                    key = _canonical_guidance_key(node.args[0])
                    if key:
                        keys.add(key)
    return keys


def _parents(tree):
    parents: dict = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    return parents


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------


def test_scope_has_28_high_risk_entries() -> None:
    """26 pre-existing Settings controls + 2 resource/partition controls + 3 Users tab controls.

    Composition: 26 pre-existing + "Apply Resource Settings" (admin,
    admin.apply_section_settings) + "Discover Partitions" (external side
    effect, side_effect.query_remote_partitions) + Users tab controls
    ("Reset user password", "Save user account", "Create user account").
    """
    assert len(_entries()) == 31


def test_every_in_scope_high_risk_control_has_its_registered_canonical_help() -> None:
    tree = _tree()
    problems = []
    for action in _entries():
        anchor = action["anchor"]
        want = action["canonical_help_key"]
        assert ui_help.has(want), f"unknown canonical key {want!r}"
        candidates = _find_controls(tree, anchor["widget"], anchor["label"], anchor["key"])
        if not candidates:
            problems.append(
                f"{anchor['widget']} {anchor['label']!r}: control not found"
            )
            continue
        if not any(
            _canonical_tooltip_key(
                next((kw for kw in n.keywords if kw.arg == "help"), None).value
            )
            == want
            if next((kw for kw in n.keywords if kw.arg == "help"), None) is not None
            else False
            for n in candidates
        ):
            problems.append(
                f"{anchor['widget']} {anchor['label']!r}: expected "
                f"help=ui_help.resolve_tooltip({want!r})"
            )
    assert not problems, "\n".join(problems)


def test_every_in_scope_high_risk_key_has_visible_inline_guidance() -> None:
    required = {a["canonical_help_key"] for a in _entries()}
    visible = _visible_guidance_keys(_tree())
    missing = sorted(required - visible)
    assert not missing, f"high-risk keys without visible guidance: {missing}"


def test_every_in_scope_high_risk_control_has_a_preceding_guidance_caption() -> None:
    import ui_help_registry as registry

    tree = _tree()
    parents = _parents(tree)
    problems = []
    for action in _entries():
        anchor = action["anchor"]
        nodes = _find_controls(tree, anchor["widget"], anchor["label"], anchor["key"])
        assert nodes, f"{anchor['label']!r}: control not found"
        for node in nodes:
            key = registry._preceding_guidance_key(node, parents)
            if key != action["canonical_help_key"]:
                problems.append(
                    f"line {anchor['line']} {anchor['label']!r}: preceding caption "
                    f"key {key!r} != {action['canonical_help_key']!r}"
                )
    assert not problems, "\n".join(problems)


def test_source_has_the_page_settings_documentation_caption() -> None:
    text = (REPO_ROOT / SOURCE).read_text(encoding="utf-8")
    assert 'resolve_documentation("page.settings")' in text
    for wrong in ("page.ingest", "page.qc", "page.analysis", "page.preprocessing"):
        assert f'resolve_documentation("{wrong}")' not in text, wrong
    assert "from utils import ui_help" in text


def test_no_remaining_noncanonical_inline_help_in_scope() -> None:
    import ui_help_registry as registry

    controls = [
        c for c in registry.discover_controls(REPO_ROOT) if c.source == SOURCE
    ]
    offenders = [
        (c.line, c.widget, c.label, c.help_text)
        for c in controls
        if c.help_text is not None
    ]
    assert not offenders, offenders
    # 142 pre-existing Settings controls plus the three conflict-safety
    # controls and 19 Users tab controls (reset password, edit account, create user).
    # All carry an attached canonical key.
    assert len(controls) == 164, len(controls)


def test_no_real_range_ids_or_absolute_user_paths_in_scope() -> None:
    text = (REPO_ROOT / SOURCE).read_text(encoding="utf-8")
    assert not REAL_ID_RE.findall(text), REAL_ID_RE.findall(text)
    assert not ABS_HOME_RE.findall(text), ABS_HOME_RE.findall(text)


def test_no_hardcoded_cluster_host_or_tunnel_port_examples() -> None:
    text = (REPO_ROOT / SOURCE).read_text(encoding="utf-8")
    for needle in ("hpclogin", "eduhk", "2222"):
        assert needle not in text, f"hardcoded example still present: {needle}"


def test_no_flagged_privacy_finding_remains_in_scope() -> None:
    import scan_user_facing_strings

    report = scan_user_facing_strings.build_report(REPO_ROOT)
    offenders = [f for f in report["findings"] if f["path"] == SOURCE]
    assert not offenders, offenders


# ---------------------------------------------------------------------------
# Requirement 2: refined, non-generic mappings
# ---------------------------------------------------------------------------


def test_no_high_risk_control_still_uses_the_generic_apply_settings_key() -> None:
    keys = {a["canonical_help_key"] for a in _entries()}
    assert "admin.apply_settings" not in keys, (
        "the generic admin.apply_settings mapping would be misleading for the "
        "settings page: 16 of its 17 controls do not write to disk"
    )
    assert "admin.save_definition" not in keys
    assert "admin.delete_definition" not in keys
    assert "admin.reset_defaults" not in keys


def test_all_refined_keys_exist_and_are_accurate() -> None:
    for key in REFINED_KEYS:
        assert ui_help.has(key), key
        entry = ui_help.get(key)
        assert entry.tooltip.strip(), key
        assert entry.consequence.strip(), key
        assert entry.recovery.strip(), key
        assert "docs/" in entry.documentation, key
        assert "](" not in entry.tooltip, key
        assert "docs/" not in entry.tooltip, key
        assert "http://" not in entry.tooltip and "https://" not in entry.tooltip, key


def test_on_disk_keys_state_the_write_and_invent_no_backup() -> None:
    for key in ON_DISK_KEYS:
        entry = ui_help.get(key)
        combined = f"{entry.consequence} {entry.recovery}".lower()
        assert "on disk is overwritten" in combined, key
        assert "no backup copy is created" in combined, key


def test_on_disk_recovery_names_a_real_restore_path() -> None:
    """Recovery may only name controls that actually exist on this page."""
    text = (REPO_ROOT / SOURCE).read_text(encoding="utf-8")
    assert "Download YAML" in text
    assert "Export roi_config.json" in text
    for key in ON_DISK_KEYS:
        recovery = ui_help.get(key).recovery
        assert any(
            named in recovery
            for named in ("Download YAML", "Export roi_config.json", "save again", "Delete the added ROI", "Add the ROI again")
        ), f"{key}: recovery names no real restore path: {recovery!r}"


def test_yaml_save_states_backup_conflict_and_raw_export_contract() -> None:
    entry = ui_help.get("admin.save_configuration_file")
    combined = f"{entry.consequence} {entry.recovery}".lower()
    assert "active project" in combined
    assert "timestamped backup" in combined
    assert "conflict" in combined
    assert "download yaml" in entry.recovery.lower()
    assert "no backup copy is created" not in combined


def test_in_memory_keys_state_nothing_is_written_to_disk() -> None:
    for key in IN_MEMORY_KEYS:
        entry = ui_help.get(key)
        combined = entry.consequence.lower()
        assert "nothing is written to disk" in combined, key
        assert "save configuration is used" in combined, key


def test_config_option_key_states_nothing_is_written_yet() -> None:
    entry = ui_help.get("control.set_config_option")
    combined = f"{entry.consequence} {entry.recovery}".lower()
    assert "nothing is written to disk yet" in combined


def test_section_apply_key_is_used_by_the_bulk_of_the_controls() -> None:
    """15 pre-existing section-apply controls plus the new resource section."""

    keys = [a["canonical_help_key"] for a in _entries()]
    assert keys.count("admin.apply_section_settings") == 16, keys.count(
        "admin.apply_section_settings"
    )
    assert keys.count("admin.save_configuration_file") == 1
    assert keys.count("admin.apply_uploaded_configuration") == 1
    assert keys.count("admin.reset_configuration_to_defaults") == 1


def test_roi_and_profile_keys_match_actual_write_behaviour() -> None:
    """ROI controls call save_roi_config immediately; QC profile controls only
    mutate the in-memory config."""
    text = (REPO_ROOT / SOURCE).read_text(encoding="utf-8")
    for key in (
        "admin.save_roi_definition",
        "admin.add_roi_definition",
        "admin.delete_roi_definition",
    ):
        assert key in text
        entry = ui_help.get(key)
        assert "on disk" in entry.consequence.lower(), key
    for key in (
        "admin.update_qc_profile",
        "admin.add_qc_profile",
        "admin.delete_qc_profile",
    ):
        entry = ui_help.get(key)
        assert "nothing is written to disk" in entry.consequence.lower(), key


def test_reset_to_defaults_does_not_claim_a_section_or_a_disk_write() -> None:
    entry = ui_help.get("admin.reset_configuration_to_defaults")
    assert "section" not in entry.consequence.lower()
    assert "nothing is written to disk" in entry.consequence.lower()


def test_refined_key_rules_do_not_leak_into_other_families() -> None:
    import ui_help_registry as registry

    refined = set(REFINED_KEYS) - {"control.set_config_option"}
    leaks = [
        (c.source, c.line, c.label, c.canonical_help_key)
        for c in registry.discover_controls(REPO_ROOT)
        if c.source != SOURCE and c.canonical_help_key in refined
    ]
    assert not leaks, leaks


def test_other_family_definition_key_is_untouched() -> None:
    """The seed page's own ROI add control must keep admin.save_definition."""
    import ui_help_registry as registry

    seed = [
        c
        for c in registry.discover_controls(REPO_ROOT)
        if c.source.endswith("02_submit_seed_connectivity.py")
        and c.label == "➕ Add NIfTI ROI"
    ]
    assert seed, "seed ROI add control not found"
    assert seed[0].canonical_help_key == "admin.save_definition"


# ---------------------------------------------------------------------------
# Negative tests
# ---------------------------------------------------------------------------


def test_negative_missing_help_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("admin.save_configuration_file"))
    if st.button("Save Configuration", key="save_cfg"):
        pass
"""
    tree = ast.parse(source)
    node = _find_controls(tree, "button", "Save Configuration", "save_cfg")[0]
    assert next((kw for kw in node.keywords if kw.arg == "help"), None) is None


def test_negative_wrong_key_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("admin.save_configuration_file"))
    if st.button("Save Configuration", key="save_cfg",
                 help=ui_help.resolve_tooltip("admin.apply_section_settings")):
        pass
"""
    tree = ast.parse(source)
    node = _find_controls(tree, "button", "Save Configuration", "save_cfg")[0]
    help_kw = next(kw for kw in node.keywords if kw.arg == "help")
    assert _canonical_tooltip_key(help_kw.value) == "admin.apply_section_settings"
    assert _canonical_tooltip_key(help_kw.value) != "admin.save_configuration_file"


def test_negative_guidance_hidden_in_click_block_not_visible() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    if st.button("Save Configuration", key="save_cfg",
                 help=ui_help.resolve_tooltip("admin.save_configuration_file")):
        st.caption(ui_help.inline_guidance("admin.save_configuration_file"))
"""
    tree = ast.parse(source)
    assert "admin.save_configuration_file" not in _visible_guidance_keys(tree)


def test_negative_guidance_before_control_is_visible() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("admin.save_configuration_file"))
    if st.button("Save Configuration", key="save_cfg",
                 help=ui_help.resolve_tooltip("admin.save_configuration_file")):
        pass
"""
    tree = ast.parse(source)
    assert "admin.save_configuration_file" in _visible_guidance_keys(tree)


def test_generic_apply_settings_does_not_override_section_disk_semantics() -> None:
    """Generic text must not contradict the section's explicit in-memory state."""
    generic = ui_help.get("admin.apply_settings")
    refined = ui_help.get("admin.apply_section_settings")
    assert "specific control determines" in generic.consequence.lower()
    assert "on disk is rewritten" not in generic.consequence.lower()
    assert "nothing is written to disk" in refined.consequence.lower()
    assert "no backup copy is implied" in generic.recovery.lower()


def test_negative_generic_reset_defaults_would_misdescribe_the_scope() -> None:
    generic = ui_help.get("admin.reset_defaults")
    refined = ui_help.get("admin.reset_configuration_to_defaults")
    assert "in this section" in generic.consequence.lower()
    assert "in this section" not in refined.consequence.lower()


# ---------------------------------------------------------------------------
# Stage B2: the remaining 72 ordinary controls
# ---------------------------------------------------------------------------

B2_NEW_KEYS = ("control.display_derived_path",)

#: Expected key for each of the 72 controls B2 closed, matched by
#: ``(widget, literal label, literal key)``.  ``None`` label/key means the
#: control has no literal label/key.
B2_EXPECTED: tuple[tuple[str, str | None, str | None, str], ...] = (
    ("text_input", None, None, "control.display_derived_path"),
    ("button", "Test Connection", None, "side_effect.test_remote_connection"),
    ("text_input", None, "remote_", "control.enter_path"),
    ("text_input", None, "local_simg_", "control.enter_path"),
    ("text_input", None, "hpc_simg_", "control.enter_path"),
    ("number_input", "FD threshold (mm)", "settings_xcpd__fd", "control.enter_number"),
    ("number_input", "Band-stop min (BPM)", "settings_xcpd__band_min", "control.enter_number"),
    ("number_input", "Band-stop max (BPM)", "settings_xcpd__band_max", "control.enter_number"),
    ("checkbox", "Despike", "settings_xcpd__despike", "control.set_config_option"),
    ("number_input", "Smoothing FWHM (mm)", "settings_xcpd__smoothing", "control.enter_number"),
    ("checkbox", "Bandpass filter", "settings_xcpd__bpf", "control.set_config_option"),
    ("number_input", "High-pass (Hz)", "settings_xcpd__high_pass", "control.enter_number"),
    ("number_input", "Low-pass (Hz)", "settings_xcpd__low_pass", "control.enter_number"),
    ("number_input", "Min parcel coverage", "settings_xcpd__min_coverage", "control.enter_number"),
    ("number_input", "Minimum time (s)", "settings_xcpd__min_time", "control.enter_number"),
    ("selectbox", "Output type", "settings_xcpd__output_type", "control.set_config_option"),
    ("selectbox", "File format", "settings_xcpd__file_format", "control.set_config_option"),
    ("multiselect", "Atlases", "settings_xcpd__atlases", "control.set_config_option"),
    ("text_input", "Julia executable", None, "control.enter_path"),
    ("text_input", "MATLAB executable", None, "control.enter_path"),
    ("text_input", "JGranger_ncvx toolbox root", None, "control.enter_path"),
    ("text_input", "rDCM Julia package", None, "control.enter_path"),
    ("text_input", "Spectral DCM Julia package", None, "control.enter_path"),
    ("checkbox", "Enable pairwise Granger", None, "control.set_config_option"),
    ("checkbox", "Enable joint Granger (MATLAB)", None, "control.set_config_option"),
    ("checkbox", "Enable rDCM (Julia)", None, "control.set_config_option"),
    ("checkbox", "Enable spectral DCM (Julia)", None, "control.set_config_option"),
    (
        "checkbox",
        "Enable full parcel-wise Granger matrix",
        None,
        "control.set_config_option",
    ),
    ("number_input", "Granger lag order", None, "control.enter_number"),
    ("text_input", "Group variable", None, "control.set_config_option"),
    ("text_input", "Time variable", None, "control.set_config_option"),
    ("text_input", "Pre session label", None, "control.set_config_option"),
    ("text_input", "Post session label", None, "control.set_config_option"),
    ("text_input", "Covariates (comma-separated)", None, "control.set_config_option"),
    ("text_input", "Label", None, "control.set_config_option"),
    ("selectbox", "ROI Type", None, "control.set_config_option"),
    ("checkbox", "Use as seed", None, "control.set_config_option"),
    ("selectbox", "Priority", None, "control.set_config_option"),
    ("multiselect", "Parcel labels", "parcel_labels_", "control.set_config_option"),
    ("text_input", "Network filter", None, "control.set_config_option"),
    ("selectbox", "Hemisphere", None, "control.set_config_option"),
    ("number_input", "X", "x_", "control.enter_number"),
    ("number_input", "Y", "y_", "control.enter_number"),
    ("number_input", "Z", "z_", "control.enter_number"),
    ("number_input", "Radius (mm)", None, "control.enter_number"),
    ("text_input", "Mask path", None, "control.enter_path"),
    ("text_input", "ROI ID", None, "control.set_config_option"),
    ("text_input", "Display label", None, "control.set_config_option"),
    ("selectbox", "Definition type", None, "control.set_config_option"),
    ("multiselect", "Parcel labels", "new_roi_labels", "control.set_config_option"),
    ("text_input", "Network filter", "new_roi_network", "control.set_config_option"),
    ("selectbox", "Hemisphere", "new_roi_hemi", "control.set_config_option"),
    ("number_input", "X", "new_roi_x", "control.enter_number"),
    ("number_input", "Y", "new_roi_y", "control.enter_number"),
    ("number_input", "Z", "new_roi_z", "control.enter_number"),
    ("number_input", "Radius", "new_roi_radius", "control.enter_number"),
    ("text_input", "Mask path", "new_roi_mask", "control.enter_path"),
    ("file_uploader", "Import ROI config", None, "control.select_input_files"),
    ("text_input", "Profile Name", "profile_name_", "control.set_config_option"),
    ("text_input", "Description", "profile_desc_", "control.set_config_option"),
    ("number_input", "FD Threshold (mm)", "profile_fd_", "control.enter_number"),
    ("selectbox", "FD Metric", "profile_fd_metric_", "control.set_config_option"),
    ("number_input", "Minimum Volumes", "profile_vol_", "control.enter_number"),
    ("number_input", "tSNR Threshold", "profile_tsnr_", "control.enter_number"),
    (
        "checkbox",
        "Exclude if Missing Data",
        "profile_exclude_",
        "control.set_config_option",
    ),
    ("text_input", "Display Name", None, "control.set_config_option"),
    ("number_input", "FD Threshold", None, "control.enter_number"),
    ("number_input", "tSNR Threshold", None, "control.enter_number"),
    ("number_input", "Min Volumes", None, "control.enter_number"),
)


def _in_scope_controls():
    import ui_help_registry as registry

    return [c for c in registry.discover_controls(REPO_ROOT) if c.source == SOURCE]


def test_zero_settings_exceptions_remain() -> None:
    document = json.loads(
        (REPO_ROOT / "neuconn_app/config/ui_help/exception_registry.json").read_text(
            encoding="utf-8"
        )
    )
    in_scope = [
        e for e in document["exceptions"] if e["anchor"].get("source") == SOURCE
    ]
    assert in_scope == [], in_scope
    for family in (
        "actionable_control_help",
        "canonical_text",
        "high_risk_documentation",
        "page_documentation",
        "privacy",
    ):
        assert not [e for e in in_scope if e["family"] == family], family


def test_every_settings_control_has_a_real_canonical_key() -> None:
    controls = _in_scope_controls()
    assert len(controls) == 164, len(controls)
    for control in controls:
        assert control.attached_canonical_key is not None, control.anchor()
        assert ui_help.has(control.attached_canonical_key), control.anchor()


def test_b2_ordinary_controls_carry_their_exact_expected_keys() -> None:
    controls = _in_scope_controls()
    by_signature: dict[tuple, list] = {}
    for control in controls:
        by_signature.setdefault(
            (control.widget, control.label, control.key), []
        ).append(control)

    problems = []
    for widget, label, key, expected in B2_EXPECTED:
        matches = by_signature.get((widget, label, key), [])
        if not matches:
            problems.append(f"{widget} {label!r} key={key!r}: not found")
            continue
        for control in matches:
            if control.attached_canonical_key != expected:
                problems.append(
                    f"{widget} {label!r} key={key!r}: "
                    f"{control.attached_canonical_key!r} != {expected!r}"
                )
    assert not problems, "\n".join(problems)


def test_b2_new_canonical_entry_is_accurate() -> None:
    for key in B2_NEW_KEYS:
        assert ui_help.has(key), key
        entry = ui_help.get(key)
        assert entry.tooltip.strip()
        assert entry.consequence.strip()
        assert entry.recovery.strip()
        assert "docs/" in entry.documentation
        assert "](" not in entry.tooltip
        assert "docs/" not in entry.tooltip
    entry = ui_help.get("control.display_derived_path")
    combined = f"{entry.consequence} {entry.recovery}".lower()
    assert "read-only" in combined
    assert "nothing is written" in combined
    assert "project root" in combined


def test_b2_did_not_disturb_the_28_high_risk_controls() -> None:
    assert len(_entries()) == 31
    controls = _in_scope_controls()
    high_risk = [c for c in controls if c.risk_families]
    assert len(high_risk) == 31
    for control in high_risk:
        assert control.attached_canonical_key == control.canonical_help_key, (
            control.anchor()
        )
        assert control.guidance_caption_key == control.canonical_help_key, (
            control.anchor()
        )


def test_b2_kept_the_on_disk_and_in_memory_semantics() -> None:
    """B2 must not have reintroduced a generic or misleading key."""
    keys = {a["canonical_help_key"] for a in _entries()}
    for forbidden in (
        "admin.apply_settings",
        "admin.save_definition",
        "admin.delete_definition",
        "admin.reset_defaults",
    ):
        assert forbidden not in keys, forbidden
    for key in ON_DISK_KEYS:
        combined = f"{ui_help.get(key).consequence} {ui_help.get(key).recovery}".lower()
        assert "no backup copy is created" in combined, key
    for key in IN_MEMORY_KEYS:
        assert "nothing is written to disk" in ui_help.get(key).consequence.lower(), key


def test_b2_path_fields_use_the_path_key_and_not_the_option_key() -> None:
    """A path field must not be described as a generic configuration option."""
    text = (REPO_ROOT / SOURCE).read_text(encoding="utf-8")
    assert 'ui_help.resolve_tooltip("control.enter_path")' in text
    assert 'ui_help.resolve_tooltip("control.display_derived_path")' in text


def test_users_tab_high_risk_keys_state_immediate_account_writes() -> None:
    """Users tab mutations write to the accounts file immediately, not YAML Save."""
    keys = [a["canonical_help_key"] for a in _entries()]
    for key in (
        "admin.reset_user_password",
        "admin.update_user_account",
        "admin.create_user_account",
    ):
        assert keys.count(key) == 1, (key, keys.count(key))
        entry = ui_help.get(key)
        assert entry.tooltip.strip(), key
        assert "docs/" not in entry.tooltip, key
        assert "http" not in entry.tooltip, key
        assert "immediately" in entry.consequence.lower(), key
        assert "does not require save configuration" in entry.consequence.lower(), key
        assert "docs/" in entry.documentation, key
