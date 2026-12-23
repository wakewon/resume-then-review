"""Project hooks, self-checks, session listing and clean-up. Standard library only."""
from __future__ import annotations
import contextlib, json, os, pathlib, re, shlex, shutil, stat, subprocess, sys, time
import watch_core as core
import watch_run as run
from watch_core import EVENTS, QUOTA, Problem, h

P = pathlib.Path
TOOL = P(__file__).resolve().with_name("watch.py")
SETTINGS = ".claude/settings.local.json"
OURS = re.compile(r"(?<![\w.-])watch\.py['\"]?\s+['\"]?--home['\"]?\s.+?\s['\"]?hook['\"]?(?:\s|$)")


# ---------------------------------------------------------------- where hooks live

def mine(path):
    """Same owner as this process; a missing entry is no objection."""
    try: return os.name == "nt" or path.lstat().st_uid == os.getuid()
    except FileNotFoundError: return True


def settings_root(folder):
    """The folder whose .claude/settings.local.json Claude Code reads for a session started in `folder`:
    the repository root, for a worktree the main checkout, otherwise the folder itself."""
    folder = P(folder).expanduser().resolve()
    for base in (folder, *folder.parents):
        mark, root = base / ".git", base
        if not mark.exists(): continue
        if mark.is_file():
            with contextlib.suppress(OSError, ValueError):
                m = re.match(r"gitdir: ([^\n]+)", mark.read_text())
                git = (base / m[1]).resolve() if m else base
                if (git / "commondir").is_file():
                    common = (git / (git / "commondir").read_text().strip()).resolve()
                    if common.name == ".git": root = common.parent
        return folder if root == P.home() or not all(map(mine, (root, root / ".git", root / ".claude"))) else root
    return folder


def hook_command(home, event):
    """Always exits 0 and stays silent on errors: a broken tracker must never block a prompt or a stop."""
    parts = [sys.executable, "-E", "-s", str(TOOL), "--home", str(home), "hook"]
    call = shlex.join(parts) + " 2>/dev/null || true"
    return f"[ ! -f {shlex.quote(str(home / 'notice'))} ] || " + call if event == "PostToolBatch" else call


def direct_hook(home):
    """Exec form preserves the original UTF-8 JSON pipe, including on Windows."""
    return {"type": "command", "command": sys.executable, "timeout": 10,
            "args": ["-E", "-s", "-X", "utf8", str(TOOL), "--home", str(home), "hook"]}


def make_hooks(home):
    home, config = P(home).expanduser().resolve(), {}
    for event in EVENTS:
        hook = direct_hook(home) if os.name == "nt" else {"type": "command", "command": hook_command(home, event), "timeout": 10}
        config[event] = [{"matcher": "|".join(QUOTA), "hooks": [hook]} if event == "Notification" else {"hooks": [hook]}]
    return {"hooks": config}


def read_settings(folder):
    root = settings_root(folder)
    file = root / SETTINGS
    if core.is_link(file.parent) or core.is_link(file): raise Problem("settings-link", "the project's .claude folder or settings file is a link", file=str(file))
    if not file.exists(): return root, file, None, {}
    if not file.is_file() or file.stat().st_size > 1_000_000: raise Problem("settings-file", "the project settings file is not a plain small file", file=str(file))
    text = file.read_text(encoding="utf-8")
    try: data = json.loads(text) if text.strip() else {}
    except ValueError: raise Problem("settings-json", "the project settings file has comments or is not valid JSON", file=str(file)) from None
    groups = data.get("hooks", {}) if isinstance(data, dict) else None
    if not isinstance(groups, dict) or any(not isinstance(v, list) or any(not isinstance(g, dict) or not isinstance(g.get("hooks", []), list) for g in v) for v in groups.values()):
        raise Problem("settings-json", "the project's hooks have an unexpected form", file=str(file))
    return root, file, text, data


