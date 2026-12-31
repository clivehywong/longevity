#!/usr/bin/env python3
"""Manage NeuConn local user accounts.

Examples:
    python script/neuconn_users.py init --username admin
    python script/neuconn_users.py add-user --username ra1 --role ra --projects loneliness
    python script/neuconn_users.py add-user --username analyst1 --role analyst --projects longevity,loneliness
    python script/neuconn_users.py set-projects --username ra1 --projects longevity,loneliness
    python script/neuconn_users.py set-permissions --username ra1 --permissions identity_confirm
    python script/neuconn_users.py reset-password --username ra1
    python script/neuconn_users.py list-users

Roles:
    admin    full access, including Settings and administrator-only overrides
    ra       project-scoped Data Ingest + Data QC only
    analyst  project-scoped Data Ingest + Data QC plus the analysis categories
             a project exposes; no administrator-only privilege

Capabilities (optional, per user):
    identity_confirm  confirm strong identity conflicts, update a subject's
                      stored DICOM identity key, and commit with explicit
                      audited overrides for duplicate sessions, failed or
                      unavailable T1 checks, or failed DICOM data checks;
                      grants no other administrator privilege — it does not
                      grant Settings, user management, BIDS recovery,
                      ingest-job cancel/re-ingest/retry, committing despite
                      unresolved identity cases, or any other
                      administrator-only action
"""

from __future__ import annotations

import argparse
import getpass
import os
import secrets
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.auth import (  # noqa: E402
    create_user,
    init_admin,
    load_users,
    reset_password,
    set_disabled,
    set_display_name,
    set_permissions,
    set_projects,
)
from utils.projects import auth_settings, load_registry  # noqa: E402


def _auth(args):
    registry = load_registry(Path(args.registry) if args.registry else None)
    settings = auth_settings(registry)
    if args.auth_file:
        settings["users_file"] = str(Path(args.auth_file).expanduser().resolve())
    return settings


def _prompt_password(confirm: bool = True, min_length: int = 10) -> str:
    print(f"Password must be at least {min_length} characters.")
    password = getpass.getpass("Password: ")
    if len(password) < min_length:
        raise ValueError(f"Password must be at least {min_length} characters.")
    if confirm:
        again = getpass.getpass("Repeat password: ")
        if password != again:
            raise ValueError("Passwords do not match.")
    return password


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", help="Path to projects.yaml")
    parser.add_argument("--auth-file", help="Override users.yaml path")
    sub = parser.add_subparsers(dest="command", required=True)

    init_p = sub.add_parser("init", help="Create the first administrator")
    init_p.add_argument("--username", default="admin")
    init_p.add_argument("--password-file", help="Write the generated password to this 0600 file")
    init_p.add_argument("--projects", default="", help="Comma-separated project IDs")

    add_p = sub.add_parser("add-user", help="Create a user")
    add_p.add_argument("--username", required=True)
    add_p.add_argument("--role", choices=["admin", "ra", "analyst"], default="ra")
    add_p.add_argument("--projects", default="", help="Comma-separated project IDs")
    add_p.add_argument("--display-name", default="")
    add_p.add_argument("--password-file", help="Read password from this file instead of prompting")

    reset_p = sub.add_parser("reset-password", help="Reset a user's password")
    reset_p.add_argument("--username", required=True)
    reset_p.add_argument("--password-file")

    name_p = sub.add_parser("set-display-name", help="Change a user's display name")
    name_p.add_argument("--username", required=True)
    name_p.add_argument("--display-name", required=True)

    projects_p = sub.add_parser("set-projects", help="Change a user's project assignments")
    projects_p.add_argument("--username", required=True)
    projects_p.add_argument("--projects", required=True, help="Comma-separated project IDs")

    permissions_p = sub.add_parser(
        "set-permissions", help="Replace a user's optional capabilities"
    )
    permissions_p.add_argument("--username", required=True)
    permissions_p.add_argument(
        "--permissions",
        required=True,
        help="Comma-separated capabilities (identity_confirm); empty string clears",
    )

    disable_p = sub.add_parser("disable-user", help="Disable a user")
    disable_p.add_argument("--username", required=True)

    enable_p = sub.add_parser("enable-user", help="Enable a user")
    enable_p.add_argument("--username", required=True)

    sub.add_parser("list-users", help="List users")

    args = parser.parse_args()
    auth = _auth(args)
    try:
        return _dispatch(args, auth)
    except (ValueError, KeyError, PermissionError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def _dispatch(args, auth):
    if args.command == "init":
        projects = [p.strip() for p in args.projects.split(",") if p.strip()]
        password = secrets.token_urlsafe(18)
        init_admin(auth, username=args.username, password=password, projects=projects)
        if args.password_file:
            path = Path(args.password_file).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(password + "\n", encoding="utf-8")
            os.chmod(path, 0o600)
            print(f"Admin user {args.username!r} created. Password written to {path}")
        else:
            print(f"Admin user {args.username!r} created.")
            print(f"One-time password: {password}")
        print(f"User file: {auth['users_file']}")
        return 0

    if args.command == "add-user":
        projects = [p.strip() for p in args.projects.split(",") if p.strip()]
        if args.password_file:
            password = Path(args.password_file).expanduser().read_text(encoding="utf-8").strip()
        else:
            password = _prompt_password(min_length=int(auth.get("min_password_length", 10)))
        create_user(
            auth,
            username=args.username,
            password=password,
            role=args.role,
            projects=projects,
            display_name=args.display_name or args.username,
        )
        print(f"User {args.username!r} created.")
        return 0

    if args.command == "reset-password":
        if args.password_file:
            password = Path(args.password_file).expanduser().read_text(encoding="utf-8").strip()
        else:
            password = _prompt_password(min_length=int(auth.get("min_password_length", 10)))
        reset_password(auth, args.username, password)
        print(f"Password reset for {args.username!r}.")
        return 0

    if args.command == "set-display-name":
        set_display_name(auth, args.username, args.display_name)
        print(f"Updated display name for {args.username!r}: {args.display_name}")
        return 0

    if args.command == "set-projects":
        projects = [p.strip() for p in args.projects.split(",") if p.strip()]
        set_projects(auth, args.username, projects)
        print(f"Updated projects for {args.username!r}: {', '.join(projects) or '-'}")
        return 0

    if args.command == "set-permissions":
        permissions = [p.strip() for p in args.permissions.split(",") if p.strip()]
        set_permissions(auth, args.username, permissions)
        print(
            f"Updated permissions for {args.username!r}: "
            f"{', '.join(permissions) or '-'}"
        )
        return 0

    if args.command == "disable-user":
        set_disabled(auth, args.username, True)
        print(f"Disabled {args.username!r}.")
        return 0

    if args.command == "enable-user":
        set_disabled(auth, args.username, False)
        print(f"Enabled {args.username!r}.")
        return 0

    if args.command == "list-users":
        users = load_users(auth)
        if not users:
            print("No users configured.")
            return 0
        for username, record in sorted(users.items()):
            print(
                f"{username:20s} role={record.get('role', '?'):5s} "
                f"projects={','.join(record.get('projects', [])) or '-'} "
                f"permissions={','.join(record.get('permissions', []) or []) or '-'} "
                f"disabled={bool(record.get('disabled'))}"
            )
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
