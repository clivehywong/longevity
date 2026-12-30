#!/usr/bin/env python3
"""PreToolUse hook: prompt before writing non-whitelisted files directly at repo root."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ALLOWED_ROOT_FILES = frozenset(
    {
        "AGENTS.md",
        "CLAUDE.md",
        "QUICK_START.md",
        "pytest.ini",
        ".gitignore",
    }
)


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print(json.dumps({"decision": "allow"}))
        return

    if not isinstance(payload, dict):
        print(json.dumps({"decision": "allow"}))
        return

    tool_call = payload.get("toolCall")
    args = tool_call.get("args") if isinstance(tool_call, dict) else None
    raw_path = args.get("Path", "") if isinstance(args, dict) else ""
    if not isinstance(raw_path, str) or not raw_path.strip():
        print(json.dumps({"decision": "allow"}))
        return

    cwd_raw = payload.get("cwd")
    base_dir = Path(cwd_raw) if isinstance(cwd_raw, str) and cwd_raw.strip() else REPO_ROOT
    target = Path(raw_path)
    if not target.is_absolute():
        target = base_dir / target
    target = target.resolve(strict=False)
    repo_root = REPO_ROOT.resolve(strict=False)

    if target.parent == repo_root and target.name not in ALLOWED_ROOT_FILES:
        reason = (
            f"Writing '{target.name}' directly at repository root is outside the "
            "AGENTS.md §1 root whitelist. Confirm only if updating the whitelist "
            "intentionally; otherwise place scripts in script/ or tmp/scripts/, "
            "docs in docs/, tests in tests/."
        )
        print(json.dumps({"decision": "ask", "reason": reason}))
        return

    print(json.dumps({"decision": "allow"}))


if __name__ == "__main__":
    main()
