"""The targeted rsync of the isolated custom atlas dataset.

``--delete`` may only be used when the destination is exactly the project's own
``atlases/xcpd_project_atlases`` directory; staging prunes stale files locally
and the remote copy must not keep a second image for the same atlas after a
template or resolution change.

These tests build the command only — no rsync, no ssh and no cluster is touched.

Run:
    python -m pytest tests/test_xcpd_atlas_dataset_rsync.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.xcpd import (  # noqa: E402
    atlas_dataset_rsync_delete_is_safe,
    build_atlas_dataset_rsync_command,
)
from utils.xcpd_atlases import (  # noqa: E402
    PROJECT_ATLAS_DATASET_DIRNAME,
    remote_xcpd_atlas_dataset_path,
)

REMOTE_BASE = "/remote/project"
LOCAL_DATASET = f"/local/project/atlases/{PROJECT_ATLAS_DATASET_DIRNAME}"
REMOTE_DATASET = remote_xcpd_atlas_dataset_path(REMOTE_BASE)


def test_remote_path_is_the_isolated_dataset() -> None:
    assert REMOTE_DATASET == f"{REMOTE_BASE}/atlases/{PROJECT_ATLAS_DATASET_DIRNAME}"


def test_delete_is_used_for_the_isolated_dataset() -> None:
    assert atlas_dataset_rsync_delete_is_safe(LOCAL_DATASET, REMOTE_DATASET) is True
    cmd = build_atlas_dataset_rsync_command(
        LOCAL_DATASET, REMOTE_DATASET, user="tester", host="cluster"
    )
    assert cmd[:3] == ["rsync", "-avz", "--delete"]
    assert cmd[-2] == f"{LOCAL_DATASET}/"
    assert cmd[-1] == f"tester@cluster:{REMOTE_DATASET}/"


def test_delete_is_omitted_for_a_wider_destination() -> None:
    assert atlas_dataset_rsync_delete_is_safe(LOCAL_DATASET, f"{REMOTE_BASE}/atlases") is False
    cmd = build_atlas_dataset_rsync_command(
        LOCAL_DATASET, f"{REMOTE_BASE}/atlases", user="tester", host="cluster"
    )
    assert "--delete" not in cmd


@pytest.mark.parametrize(
    "remote",
    [
        "",
        "/",
        "/remote/project",
        "/remote/project/atlases/other_dataset",
        f"/remote/{PROJECT_ATLAS_DATASET_DIRNAME}",
        "/remote/project/derivatives/xcpd_project_atlases",
    ],
)
def test_unsafe_destinations_never_get_delete(remote: str) -> None:
    assert atlas_dataset_rsync_delete_is_safe(LOCAL_DATASET, remote) is False


def test_local_side_must_also_be_the_isolated_dataset() -> None:
    assert atlas_dataset_rsync_delete_is_safe("/local/project/atlases", REMOTE_DATASET) is False
    assert atlas_dataset_rsync_delete_is_safe("", REMOTE_DATASET) is False


def test_ssh_options_are_preserved() -> None:
    cmd = build_atlas_dataset_rsync_command(
        LOCAL_DATASET,
        REMOTE_DATASET,
        user="tester",
        host="cluster",
        port=2222,
        ssh_key="~/.ssh/id_ed25519",
    )
    assert "-e" in cmd
    ssh_arg = cmd[cmd.index("-e") + 1]
    assert "-p 2222" in ssh_arg
    assert "id_ed25519" in ssh_arg
    assert "--delete" in cmd


def test_default_port_adds_no_ssh_options() -> None:
    cmd = build_atlas_dataset_rsync_command(
        LOCAL_DATASET, REMOTE_DATASET, user="tester", host="cluster", port=22
    )
    assert "-e" not in cmd


def test_command_never_runs_anything() -> None:
    """The builder returns a list; nothing is executed here."""
    cmd = build_atlas_dataset_rsync_command(
        LOCAL_DATASET, REMOTE_DATASET, user="tester", host="cluster"
    )
    assert isinstance(cmd, list)
    assert all(isinstance(part, str) for part in cmd)
