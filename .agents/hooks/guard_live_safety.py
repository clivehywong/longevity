#!/usr/bin/env python3
"""PreToolUse hook: guard live NeuConn services and dirty working-tree state."""

from __future__ import annotations

import json
import re
import sys

CMD_PREFIX = r"(?:^|[;&|\n(`]\s*)(?:(?:sudo|nohup|setsid|env(?:\s+[A-Za-z_][A-Za-z0-9_]*=\S+)*)\s+)*"
RUN_SH_RE = re.compile(
    CMD_PREFIX + r"(?:(?:bash|sh|source)(?:\s+-[A-Za-z]*c)?\s+|\.\s+)?[\"']?(?:\./|[^\s;&|\"'`()]*/)?run\.sh(?:[\s\"'`)&;|\n]|$)"
)
GIT_RESET_HARD_RE = re.compile(
    CMD_PREFIX + r"(?:[^\s;&|]+/)?git\b[^\n;&|]*\breset\b[^\n;&|]*--hard\b"
)
GIT_CLEAN_FORCE_RE = re.compile(
    CMD_PREFIX + r"(?:[^\s;&|]+/)?git\b[^\n;&|]*\bclean\b[^\n;&|]*(?:-[A-Za-z]*f[A-Za-z]*|--force)(?:\b|$)"
)
KILL_LIVE_SERVICE_RE = re.compile(
    CMD_PREFIX + r"(?:[^\s;&|]+/)?(?:kill|pkill|killall)\b[^\n;&|]*(?:uploader_server|8502|streamlit|8501)\b"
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
    if not isinstance(cmd, str) or not cmd.strip():
        print(json.dumps({"decision": "allow"}))
        return

    if RUN_SH_RE.search(cmd):
        print(
            json.dumps(
                {
                    "decision": "deny",
                    "reason": (
                        "Running run.sh is blocked by live-deployment safety policy. "
                        "Restart the live Streamlit app only via an explicitly approved "
                        "command with its exact flags and cwd."
                    ),
                }
            )
        )
        return

    if GIT_RESET_HARD_RE.search(cmd) or GIT_CLEAN_FORCE_RE.search(cmd):
        print(
            json.dumps(
                {
                    "decision": "deny",
                    "reason": (
                        "Destructive git reset --hard / git clean -f is blocked to "
                        "protect uncommitted research scripts and dirty working-tree state."
                    ),
                }
            )
        )
        return

    if KILL_LIVE_SERVICE_RE.search(cmd):
        print(
            json.dumps(
                {
                    "decision": "ask",
                    "reason": (
                        "Signalling/killing the live NeuConn Streamlit (port 8501) or "
                        "uploader (port 8502) process requires explicit user approval."
                    ),
                }
            )
        )
        return

    print(json.dumps({"decision": "allow"}))


if __name__ == "__main__":
    main()