def ours(hook):
    if not isinstance(hook, dict) or not isinstance(hook.get("command"), str): return False
    args = hook.get("args")
    if args is None: return bool(OURS.search(hook["command"]))
    return (isinstance(args, list) and len(args) >= 4 and all(isinstance(x, str) for x in args)
            and re.split(r"[\\/]", args[-4])[-1] == "watch.py" and args[-3] == "--home" and args[-1] == "hook")


def our_hooks(data):
    return [(event, hook, g.get("matcher")) for event, groups in data.get("hooks", {}).items()
            for g in groups for hook in g.get("hooks", []) if ours(hook)]


def hook_homes(found):
    return {hook["args"][-2] if hook.get("args") else command_home(hook["command"])
            for _, hook, _ in found}


def command_home(command):
    match = re.search(r"'--home'\s+'((?:''|[^'])*)'\s+'hook'", command)
    if match: return match[1].replace("''", "'")
    with contextlib.suppress(ValueError, IndexError):
        words = shlex.split(command)
        return words[words.index("--home") + 1]
    return None


def hooks_state(folder, home):
    """'ok', 'none', 'old' (other version or path), 'other' (another state library), 'disabled' or 'broken'."""
    home = P(home).expanduser().resolve()
    try: _, file, _, data = read_settings(folder)
    except (Problem, OSError, UnicodeDecodeError) as ex:
        return {"state": "broken", "code": getattr(ex, "code", "settings-file"), "file": getattr(ex, "detail", {}).get("file")}
    found = our_hooks(data)
    want = our_hooks(make_hooks(home))
    homes = hook_homes(found)
    state = ("none" if not found else "disabled" if data.get("disableAllHooks") else "ok" if sorted(found, key=core.j) == sorted(want, key=core.j)
             else "other" if homes - {str(home)} else "old")
    return {"state": state, "file": str(file)}


def git(root, *args):
    cli = run.windows_executable("git", os.get_exec_path(), ()) if os.name == "nt" else "git"
    if not cli: return None
    try: return subprocess.run([cli, "-C", str(root), *args], capture_output=True, encoding="utf-8",
                               stdin=subprocess.DEVNULL, timeout=10, creationflags=run.HIDDEN)
    except (OSError, subprocess.TimeoutExpired): return None


def hooks_plan(folder, home, remove=False):
    """What installing or removing would write. Every other setting and hook stays as it is."""
    home = P(home).expanduser().resolve()
    root, file, before, data = read_settings(folder)
    if data.get("disableAllHooks") and not remove: raise Problem("hooks-disabled", "hooks are switched off in the project settings", file=str(file))
    homes = hook_homes(our_hooks(data)) - {str(home), None}
    new = json.loads(json.dumps(data))
    hooks = new.setdefault("hooks", {})
    for event in list(hooks):
        kept = []
        for g in hooks[event]:
            rest = [x for x in g.get("hooks", []) if not ours(x)]
            if rest or not g.get("hooks"): kept.append(g | {"hooks": rest} if "hooks" in g else g)
        if kept: hooks[event] = kept
        else: del hooks[event]
    if not remove:
        for event, groups in make_hooks(home)["hooks"].items(): hooks[event] = hooks.get(event, []) + groups
    if not hooks: del new["hooks"]
    indent = re.match(r"\s*\{\r?\n([ \t]+)\"", before or "")
    after = json.dumps(new, ensure_ascii=False, indent=indent[1] if indent else 2) + "\n" if new or before is not None else None
    ignored, tracked = git(root, "check-ignore", "-q", SETTINGS), git(root, "ls-files", "--error-unmatch", SETTINGS)
    return {"folder": str(root), "file": str(file), "before": before, "after": after, "changed": new != data, "replaces": sorted(homes),
            "expect": h(core.j([str(file), before, after, remove]).encode()), "tracked": bool(tracked and tracked.returncode == 0),
            "exclude": not remove and bool(ignored and ignored.returncode == 1)}


