"""Canonical shared UI help text (Track A, stage A3).

Single source of truth for shared canonical tooltip / inline consequence /
recovery / documentation text.

Design rules
------------
* Content is **minimal and mechanics-oriented**: what the control does, what
  changes as a result, and how to recover. No tutorial prose.
* Documentation links live in ``documentation`` text, which is rendered as
  **caption / expander text**, never as tooltip Markdown. ``tooltip`` must
  therefore contain no Markdown links and no URLs (enforced by tests).
* Nothing here is attached to production widgets in A3. This module only
  defines the canonical keys and text that registries reference; rollout and
  verification belong to Track C.
* Every string in this module is privacy-scanned by
  ``script/scan_user_facing_strings.py`` and ``script/privacy_scan.py``.

Interface
---------
``HelpText`` is a frozen dataclass. Entries are registered in
``CANONICAL_HELP`` keyed by a stable dotted key. Use ``get()`` to resolve a
key, or the ``resolve_*`` helpers for a single field. Unknown keys raise
``KeyError`` so a typo fails loudly instead of rendering empty help.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

__all__ = [
    "HelpText",
    "CANONICAL_HELP",
    "RISK_FAMILIES",
    "get",
    "has",
    "all_keys",
    "resolve_tooltip",
    "resolve_consequence",
    "resolve_recovery",
    "resolve_documentation",
    "inline_guidance",
    "is_canonical_tooltip",
    "is_canonical_text",
]


#: Risk families used by the high-risk action registry.
RISK_FAMILIES: tuple[str, ...] = (
    "destructive",
    "gating",
    "admin",
    "external_side_effect",
)


@dataclass(frozen=True)
class HelpText:
    """One canonical help entry.

    Attributes
    ----------
    key:
        Stable dotted identifier, e.g. ``destructive.delete_analysis_result``.
    tooltip:
        Short plain-text tooltip. Must not contain Markdown links or URLs.
    consequence:
        Visible inline text stating what changes if the control is used.
    recovery:
        Visible inline text stating how to undo or recover.
    documentation:
        Caption / expander text. This is the only field allowed to carry a
        documentation path or link.
    """

    key: str
    tooltip: str
    consequence: str
    recovery: str
    documentation: str


def _entry(
    key: str,
    tooltip: str,
    consequence: str,
    recovery: str,
    documentation: str,
) -> HelpText:
    return HelpText(
        key=key,
        tooltip=tooltip,
        consequence=consequence,
        recovery=recovery,
        documentation=documentation,
    )


CANONICAL_HELP: Mapping[str, HelpText] = {
    entry.key: entry
    for entry in (
        # ------------------------------------------------------------------
        # Destructive
        # ------------------------------------------------------------------
        _entry(
            "destructive.delete_analysis_result",
            "Deletes stored analysis results.",
            "The selected analysis result directories are deleted from local "
            "storage and disappear from the results list.",
            "Re-run the analysis to recreate them. Remote copies are not "
            "touched.",
            "See docs/developer/ui-help-registries.md for the destructive "
            "action policy.",
        ),
        _entry(
            "destructive.remove_remote_files",
            "Removes working files on the remote cluster.",
            "Remote working files for the selection are deleted and cannot be "
            "listed again.",
            "Re-upload the inputs and re-run the pipeline. Re-uploading alone "
            "does not bring deleted outputs back.",
            "See docs/developer/ui-help-registries.md for the destructive "
            "action policy.",
        ),
        _entry(
            "destructive.stop_pipeline_run",
            "Stops the running pipeline job for this selection.",
            "The running job is cancelled and its partial outputs are left as "
            "they are.",
            "Start the pipeline again to produce a complete run.",
            "See docs/developer/ui-help-registries.md for the destructive "
            "action policy.",
        ),
        _entry(
            "destructive.cancel_job",
            "Cancels the running or queued job.",
            "The job stops and any partial outputs it already produced are "
            "left as they are.",
            "Submit or start the job again to produce a complete run.",
            "See docs/developer/ui-help-registries.md for the destructive "
            "action policy.",
        ),
        _entry(
            "destructive.clear_job_state",
            "Clears the recorded job state for this workflow.",
            "Recorded job identifiers and status for this workflow are erased, "
            "so monitoring loses its history.",
            "Re-scan the cluster to rebuild job state from the scheduler.",
            "See docs/developer/ui-help-registries.md for the destructive "
            "action policy.",
        ),
        _entry(
            "destructive.move_to_excluded",
            "Moves the selected scans out of the BIDS tree.",
            "The selected scans move to the excluded directory and stop "
            "appearing in QC and downstream analyses.",
            "Use Restore on the exclusion page to move them back.",
            "See docs/developer/ui-help-registries.md for the destructive "
            "action policy.",
        ),
        _entry(
            "destructive.uncommit_to_review",
            "Returns committed data to pending review.",
            "The committed BIDS files and job state move back to review; the "
            "data is not deleted.",
            "Commit the job again from Review & Commit to restore it.",
            "See docs/developer/ui-help-registries.md for the destructive "
            "action policy.",
        ),
        _entry(
            "destructive.remove_upload",
            "Removes the current upload so a new one can be prepared.",
            "The uploaded files and the associated pending job are removed; "
            "committed BIDS data is not touched.",
            "Upload the series again to recreate the pending job.",
            "See docs/developer/ui-help-registries.md for the destructive "
            "action policy.",
        ),
        _entry(
            "destructive.kill_hpc_job",
            "Cancels the selected scheduler jobs.",
            "The selected jobs stop running on the cluster; partial outputs are "
            "left as they are.",
            "Resubmit the job to run it again.",
            "See docs/developer/ui-help-registries.md for the destructive "
            "action policy.",
        ),
        _entry(
            "destructive.remove_pipeline_outputs",
            "Removes the pipeline outputs for the selection.",
            "Derived outputs for the selection are deleted from local storage.",
            "Re-run the pipeline to regenerate the outputs.",
            "See docs/developer/ui-help-registries.md for the destructive "
            "action policy.",
        ),
        _entry(
            "destructive.clear_cache",
            "Clears the cached scan results.",
            "Cached results are discarded and the next view rebuilds them from "
            "disk.",
            "Nothing is lost; the cache is rebuilt on the next scan.",
            "See docs/developer/ui-help-registries.md for the destructive "
            "action policy.",
        ),
        _entry(
            "destructive.replace_existing_run",
            "Replaces an existing custom voxel run in the same directory.",
            "The run's own known artifacts are removed and a new run is written "
            "over them. Unrelated content in that directory blocks the "
            "replacement instead of being removed.",
            "Leave the option off to keep the existing run, or write the new "
            "run to a different directory.",
            "See docs/developer/ui-help-registries.md for the destructive "
            "action policy.",
        ),
        _entry(
            "side_effect.run_local_voxel_model",
            "Runs the compiled custom voxel model on this machine.",
            "A run directory is written under the allowed derivatives root and "
            "the configured external programs are started. The run is "
            "synchronous: this session is blocked until it finishes and it "
            "cannot be cancelled from the page.",
            "Delete the run directory, or re-run with the replacement option "
            "off, if the outputs are not wanted. A run that is too large to "
            "finish in one session cannot be handed to the cluster route: that "
            "route is a dry-run planner only, its execution is disabled and it "
            "has never been exercised live. Reduce the mask to an explicit "
            "exploratory mask, or do not run it.",
            "See docs/developer/ui-help-registries.md for the submission "
            "policy.",
        ),
        # ------------------------------------------------------------------
        # Gating
        # ------------------------------------------------------------------
        _entry(
            "gating.approve_threshold",
            "Approves the displayed FD thresholds and unlocks the XCP-D run panel.",
            "The displayed values are written to the active project "
            "configuration file, which keeps a timestamped backup of its "
            "previous content, and the approval is recorded in the pipeline "
            "state and in the audit log. This gate covers only those values: "
            "the FD threshold and minimum time of each of the three variants, "
            "plus the two subject_exclusion compatibility fields. It does not "
            "cover the other command-affecting XCP-D settings — nuisance "
            "regressors, motion filter, bandpass, smoothing, atlases and the "
            "rest — which stay separate rerun-sensitive settings changed "
            "elsewhere. XCP-D runs stay locked while the stored approval does "
            "not match the configured FD values.",
            "There is no revoke control. Re-running XCP-D invalidates the "
            "XCP-D QC approval, not this FD gate. Changing any approved FD "
            "value makes this gate stale, and it has to be approved again.",
            "See docs/developer/ui-help-registries.md for the gating policy.",
        ),
        _entry(
            "gating.approve_qc_gate",
            "Approves the post-XCP-D quality-control gate.",
            "The post-XCP-D quality-control gate is marked approved and the "
            "subject-level and group-level stages stop warning about it.",
            "There is no revoke control. Re-running XCP-D invalidates the "
            "approval and requires a new quality-control review.",
            "See docs/developer/ui-help-registries.md for the gating policy.",
        ),
        _entry(
            "gating.accept_not_acquired",
            "Records the session or series as intentionally not acquired.",
            "The session or series is marked not expected and stops raising "
            "protocol issues.",
            "An administrator must use Restore expected on the dashboard to "
            "return it to the expected state.",
            "See docs/developer/ui-help-registries.md for the gating policy.",
        ),
        _entry(
            "gating.accept_protocol_deviation",
            "Records a documented protocol deviation for one missing sequence.",
            "A protocol-exception record is written for that exact participant, "
            "session and sequence, with the stated reason and an audit entry, "
            "and the finding stops being raised. BIDS files, DICOMs and the "
            "global protocol rules are not changed.",
            "There is no revoke control. Restore the backed-up "
            "protocol-exceptions file from the backup directory recorded in the "
            "result to clear the acceptance.",
            "See docs/developer/ui-help-registries.md for the gating policy.",
        ),
        _entry(
            "gating.force_enable_session",
            "Forces a normally locked action to become available for this "
            "session.",
            "The action becomes available even though its normal precondition "
            "is not met. Nothing is written to disk.",
            "Reload the page to clear the override and restore the "
            "precondition.",
            "See docs/developer/ui-help-registries.md for the gating policy.",
        ),
        _entry(
            "gating.force_enable_persisted",
            "Forces a normally locked step to become available and stores the "
            "override.",
            "The workflow step is advanced and the override is written to the "
            "stored workflow state on disk, so it survives a reload.",
            "The override persists across reloads. Reset the workflow or clear "
            "the stored workflow state to restore the precondition.",
            "See docs/developer/ui-help-registries.md for the gating policy.",
        ),
        _entry(
            "gating.restore_expected",
            "Restores a session to the expected protocol state.",
            "The not-expected or withdrawn override is cleared, so the session "
            "reappears in the missing-session worklist.",
            "Apply the not-expected status again to remove it from the "
            "worklist.",
            "See docs/developer/ui-help-registries.md for the gating policy.",
        ),
        _entry(
            "gating.provide_decision_reason",
            "Records the reason for a gating decision.",
            "The entered reason is stored with the decision and shown in the "
            "audit trail.",
            "Reopen the decision to edit or clear the reason.",
            "See docs/developer/ui-help-registries.md for the gating policy.",
        ),
        _entry(
            "gating.confirm_destructive_action",
            "Enables the destructive action for the current selection.",
            "The destructive action becomes available for the selected items; "
            "nothing changes until it is run.",
            "Clear the confirmation to disable the action again.",
            "See docs/developer/ui-help-registries.md for the gating policy.",
        ),
        _entry(
            "gating.confirm_attestation",
            "Records your confirmation of the stated facts.",
            "The confirmation is stored with the record; no data is changed by "
            "the confirmation itself.",
            "Clear the confirmation to withdraw it.",
            "See docs/developer/ui-help-registries.md for the gating policy.",
        ),
        _entry(
            "gating.auto_exclude_threshold",
            "Sets the threshold above which subjects are auto-excluded.",
            "Subjects above the threshold are excluded from this analysis when "
            "it runs.",
            "Lower the threshold and re-run to include them again.",
            "See docs/developer/ui-help-registries.md for the gating policy.",
        ),
        # ------------------------------------------------------------------
        # Admin
        # ------------------------------------------------------------------
        _entry(
            "admin.apply_section_settings",
            "Applies the edited values in this section to the configuration.",
            "The edited values are applied to the configuration held in this "
            "session; nothing is written to disk until Save Configuration is "
            "used.",
            "Edit the values and apply again, or use Reset to Defaults to "
            "discard the session changes.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.save_configuration_file",
            "Writes the edited configuration to the project configuration file.",
            "Only allowlisted edits are written to the active project file after "
            "a freshness check. A timestamped backup is kept; comments are "
            "normalized away. A conflicting external edit is refused.",
            "Reload the active file to review conflicts, or restore the "
            "timestamped backup deliberately. Download YAML keeps a raw sparse "
            "copy with templates preserved.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.reset_configuration_to_defaults",
            "Replaces the configuration held in this session with the shipped "
            "defaults.",
            "After typed confirmation, the session is staged from shipped "
            "defaults while project root, name and description are retained; "
            "nothing is written to disk until Save Configuration is used.",
            "Reload from disk to discard the staged reset. Saving uses the "
            "on-disk baseline and refuses a conflicting external edit.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.apply_uploaded_configuration",
            "Stages the uploaded configuration file in this session.",
            "After typed confirmation and validation, the uploaded values are "
            "held in this session; nothing is written to disk until Save "
            "Configuration is used. Save writes only the values this page can "
            "edit that differ from the project file, keeps this project's root "
            "path, name and description, and ignores every other uploaded key.",
            "Reload from disk to discard the staged import. Upload the "
            "previous configuration again to restore the values you wanted.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.save_roi_definition",
            "Writes this ROI definition to the ROI configuration file.",
            "The ROI configuration file on disk is overwritten with the edited "
            "definitions and takes effect on the next run. No backup copy is "
            "created.",
            "Re-enter the previous definition and save again. Use Export "
            "roi_config.json to keep a copy you can restore from.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.add_roi_definition",
            "Adds a new ROI definition to the ROI configuration file.",
            "A new ROI entry is appended and the ROI configuration file on "
            "disk is overwritten. No backup copy is created.",
            "Delete the added ROI to remove it, or use Export roi_config.json "
            "to keep a copy you can restore from.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.delete_roi_definition",
            "Deletes this ROI definition from the ROI configuration file.",
            "The ROI entry is removed and the ROI configuration file on disk "
            "is overwritten. No backup copy is created.",
            "Add the ROI again with the same definition, or use Export "
            "roi_config.json to keep a copy you can restore from.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.update_qc_profile",
            "Applies the edited values to this QC profile.",
            "The edited values are applied to the profile in the configuration "
            "held in this session; nothing is written to disk until Save "
            "Configuration is used.",
            "Edit the values and update again, or use Reset to Defaults to "
            "discard the session changes.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.add_qc_profile",
            "Adds a new QC profile to the configuration held in this session.",
            "A new profile entry is added to the configuration held in this "
            "session; nothing is written to disk until Save Configuration is "
            "used.",
            "Delete the added profile to remove it.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.delete_qc_profile",
            "Deletes this QC profile from the configuration held in this "
            "session.",
            "The profile entry is removed from the configuration held in this "
            "session; nothing is written to disk until Save Configuration is "
            "used.",
            "Add the profile again with the same values.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.apply_settings",
            "Applies the edited settings to the project configuration.",
            "Configuration values are updated. The specific control determines "
            "whether the change is held in this session or written to disk.",
            "Re-enter the previous values and apply again, or use an existing "
            "export to restore them. No backup copy is implied.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.delete_definition",
            "Deletes a stored definition from the configuration.",
            "The definition is removed and any page that offers it stops "
            "listing it.",
            "Re-add the definition from the same settings section.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.save_definition",
            "Adds or updates a stored definition in the configuration.",
            "The definition is written to the configuration file.",
            "Edit the definition again, or delete it to remove it.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.update_identity_key",
            "Updates the identity key recorded for this job.",
            "The job's identity hash is replaced in the identity registry, "
            "which changes how its sessions are matched against other "
            "sessions.",
            "Set the identity key back to the previous value.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.add_exclusion_rule",
            "Adds a protocol exclusion rule.",
            "The rule is stored and applies to matching series in later "
            "ingests.",
            "Remove the rule from the protocol page.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.reset_defaults",
            "Resets the configuration section to its default values.",
            "Edited values in this section are replaced by defaults.",
            "Re-enter the previous values and apply again.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.sign_out",
            "Ends the current session.",
            "The session is closed and the app returns to the sign-in form.",
            "Sign in again to continue.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.sign_in",
            "Starts an authenticated session for the chosen project.",
            "The credentials are checked, a session is opened and a sign-in "
            "event is written to the audit log.",
            "Sign out to end the session; a failed sign-in changes nothing.",
            "See docs/developer/ui-help-registries.md for the admin policy.",
        ),
        _entry(
            "admin.keep_signed_in",
            "Keep this browser signed in with a signed session cookie (no password is stored). Leave unchecked on shared computers.",
            "Stores an expiring, server-signed session cookie in this browser so reloads, new tabs, and restarts stay signed in for the configured remember window. Your password is never stored.",
            "Click Sign out in the sidebar (or clear browser cookies) to end the persistent session immediately. Password resets and disabling the account also revoke existing cookies.",
            "See docs/user/workflows/neuconn-app.md for sign-in and session guidance.",
        ),
        _entry(
            "admin.change_own_password",
            "Updates your own account password immediately after verifying your current password.",
            "Writes the new password hash to the accounts file immediately and ends any other remembered browser sessions for your account.",
            "Use Change password again (or ask an administrator to reset your password) if you need to set a different password.",
            "See docs/user/workflows/neuconn-app.md for password and account management.",
        ),
        _entry(
            "admin.reset_user_password",
            "Sets a new password for the selected user immediately in the accounts file.",
            "Overwrites the selected user's stored password hash on disk immediately, resets login lockout, and ends their existing persistent browser sessions. Does not require Save Configuration.",
            "Use Reset user password again to assign a different password; the previous password cannot be recovered.",
            "See docs/user/workflows/neuconn-app.md for password and account management.",
        ),
        _entry(
            "admin.update_user_account",
            "Writes the selected user's display name, role, project assignments, permissions, and account status immediately to the accounts file.",
            "Updates the selected account on disk immediately (does not require Save Configuration). Disabling an account or narrowing its projects takes effect on the user's next page run.",
            "Select the same user in Settings -> Users and save the previous settings to restore access.",
            "See docs/user/workflows/neuconn-app.md for password and account management.",
        ),
        _entry(
            "admin.create_user_account",
            "Creates a new user account immediately in the accounts file.",
            "Writes the new user record and password hash to the accounts file on disk immediately (does not require Save Configuration).",
            "Select the created user in Edit user account and enable Account disabled if the account should not be active.",
            "See docs/user/workflows/neuconn-app.md for password and account management.",
        ),
        # ------------------------------------------------------------------
        # External side effects
        # ------------------------------------------------------------------
        _entry(
            "side_effect.submit_hpc_job",
            "Submits a job to the remote scheduler.",
            "A scheduler job is created and begins consuming cluster "
            "resources.",
            "Cancel the job from the monitoring section if it should not run.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.upload_to_hpc",
            "Uploads the selected inputs to the remote cluster.",
            "Files are transferred to the remote project directory and consume "
            "remote storage.",
            "Remove the uploaded files from the cleanup section.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.commit_to_bids",
            "Commits the reviewed job into the BIDS tree.",
            "Converted files are written into the BIDS tree and participants "
            "metadata is updated.",
            "Use Uncommit on the dashboard to return the job to review.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.apply_bids_recovery",
            "Recovers a committed session into a new recovered job.",
            "A new recovered committed job is created from staged NIfTI copies "
            "and linked source DICOMs. BIDS files, inbox folders and archived "
            "DICOMs are not modified.",
            "Run the recovery preview and apply it again if the recovered job "
            "is wrong. The original BIDS session and DICOM sources are "
            "untouched, so there is nothing to undo in them.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.apply_subject_swap",
            "Swaps the subjects of two pending jobs.",
            "The subjects on both pending jobs are exchanged and their T1 "
            "identity checks are reset. A backup of both jobs is created first. "
            "No BIDS files or DICOM sources are moved.",
            "Swap the two jobs back. The backup directory recorded in the "
            "result holds the previous state of both jobs.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.apply_subject_migration",
            "Renames a committed subject ID.",
            "The committed BIDS subject folder and filenames, participants.tsv, "
            "QC keys and the identity registry are rewritten to the new subject "
            "ID. A backup is created first.",
            "Restore from the backup directory created by the migration. "
            "Derivative files that still referenced the old subject ID must be "
            "moved or re-run before the rename can be applied.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.update_participants_metadata",
            "Writes the edited participant metadata.",
            "participants.tsv is rewritten with the edited rows.",
            "Re-apply the previous values, or restore the file from a backup.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.apply_exclusions_to_jobs",
            "Applies the exclusion rules to pending ingest jobs.",
            "Matching series in pending jobs are marked excluded.",
            "Reopen the pending job and clear the exclusion to include them.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.reassign_ingest_job",
            "Reassigns the ingest job to a different subject or session.",
            "The job's subject/session assignment changes and its pending "
            "outputs follow the new assignment.",
            "Reassign it again to the original subject or session.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.start_local_ingest",
            "Starts the local ingest worker for the upload.",
            "A local worker process begins converting and mapping the uploaded "
            "series.",
            "Cancel the job from Jobs & History if it should not run.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.save_review_decision",
            "Saves the review or verification decision.",
            "The decision is written to the job record and shown in the review "
            "history.",
            "Reopen the item and save a different decision.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.run_local_analysis",
            "Runs a local computation for the current selection.",
            "A local analysis runs and writes new derived outputs.",
            "Delete the generated outputs if they are not needed.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.prepare_brain_overlay",
            "Builds the interactive brain overlay for the comparison.",
            "Overlay images are generated and an interactive viewer is shown.",
            "Close the viewer; generated overlay files can be deleted.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.generate_local_derivatives",
            "Generates the missing derived images locally.",
            "New derived images are written for the selected subjects.",
            "Use Clear Cache and regenerate if the outputs are wrong.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.scan_hpc",
            "Queries the remote cluster for matching outputs.",
            "A read-only remote scan runs; nothing on the cluster is changed.",
            "Nothing to recover; no change was made.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.download_from_hpc",
            "Copies the selected results from the cluster to local storage.",
            "Files are transferred from the remote cluster into the local "
            "project directory. This is a cluster-to-local transfer, not a "
            "browser download.",
            "Delete the local copies if they are not needed; the remote copies "
            "are unchanged.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.download_to_local",
            "Downloads the generated file to the local machine.",
            "The file is written to the browser download location. Nothing is "
            "read from or written to the cluster.",
            "Delete the downloaded file if it is not needed.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.start_pipeline_run",
            "Starts or re-runs the pipeline for the current selection.",
            "A pipeline run is started for the selected subjects. A re-run "
            "overwrites existing outputs and invalidates a previously approved "
            "quality gate.",
            "Run the pipeline again to produce a clean set of outputs, and "
            "re-review the quality gate afterwards.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.generate_local_report",
            "Builds the framewise-displacement summary and its plots locally.",
            "New summary data and plot files are written to the local output "
            "directory; no job is submitted and nothing on the cluster is "
            "changed.",
            "Generate them again to overwrite the outputs, or delete the "
            "generated files if they are not needed.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.query_remote_status",
            "Re-reads the current status from the remote cluster.",
            "A read-only remote query runs and the displayed status is "
            "replaced; nothing on the cluster is changed and no job is "
            "submitted.",
            "Nothing to recover; no change was made.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.test_remote_connection",
            "Tests the connection to the remote cluster.",
            "A read-only remote check runs and reports the host name and "
            "account; nothing on the cluster is changed and no job is "
            "submitted.",
            "Nothing to recover; no change was made.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.fetch_remote_log",
            "Copies the run log from the remote cluster to local storage.",
            "A read-only remote read runs and the log file is written locally; "
            "nothing on the cluster is changed.",
            "Delete the local log copy if it is not needed; the remote log is "
            "unchanged.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.regenerate_analysis_results",
            "Re-runs the analysis for every selected row.",
            "A local analysis runs for every selected row and overwrites any "
            "existing results for them; no job is submitted.",
            "Re-run the analysis to produce a clean set of results. There is no "
            "undo; the previous results are replaced.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.query_remote_partitions",
            "Queries the remote cluster for its available scheduler partitions.",
            "A read-only remote query runs and the returned partition names "
            "fill the partition selector; nothing on the cluster is changed and "
            "no job is submitted.",
            "Nothing to recover; no change was made. Choose a partition "
            "manually if the query fails.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.restore_to_bids",
            "Restores an excluded scan back into the BIDS tree.",
            "The selected file moves from the excluded directory back into the "
            "BIDS tree and reappears in QC and downstream analyses.",
            "Move it to excluded again from the exclusion page.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        _entry(
            "side_effect.restart_hpc_job",
            "Restarts the selected scheduler jobs.",
            "The selected jobs are resubmitted and start running again.",
            "Cancel the restarted jobs if they should not run.",
            "See docs/developer/ui-help-registries.md for the submission policy.",
        ),
        # ------------------------------------------------------------------
        # Generic control mechanics
        # ------------------------------------------------------------------
        _entry(
            "control.rescan",
            "Re-reads the output directories.",
            "Displayed completion status is replaced by a fresh scan.",
            "No change is made to stored data; scan again if needed.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.refresh",
            "Reloads the current view from its source.",
            "Displayed values are replaced by freshly loaded values.",
            "No change is made to stored data; refresh again if needed.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.preview",
            "Shows what the action would do without running it.",
            "A preview is rendered; no data is changed.",
            "Nothing to recover; no change was made.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.download",
            "Downloads the generated file to the local machine.",
            "A file is written to the browser download location.",
            "Delete the downloaded file if it is not needed.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.cancel",
            "Cancels the pending operation.",
            "The pending operation stops and no further change is made.",
            "Start the operation again if it is still required.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.select_subject_session",
            "Chooses which subject, session, series or attempt this view works on.",
            "The view reloads for the chosen item; nothing is written or changed.",
            "Choose the previous item to return to it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.filter_list",
            "Narrows the list shown below.",
            "Only matching rows are displayed; no data is changed.",
            "Clear or widen the filter to see the other rows again.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.add_selection",
            "Adds the chosen item to this selection.",
            "The item is appended to the selection used when the action runs; nothing is submitted yet.",
            "Remove the item from the selection if it should not be included.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.remove_item",
            "Removes this item from the selection.",
            "The item is dropped from the selection; no files or jobs are changed.",
            "Add the item again if it is still required.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.enter_number",
            "Sets the numeric value for this option.",
            "The value is used when the action runs; nothing is written until then.",
            "Re-enter the previous value to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.mark_qc_decision",
            "Records the quality-control decision for this scan.",
            "The decision and notes are written to the QC record for this scan.",
            "Reopen the scan and save a different decision.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.set_connection_option",
            "Sets one connection setting for the remote cluster.",
            "The value is held in this control and used when a remote "
            "connection is opened; nothing is submitted and nothing is written "
            "yet.",
            "Re-enter the previous value to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.set_overlay_threshold_min",
            "Sets the lower display threshold of the stat-map overlay.",
            "The overlay is redrawn hiding values below this threshold; "
            "nothing is written to disk and no analysis is run.",
            "Re-enter the previous value to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.set_overlay_threshold_max",
            "Sets the upper display threshold of the stat-map overlay.",
            "The overlay is redrawn hiding values above this threshold; "
            "nothing is written to disk and no analysis is run.",
            "Re-enter the previous value to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.set_overlay_opacity",
            "Sets how strongly the stat-map overlay is blended over the "
            "background.",
            "The overlay is redrawn at the chosen opacity; nothing is written "
            "to disk and no analysis is run.",
            "Re-enter the previous value to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.set_background_colormap",
            "Chooses the colour map used for the background image.",
            "The background image is redrawn with the chosen colour map; "
            "nothing is written to disk and no analysis is run.",
            "Choose the previous value to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.select_graph_presentation",
            "Chooses whether this matrix is shown as a heatmap or as a graph.",
            "The view is redrawn in the chosen presentation; nothing is written "
            "to disk and no analysis is run.",
            "Choose the previous presentation to return to it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.set_graph_edge_threshold",
            "Sets the absolute value an edge must exceed to be drawn.",
            "The graph is redrawn showing only edges above this threshold; "
            "nothing is written to disk and no analysis is run.",
            "Re-enter the previous value to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.set_graph_edge_cap",
            "Caps how many of the strongest edges the graph draws.",
            "The graph keeps only the strongest edges up to this cap, and the "
            "number omitted is disclosed on the figure; nothing is written to "
            "disk and no analysis is run.",
            "Raise the cap to draw the omitted edges again.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.select_graph_layout",
            "Chooses how the graph nodes are positioned.",
            "The graph is redrawn with the chosen layout; nothing is written to "
            "disk and no analysis is run.",
            "Choose the previous layout to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.set_analysis_option",
            "Sets one option used when the analysis runs.",
            "The value is held in this control and used when the analysis "
            "runs; nothing is written and no job is submitted.",
            "Choose the previous value to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.set_all_selection",
            "Includes or excludes every listed item in this selection.",
            "The selection state is replaced for every listed item; nothing is "
            "submitted and nothing is written.",
            "Change the selection again to restore the previous state.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.select_analysis_item",
            "Chooses which analysis result this view shows.",
            "The view reloads for the chosen item; nothing is written or "
            "changed.",
            "Choose the previous item to return to it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.set_display_option",
            "Sets one display option for this view.",
            "The view is redrawn with the chosen option; nothing is written or "
            "changed.",
            "Choose the previous value to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.display_derived_path",
            "Shows a path derived from the project root.",
            "The displayed path is derived from the project root and is "
            "read-only here; nothing is written and no path is changed.",
            "Nothing to recover; no change was made. Change the project root to "
            "change this path.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.set_config_option",
            "Sets one configuration option.",
            "The value is held in this control and applied when the section is "
            "applied; nothing is written to disk yet.",
            "Re-enter the previous value to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.enter_password",
            "Enter a password value for this form; it is not stored in plain text.",
            "Holds the masked input locally until the form button is clicked; nothing is written to disk yet.",
            "Re-enter the password field before submitting.",
            "See docs/user/workflows/neuconn-app.md for password and account management.",
        ),
        _entry(
            "control.select_user_account",
            "Select which user account this section acts on.",
            "Changes the selected user in this session only; nothing is written to disk until you apply an action.",
            "Choose another user from the dropdown.",
            "See docs/user/workflows/neuconn-app.md for password and account management.",
        ),
        _entry(
            "control.edit_user_field",
            "Edit an account attribute before saving.",
            "Updates the form value in this session only; nothing is written to disk until the section button is clicked.",
            "Change the field value or select another user to reload saved values.",
            "See docs/user/workflows/neuconn-app.md for password and account management.",
        ),
        _entry(
            "control.select_action_scope",
            "Chooses which subjects, sessions or atlases the action will run on.",
            "The selection is held in this control and used when the action "
            "runs; nothing is submitted and nothing is written yet.",
            "Change the selection to run the action on a different set.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.set_job_option",
            "Sets one option used when the job script is generated.",
            "The value is held in this control and used when the job script is "
            "built; nothing is submitted and nothing is written yet.",
            "Re-enter the previous value to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.select_execution_target",
            "Chooses whether the work runs locally or on the remote cluster.",
            "The chosen target is used when the action runs; nothing is "
            "submitted and nothing is written yet.",
            "Choose the previous target to run it the other way.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.reset_selection",
            "Resets this selection to its default value.",
            "The selection is replaced by its default value; nothing is "
            "submitted and nothing is written.",
            "Choose the items again to restore the previous selection.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.reconcile_status",
            "Reconciles the recorded completion status from the files on disk.",
            "Subjects whose outputs are found are marked completed in the "
            "recorded workflow state; no job is submitted and no remote scan "
            "runs.",
            "Run the reconcile again, or reset the workflow state to clear the "
            "recorded status.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.select_qc_status",
            "Chooses the quality-control status for this scan.",
            "The chosen status is held in this control only; nothing is written "
            "to the QC record until Save is used.",
            "Choose the previous status, or leave it as it is; no record was "
            "written.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.enter_qc_notes",
            "Enters notes for the quality-control decision.",
            "The notes are held in this control only; nothing is written to the "
            "QC record until Save is used.",
            "Re-enter the previous notes, or clear the field; no record was "
            "written.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.stop_operation",
            "Stops the running operation.",
            "The operation stops; outputs already produced are left as they are.",
            "Start the operation again if it is still required.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.validate_inputs",
            "Checks the current inputs before running anything.",
            "Validation runs and reports problems; no job is submitted and nothing is written.",
            "Fix the reported problems and validate again.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.track_job",
            "Opens the monitoring view for this job.",
            "The app navigates to the monitor for that job; nothing is changed.",
            "Navigate back to return to this view.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.close_panel",
            "Closes this panel and stays on the current page.",
            "The panel is hidden; nothing is changed and you remain on the "
            "dashboard.",
            "Reopen the panel from the same control to continue.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.navigate_to_page",
            "Opens another page.",
            "The app navigates away from the current view; unsaved input here is lost.",
            "Navigate back to return to this view.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.open_guide_in_new_tab",
            "Opens the guide in a new browser tab.",
            "A new browser tab opens with the read-only guide; this page "
            "stays open and no project data is read or changed.",
            "Close the new tab to return to this page.",
            "See docs/developer/task-guide-architecture.md for the standalone "
            "guides and their static routes.",
        ),
        _entry(
            "control.set_mapping",
            "Sets how this series is mapped into BIDS.",
            "The chosen mapping is recorded on the job and used when the job is committed.",
            "Re-open the mapping and choose the previous value before committing.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.type_confirmation",
            "Confirms a destructive action by typing the exact word.",
            "The confirmation is recorded; the action stays unavailable until the word matches.",
            "Clear the field to cancel the confirmation.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.select_decision",
            "Records the review outcome for this item.",
            "The chosen outcome is stored with the record and shown in the review history.",
            "Re-open the record and choose a different outcome.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.edit_table",
            "Edits the rows shown in this table.",
            "Edited rows are held in the table until an apply action writes them.",
            "Re-enter the previous values before applying.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.toggle_display",
            "Shows or hides additional rows in this view.",
            "Hidden rows are excluded from the display only; no data is changed.",
            "Toggle it back to see the other rows again.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.open_record",
            "Opens the selected record or log.",
            "The app navigates to that record; nothing is modified.",
            "Navigate back to return to the list.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.select_view",
            "Chooses which section or view is shown.",
            "The displayed section changes; no data is changed.",
            "Choose the previous section to return to it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.retry",
            "Retries the failed operation.",
            "The operation is started again and may write new outputs.",
            "Cancel the retried operation if it should not run.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.copy_link",
            "Selects a link so it can be copied.",
            "The link text is selected for copying; nothing is sent anywhere.",
            "Nothing to recover; no change was made.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.navigate_queue",
            "Moves to the previous or next item in this queue.",
            "The queue position changes; the item shown is replaced.",
            "Move the other way to return to the previous item.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.enter_path",
            "Sets the file or directory path this option uses.",
            "The entered path is used when the option runs; nothing is read or "
            "written until then.",
            "Re-enter the previous path to restore it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.enter_pattern",
            "Sets the pattern used to match series descriptions.",
            "The pattern is stored with the rule and applied to matching series.",
            "Edit the pattern again, or remove the rule.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.select_job",
            "Chooses which job or inbox item this view works on.",
            "The view reloads for the chosen item; nothing is written or changed.",
            "Choose the previous item to return to it.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        _entry(
            "control.select_input_files",
            "Selects the files this upload will use.",
            "The chosen files are attached to this upload or import form; "
            "nothing is written, converted, or applied until the relevant "
            "action is started.",
            "Clear the selection and choose the files again.",
            "See docs/developer/ui-help-registries.md for control conventions.",
        ),
        # ------------------------------------------------------------------
        # Page documentation (caption / expander text)
        # ------------------------------------------------------------------
        # These point at the user/developer workflow documentation for the page
        # family. They deliberately do NOT point at this registry document:
        # a caption on a page must send the reader to the workflow, not to the
        # audit trail of the help registries.
        _entry(
            "page.ingest",
            "DICOM ingest pages.",
            "Not an action; documentation only.",
            "Not applicable.",
            "In-app guide: Data Ingest then Ingest Guide. Source documents: "
            "docs/user/workflows/dicom-ingest-workflows.md and "
            "docs/user/workflows/dicom-ingest.md",
        ),
        _entry(
            "page.qc",
            "Quality control pages.",
            "Not an action; documentation only.",
            "Not applicable.",
            "QC workflow documentation: "
            "docs/user/workflows/bids-validation-and-qc.md",
        ),
        _entry(
            "page.preprocessing",
            "Preprocessing submission pages.",
            "Not an action; documentation only.",
            "Not applicable.",
            "In-app guide: fMRI Analysis then Preprocessing then "
            "📖 Preprocessing Guide. Source documents: "
            "docs/user/workflows/functional-preprocessing-workflows.md and "
            "docs/user/workflows/functional-preprocessing.md",
        ),
        _entry(
            "page.analysis",
            "Analysis and results pages.",
            "Not an action; documentation only.",
            "Not applicable.",
            "In-app guide: fMRI Analysis then Subject-Level then "
            "📖 Functional Analysis Guide (it also covers group-level "
            "analysis). Source documents: "
            "docs/user/workflows/functional-analysis-workflows.md and "
            "docs/user/workflows/functional-analysis.md",
        ),
        _entry(
            "page.settings",
            "Configuration pages.",
            "Not an action; documentation only.",
            "Not applicable.",
            "App and configuration documentation: "
            "docs/user/workflows/neuconn-app.md",
        ),
        _entry(
            "page.native",
            "Native Streamlit multipage routes.",
            "Not an action; documentation only.",
            "Not applicable.",
            "Native route inventory: docs/developer/ui-page-inventory.md",
        ),
        _entry(
            "page.shared_renderer",
            "App-level shared sidebar renderer (not a route).",
            "Not an action; documentation only.",
            "Not applicable.",
            "Shared renderer conventions: docs/developer/ui-mechanics.md",
        ),
        _entry(
            "page.shared_helper",
            "Page-internal shared helper module (not a route).",
            "Not an action; documentation only.",
            "Not applicable.",
            "Shared helper scope and review: "
            "docs/developer/ui-help-registries.md",
        ),
        # ------------------------------------------------------------------
        # FastSurfer ACT-HSVS workflow (stage 2b-ii)
        # ------------------------------------------------------------------
        _entry(
            "page.fastsurfer",
            "FastSurfer ACT-HSVS workflow pages.",
            "Not an action; documentation only.",
            "Not applicable.",
            "FastSurfer ACT-HSVS workflow documentation: "
            "docs/user/workflows/fastsurfer-act-hsvs.md",
        ),
        _entry(
            "gating.approve_fastsurfer_input",
            "Records a FastSurfer input approval in the local ledger.",
            "An approval event is appended to the project's local FastSurfer "
            "approval ledger, bound to the current inputs and to the session "
            "identity evidence. No BIDS file and no configuration file is "
            "written.",
            "An identical payload is reused without appending. A different "
            "payload supersedes the active approval, and preparation done under "
            "a superseded approval id needs re-preparation or a revocation.",
            "FastSurfer ACT-HSVS workflow documentation: "
            "docs/user/workflows/fastsurfer-act-hsvs.md",
        ),
        _entry(
            "gating.revoke_fastsurfer_approval",
            "Deactivates one recorded FastSurfer approval.",
            "A revocation event is appended to the project's local FastSurfer "
            "approval ledger, which deactivates the selected approval so an "
            "earlier still-unrevoked approval can become active again. No file "
            "is deleted and no BIDS or configuration file is written.",
            "Record a new approval if one is still needed, then verify the "
            "preparation evidence again before any submission.",
            "FastSurfer ACT-HSVS workflow documentation: "
            "docs/user/workflows/fastsurfer-act-hsvs.md",
        ),
        _entry(
            "side_effect.write_fastsurfer_local_state",
            "Writes a record to local FastSurfer state files.",
            "Writes the selected metadata, capability record, run specification "
            "state, attempt record or cleaning flag to local project state under "
            "the project's audit directories. BIDS files and configuration YAML "
            "files are not modified and no scheduler job is submitted. A "
            "read-only remote directory existence check may run first for run "
            "creation; nothing is written on the cluster.",
            "Local run and approval records are append-oriented and are never "
            "overwritten in place. Corrections are made by recording a "
            "superseding approval or a new run or attempt with new identifiers "
            "and their own approvals; prior local audit records remain in the "
            "history.",
            "FastSurfer ACT-HSVS workflow documentation: "
            "docs/user/workflows/fastsurfer-act-hsvs.md",
        ),
        _entry(
            "side_effect.void_fastsurfer_unconfirmed",
            "Marks an unconfirmed job record void after scheduler checks.",
            "Marks the selected unconfirmed local submission record as voided "
            "after read-only scheduler and accounting queries over the stated "
            "time window find no matching job. No remote files are deleted and "
            "no replacement job is submitted.",
            "A voided attempt identifier is never reused. Register a new "
            "attempt with a new attempt identifier and its own approval id, "
            "then submit it explicitly.",
            "FastSurfer ACT-HSVS workflow documentation: "
            "docs/user/workflows/fastsurfer-act-hsvs.md",
        ),
        _entry(
            "side_effect.release_fastsurfer_remote_lock",
            "Releases an owner-matched stale remote lock directory.",
            "On the cluster, a recorded owner file inside the matching run lock "
            "directory is removed with rm and the lock directory itself is "
            "removed with rmdir; an empty lock directory is removed with rmdir "
            "alone. rm -rf is never used. No job is cancelled, no result or "
            "subjects directory is deleted, and nothing is resubmitted.",
            "Releasing a lock that a live controller still uses can allow "
            "overlapping submissions. If a submission outcome is uncertain "
            "after a lock is released, reconcile that submission before "
            "submitting any new attempt so no job is duplicated.",
            "FastSurfer ACT-HSVS workflow documentation: "
            "docs/user/workflows/fastsurfer-act-hsvs.md",
        ),
    )
}


def all_keys() -> tuple[str, ...]:
    """Every canonical key, sorted."""
    return tuple(sorted(CANONICAL_HELP))


def has(key: str) -> bool:
    return key in CANONICAL_HELP


def get(key: str) -> HelpText:
    """Resolve a canonical key; raises ``KeyError`` for an unknown key."""
    try:
        return CANONICAL_HELP[key]
    except KeyError:
        raise KeyError(f"unknown canonical help key: {key!r}") from None


def resolve_tooltip(key: str) -> str:
    return get(key).tooltip


def resolve_consequence(key: str) -> str:
    return get(key).consequence


def resolve_recovery(key: str) -> str:
    return get(key).recovery


def resolve_documentation(key: str) -> str:
    """Caption / expander text. Never use this as tooltip Markdown."""
    return get(key).documentation


def inline_guidance(key: str) -> str:
    """Visible inline consequence + recovery text for a canonical key.

    This is the always-visible explanation that must accompany a high-risk
    control. It is deliberately separate from ``tooltip`` (which Streamlit only
    reveals on pointer hover) and from ``documentation`` (which belongs in a
    caption/expander, never in tooltip Markdown).

    It carries no Markdown links and no documentation paths, so it is safe to
    render as ``st.caption(ui_help.inline_guidance("<key>"))``.
    """
    entry = get(key)
    return f"Consequence: {entry.consequence} Recovery: {entry.recovery}"


def is_canonical_tooltip(text: str) -> bool:
    """True if *text* is exactly one canonical tooltip string."""
    return any(entry.tooltip == text for entry in CANONICAL_HELP.values())


def is_canonical_text(text: str) -> bool:
    """True if *text* is exactly any canonical field value."""
    for entry in CANONICAL_HELP.values():
        if text in (
            entry.tooltip,
            entry.consequence,
            entry.recovery,
            entry.documentation,
        ):
            return True
    return False
