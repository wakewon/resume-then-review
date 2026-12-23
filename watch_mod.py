"""Local Claude Code Mod installation and one-shot in-process delivery."""
from __future__ import annotations
import contextlib, json, os, pathlib, re, sys, time
import watch_core as core

P = pathlib.Path
HERE = P(__file__).resolve().parent
NAME = "rtr-resume"
OFFER_SECONDS = 15


def render(home):
    argv = [sys.executable, "-E", "-s", "-X", "utf8", str(HERE / "watch.py"), "--home", str(home), "mod"]
    source = (HERE / "resume_mod.js").read_text(encoding="utf-8")
    source = source.replace("__RTR_WINDOWS__", core.j(os.name == "nt"))
    return source.replace("__RTR_COMMAND__", core.j(argv)).replace("__RTR_INBOX__", core.j(str(home / "mod-inbox") + os.sep))


def install(store, directory=None):
    """Explicit install only. Never replace an unrelated plugin or change any trust or permission setting."""
    plugin = directory or P(os.environ.get("CLAUDE_CONFIG_DIR") or P.home() / ".claude") / "skills" / NAME
    config = plugin / ".claude-plugin/plugin.json"
    hook = plugin / "hooks/hooks.json"
    entry = plugin / "hooks/register.js"
    marker = plugin / ".claude-plugin/session-watch.json"
    if any(core.is_link(f) for f in (plugin, marker.parent, hook.parent, marker, config, entry, hook)):
        raise core.Problem("settings-link", "not installing over a link", file=str(plugin))
    files = {config: core.j({"name": NAME, "version": core.VERSION, "description": "Continue an opted-in idle session after verified quota recovery",
                             "author": {"name": core.NAME}}),
             hook: core.j({"modules": ["./register.js"]}), entry: render(store.home)}
    if plugin.exists():
        expected = {"home": str(store.home), "hashes": {f.name: core.h(f.read_bytes()) for f in files if f.is_file()}}
        if not marker.is_file() or json.loads(marker.read_text(encoding="utf-8")) != expected:
            raise core.Problem("settings-file", "unexpected plugin or local changes", file=str(plugin))
    for path, text in files.items():
        core.private(path.parent)
        core.atomic(path, text)
    core.atomic(marker, core.j({"home": str(store.home), "hashes": {f.name: core.h(f.read_bytes()) for f in files}}))
    store.put("mod", {"dir": str(plugin), "version": core.VERSION})
    return {"plugin": str(plugin), "version": core.VERSION}


def offer(store, q, seconds=OFFER_SECONDS):
    """Give the Mod first refusal. The mailbox contains no prompt, command or authorization."""
    if q.how != "idle" or not store.meta("mod"): return None
    if not store.offer_mod(q, store.clock() + seconds): return None
    path = core.private(store.home / "mod-inbox") / q.session
    core.atomic(path, q.id)
    deadline = time.monotonic() + seconds
    try:
        while True:
            with store.tx(False) as c:
                row = c.execute("select status from actions where id=?", (q.id,)).fetchone()
            if not row: return core.gate("changed")
            if row["status"] != "claimed":
                return {"code": "done", "status": row["status"], "how": "mod"}
            if time.monotonic() >= deadline: return None
            time.sleep(.2)
    finally:
        with contextlib.suppress(OSError):
            if path.read_text(encoding="utf-8") == q.id: path.unlink()


def receive(store, method, session, token):
    """Private argv from the Mod. Never accept an identity or a prompt supplied by the mailbox."""
    s = core.sid(session)
    if not re.fullmatch("[0-9a-f]{32}", token): return {}
    pid = os.getppid()
    if method != "take":
        if method not in ("decline", "started", "ended", "capped", "denied", "cancelled", "refused", "unknown"): return {}
        return {"ok": store.mod_report(s, token, pid, method)}
    import watch_run as run, watch_setup as setup
    v, d = store.get(s)
    if not d.get("incident") or not store.meta("mod"): return {}
    if setup.hooks_state(core.working_dir(d), store.home)["state"] != "ok": return {}
    live = run.agents()
    store.reap(live)
    q = core.Claim(token, s, None, "resume", "mod", v, d["incident"]["id"], d)
    if not store.begin(q, live, require_listing=True, mod_pid=pid): return {}
    marker = "[rtr-" + token + "]"
    return {"text": run.resume_prompt(d, d["incident"]) + "\n" + marker, "marker": marker, "limit": d["max_turns"],
            "root": core.working_dir(d), "until": int((store.clock() + 3) * 1000)}