def hooks_apply(folder, home, remove=False, expect=None):
    if not remove:
        try: version = run.client_version("claude")
        except Problem: version = ()                 # perhaps only the editor's own copy is installed
        if version and version < run.MIN_CLAUDE: raise Problem("old-claude", "Claude Code 2.1.335 or later is needed")
    plan = hooks_plan(folder, home, remove)
    if expect is not None and plan["expect"] != expect: raise Problem("settings-changed", "the project settings changed in the meantime; look at them again")
    file, home = P(plan["file"]), P(home).expanduser().resolve()
    if plan["exclude"] and not plan["tracked"]:
        where = git(plan["folder"], "rev-parse", "--git-path", "info/exclude")
        if where and where.returncode == 0:
            target = P(plan["folder"]) / where.stdout.strip()
            target.parent.mkdir(exist_ok=True)
            if core.is_link(target) or core.is_link(target.parent): raise Problem("settings-link", "exclude file is a link", file=str(target))
            old = target.read_text(encoding="utf-8") if target.exists() else ""
            with target.open("a", encoding="utf-8") as f: f.write(("" if not old or old.endswith("\n") else "\n") + "/" + SETTINGS + "\n")
    if plan["changed"]:
        file.parent.mkdir(exist_ok=True)
        if plan["before"] is not None:
            backups = core.private(home / "backups")
            core.atomic(backups / f"{time.strftime('%Y%m%d-%H%M%S')}-{h(str(file).encode())[:8]}-settings.local.json", plan["before"])
            mode = stat.S_IMODE(file.stat().st_mode)
        else: mode = 0o600
        core.atomic(file, plan["after"])
        file.chmod(mode)
    return {k: plan[k] for k in ("folder", "file", "changed", "exclude", "tracked")}


# ---------------------------------------------------------------- sessions to choose from

def same_project(cwd, root):
    if not isinstance(cwd, str) or not P(cwd).is_absolute(): return False
    cwd, root = P(cwd).resolve(), P(root).resolve()
    return cwd == root or root in cwd.parents or settings_root(cwd) == settings_root(root)


def sessions(store, root=None):
    """Sessions running now (official list) and those whose hooks reported in, newest first. Names and times only."""
    live, t, rows = run.agents(), store.clock(), {}
    with store.tx(False) as c:
        for r in c.execute("select * from seen where last>? order by last desc limit 300", (t - 14 * 86400,)):
            rows[r["sid"]] = {"title": r["title"], "cwd": r["cwd"], "client": r["client"], "last": r["last"], "status": None}
        tracked = {r["sid"] for r in c.execute("select sid from sessions")}
    for s, a in (live or {}).items():
        old = rows.get(s, {"client": None, "last": None})
        rows[s] = old | {"title": a["name"] or old.get("title"), "cwd": a["cwd"] or old.get("cwd"), "status": a["status"] or "idle",
                         "started": a["startedAt"] / 1000 if type(a["startedAt"]) in (int, float) else None}
    picked = [{"session": s, "tracked": s in tracked} | x for s, x in rows.items() if root is None or same_project(x["cwd"], root)]
    return {"listed": live is not None, "sessions": sorted(picked, key=lambda x: (x["status"] is None, -(x["last"] or x.get("started") or 0)))[:100]}


def check_goal(root, spec):
    """Test a goal draft against the files as they are now."""
    spec = core.normalize_goal(spec)
    files, problems, checks = core.inspect_goal(P(root).expanduser().resolve(), spec)
    say = lambda ex: ex and {"code": ex.code, "text": str(ex)} | ex.detail
    return {"spec": spec, "marker": core.marker(spec), "checks": {k: say(v) for k, v in checks.items()},
            "files": {name: {"bytes": len(files[name])} if name in files else say(problems.get(name)) for name in core.wanted_files(spec)}}


def review_detail(store, action):
    if not re.fullmatch(r"[0-9a-f]{32}", str(action)): raise Problem("no-review", "unknown review")
    packet = store.home / "review-inbox" / action
    if not packet.is_dir(): raise Problem("no-review", "the review folder no longer exists")
    out = {"packet": str(packet), "verdict": None, "report": None, "log": None}
    with contextlib.suppress(Problem): out["verdict"] = run.read_verdict(packet / "verdict.json")
    for key, name in (("report", "verdict.md"), ("log", "codex-stderr.txt")):
        if (packet / name).is_file(): out[key] = str(packet / name)
    with store.tx(False) as c: row = c.execute("select sid,goal,body from actions where id=?", (action,)).fetchone()
    thread = json.loads(row["body"]).get("thread") if row else None
    return out | {"session": row and row["sid"], "goal": row and row["goal"], "link": run.codex_link(packet, thread)}


