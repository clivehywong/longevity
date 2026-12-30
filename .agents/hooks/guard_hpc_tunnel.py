#!/usr/bin/env python3
"""PreToolUse hook: block direct SSH/SCP/RSYNC/SFTP connections to hpclogin1."""

from __future__ import annotations

import json
import re
import sys

REMOTE_CMD_RE = re.compile(r"\b(?:ssh|scp|rsync|sftp)\b[^\n;&|]*hpclogin1")
DENY_REASON = (
    "Direct connection to hpclogin1 is blocked due to login rate limits. "
    "Use the persistent SSH tunnel on localhost:2222 "
    "(see .agents/skills/hpc-ops/SKILL.md and neuconn_app/config/longevity_config.yaml)."
)


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print(json.dumps({"decision": "allow"}))
        return

    tool_call = payload.get("toolCall") if isinstance(payload, dict) else None
    args = tool_call.get("args") if isinstance(tool_call, dict) else None
    cmd = args.get("CommandLine", "") if isinstance(args, dict) else ""

    if isinstance(cmd, str) and REMOTE_CMD_RE.search(cmd):
        print(json.dumps({"decision": "deny", "reason": DENY_REASON}))
        return

    print(json.dumps({"decision": "allow"}))


if __name__ == "__main__":
    main()
