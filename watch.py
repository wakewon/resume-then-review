#!/usr/bin/env python3
"""Resume Then Review: entry point. Hook calls take a short path; everything else is in watch_cli."""
import sys


def hook(argv):
    """`--home DIR hook`. Prints context for Claude or nothing, and never fails: problems go to a small local log."""
    home, event = argv[1], None
    try:
        import json, os, re
        if "--self-test" in argv:
            import watch_core as core
            core.Store(home, timeout=3)
            print("ok")
            return
        raw = sys.stdin.buffer.read(16_000_001)
        if len(raw) > 16_000_000: raise ValueError("oversized")
        x = json.loads(raw)
        event = x.get("hook_event_name") if isinstance(x, dict) else None
        # Windows exec-form hooks bypass the POSIX shell's notice test.
        if event == "PostToolBatch" and not os.path.isfile(os.path.join(home, "notice")): return
        import watch_core as core
        client = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "")
        say = core.Store(home, timeout=3).hook(x, os.environ.get("WATCH_OWNER"), client if re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", client) else None)
        if say is core.MOD_BLOCK:
            print(json.dumps({"decision": "block", "reason": "Resume Then Review cancelled its duplicate or stale continuation."}))
        elif say: print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": say}}))
    except Exception as ex:
        try:
            import watch_core as core
            core.log_hook_error(home, ex, event)
        except Exception: pass


if __name__ == "__main__":
    if sys.platform == "win32":
        if sys.stdout: sys.stdout.reconfigure(encoding="utf-8")
        if sys.stderr: sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    if sys.argv[1:2] == ["--home"] and sys.argv[3:4] == ["hook"]: hook(sys.argv[1:])
    else:
        from watch_cli import entry
        sys.exit(entry())