# ---------------------------------------------------------------- self-check and clean-up

def doctor(store, deep=True):
    """Every precondition as {id, ok, ...}: ok is None when it cannot be told."""
    out = []
    def add(what, ok, /, **detail): out.append({"id": what, "ok": ok} | detail)
    zones = core.has_zone_data()
    add("timezone", zones or None, local_fallback=not zones)
    add("python", sys.version_info >= (3, 10), version=".".join(map(str, sys.version_info[:3])), path=sys.executable)
    p = subprocess.run([sys.executable, "-E", "-s", str(TOOL), "--home", str(store.home), "hook", "--self-test"], capture_output=True, text=True, timeout=30, creationflags=run.HIDDEN)
    add("tool", p.stdout.strip() == "ok", version=core.VERSION, path=str(TOOL), home=str(store.home))
    for name, least in (("claude", run.MIN_CLAUDE), ("codex", ())):
        try:
            path, version = run.locate(name), run.client_version(name)
            add(name, version >= least and bool(version), version=".".join(map(str, version)), path=path, least=".".join(map(str, least)))
            add(name + "-login", run.signed_in(name))
        except Problem as ex: add(name, False, code=ex.code)
    live = run.agents()
    add("list", live is not None, count=len(live or {}))
    usage = store.meta("usage") or {}
    add("usage", None if not usage.get("tried") else not usage.get("error"), at=usage.get("at"), code=usage.get("error"))
    if deep and any(x["id"] == "codex" and x["ok"] for x in out):
        probe = core.private(store.home / "probe" / core.new_id())
        try:
            core.atomic(probe / "request.json", "{}\n")
            add("isolation", run.isolated(run.locate("codex"), probe, store.db))
        finally: shutil.rmtree(probe, ignore_errors=True)
    with store.tx(False) as c:
        for r in c.execute("select root,name from projects order by name").fetchall():
            state = hooks_state(r["root"], store.home) if P(r["root"]).is_dir() else {"state": "gone", "file": None}
            roots = [x["last"] for x in c.execute("select cwd,last from seen").fetchall() if state["state"] == "ok" and same_project(x["cwd"], r["root"])]
            add("hooks", state["state"] == "ok", root=r["root"], name=r["name"], last=max(roots, default=None), **state)
    log = store.home / "hook-errors.log"
    recent = []
    with contextlib.suppress(OSError, ValueError):
        recent = [x for x in map(json.loads, log.read_text().splitlines()[-50:]) if x["ts"] > store.clock() - 86400]
    add("hook-errors", not recent, count=len(recent), last=recent[-1] if recent else None)
    return out


def purge(store, days=30):
    """Delete copied review material and run logs older than `days`. Records of what happened stay."""
    limit, count, size = store.clock() - days * 86400, 0, 0
    with store.tx(False) as c: busy = {r["id"] for r in c.execute("select id from actions where status in ('claimed','dispatching')")}
    for base in ("review-inbox", "runs"):
        for folder in (store.home / base).glob("*"):
            if core.is_link(folder) or not folder.is_dir() or folder.name in busy or not re.fullmatch(r"[0-9a-f]{32}", folder.name): continue
            if folder.stat().st_mtime >= limit: continue
            size += sum(f.stat().st_size for f in folder.rglob("*") if f.is_file() and not f.is_symlink())
            shutil.rmtree(folder)
            count += 1
    return {"folders": count, "bytes": size}


def forget_session(store, session):
    """Drop a session's records together with its review material."""
    for action in store.forget(session):
        for base in ("review-inbox", "runs"):
            folder = store.home / base / action
            if folder.is_dir() and not core.is_link(folder): shutil.rmtree(folder)
    return {"session": session}
