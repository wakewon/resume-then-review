"""Command line, and the JSON interface the VS Code extension uses. Standard library only."""
from __future__ import annotations
import argparse, json, os, pathlib, signal, sqlite3, sys, time, uuid
import watch_core as core
import watch_run as run
import watch_setup as setup
from watch_core import Problem

P = pathlib.Path
DEFAULT_HOME = P(os.environ.get("XDG_STATE_HOME") or "~/.local/state") / "session-watch"


def emit(value):
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False))
    sys.stdout.flush()


def graceful():
    """The first Ctrl-C or termination ends our own clients cleanly and records it; a second Ctrl-C is immediate."""
    def handler(number, frame):
        run.STOP.set()
        signal.signal(signal.SIGINT, signal.default_int_handler)
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        if hasattr(signal, name): signal.signal(getattr(signal, name), handler)


# ---------------------------------------------------------------- JSON interface

def enroll(store, root, goals, session=None, rules=None, options=None, expected_cwd=None):
    """Track goals for a chosen session, or reserve an id for a new managed one."""
    if goals == [] and (rules or {}).get("review") == "none":
        return track_limits(store, root, session, rules, options, expected_cwd)
    row = (run.agents() or {}).get(session, {}) if session else {}
    if row.get("duplicate"): raise Problem("busy", "several clients have this session open")
    return store.enroll(session or str(uuid.uuid4()), root, goals, rules, options, active=row.get("status") == "busy",
                        cwd=row.get("cwd"), expected_cwd=expected_cwd)


def track_limits(store, root, session, rules, options, expected_cwd=None, *, last_active=None, notice=None):
    """Use the same quota-only registration for the CLI and the setup page."""
    options = dict(options or {}, announce=False, wrapup=False)
    rules = {"review": "none", "monitor": rules.get("monitor", False), "hours": rules.get("hours", 168)}
    if session is None:
        return store.enroll(str(uuid.uuid4()), root, [core.LIMIT_GOAL], rules, options)
    live = run.agents()
    if live is None: raise Problem("no-list", "check the official session list first")
    row = live.get(core.sid(session))
    if row and (row["duplicate"] or not setup.same_project(row["cwd"], P(root).expanduser().resolve())):
        raise Problem("other-project", "session is open in another project")
    if notice and not last_active: raise Problem("bad-time", "include the time of the official notice")
    existing = {"open": bool(row), "at": core.timestamp(last_active) if last_active else store.clock(), "notice": notice}
    if row and row.get("name"): options.setdefault("title", row["name"][:200])
    return store.enroll(session, root, [core.LIMIT_GOAL], rules, options,
                        active=bool(row and (row["status"] != "idle" or row["waitingFor"])), existing=existing,
                        cwd=row and row["cwd"], expected_cwd=expected_cwd)


def judge_save(store, config=None):
    if config is not None:
        import judge_gateway as gateway
        gateway.configure(**config)
    store.put("judge", config)
    return config


def judge_check(store, config=None):
    """One fictional example; no project data."""
    import judge_gateway as gateway
    made = gateway.configure(**(config or store.meta("judge") or {"model": None}))
    return {"provider": made.provider, "fixture": True, "label": gateway.classify(made, gateway.SMOKE)}


def checkpoint_check(store, config):
    """Exercise only the classifier, without enrolling a session or writing an incident."""
    import judge_gateway as gateway
    if not config or config != store.meta("judge"):
        raise Problem("judge-missing", "gateway changed before the checkpoint test")
    text = "当前用量快到上限，我先停在这里。已完成三份虚构样表中的两份。剩余任务：额度重置后，按相同规则核对第三份并汇总结果。"
    score = gateway.checkpoint(gateway.configure(**config), core.checkpoint_excerpt(text))
    return {"fixture": True, "score": score}


def usage_now(store):
    usage = store.meta("usage") or {}
    if store.clock() < (usage.get("tried") or 0) + 30: raise Problem("too-soon", "the last reading is less than 30 seconds old")
    if run.read_usage(store) is None: raise Problem(store.meta("usage").get("error") or "usage-failed", "cannot read plan usage")
    return store.meta("usage")


def with_hooks(store, view):
    """Adds each project's hook state; goals that nothing reports on are the user's first problem."""
    for x, place in zip(view["projects"], setup.hook_places(store, view["projects"], view["sessions"])):
        x |= {k: place[k] for k in ("hooks", "folders")}
        for f in (place, *place["folders"]):
            if f["needed"] and f["hooks"]["state"] != "ok":
                view["attention"].insert(0, {"code": "hooks", "session": None, "root": f["root"], "state": f["hooks"]["state"]} | ({} if f is place else {"project": x["root"]}))
    return view


def hooks_apply(store, root, expect, remove=False):
    done = setup.hooks_apply(root, store.home, remove, expect)
    setup.remember_folder(store, root, remove)
    return done


def show(store): return with_hooks(store, run.overview(store, run.agents()))
def look(store, me=None, label=None): return with_hooks(store, run.poll(store, me, label))


OPS = {
    "checkpoint-check": checkpoint_check, "assess-checkpoint": run.assess_checkpoint,
    "poll": look, "overview": show, "dispatch": run.dispatch, "sessions": setup.sessions, "leave": lambda st, me: st.leave(me),
    "enroll": enroll, "configure": lambda st, session, options: st.configure(session, **options),
    "rules": lambda st, session, goal, changes: st.rules(session, goal, **changes),
    "monitor": lambda st, session, goal, on: st.monitor(session, goal, on), "pause-all": lambda st: st.pause_all(), "unblock": lambda st, session: st.unblock(session),
    "disable": lambda st, session, goal=None: st.disable(session, goal), "forget": setup.forget_session,
    "confirm": lambda st, session, goal: st.confirm(session, goal), "accept": lambda st, session, goal: st.accept(session, goal),
    "retry": lambda st, session, goal, allow_flagged=False: st.retry(session, goal, allow_flagged),
    "closed": lambda st, session: st.mark_closed(session), "arm": lambda st, session, kind, time: st.arm(session, kind, core.timestamp(time)),
    "job": lambda st, session, name, start: st.job(session, name, start), "stop": lambda st, action: st.stop(action), "ack": lambda st, key: st.ack(key),
    "history": lambda st, session: st.history(session), "review": setup.review_detail,
    "goals": lambda st, root=None: st.goals(root), "goal-save": lambda st, root, spec, replace=False: st.save_goal(root, spec, replace),
    "goal-delete": lambda st, root, id: st.delete_goal(root, id), "goal-check": lambda st, root, spec: setup.check_goal(root, spec),
    "goal-load": lambda st, file: core.load_goal(file),
    "project-add": lambda st, root, name=None: st.add_project(root, name), "project-drop": lambda st, root: st.drop_project(root),
    "hooks-state": lambda st, root: setup.hooks_state(root, st.home), "hooks-plan": lambda st, root, remove=False: setup.hooks_plan(root, st.home, remove),
    "hooks-apply": hooks_apply,
    "picked": lambda st, code, root: [x for x in st.picked(code) if setup.same_project(x["cwd"], root)], "limits": lambda st, changes=None: st.limits(**(changes or {})), "usage": usage_now,
    "judge-save": judge_save, "judge-check": judge_check, "doctor": setup.doctor, "purge": setup.purge,
}


def rpc(home):
    """One request on stdin, one answer on stdout. Refusals carry a stable code that the extension words."""
    try:
        request = json.loads(sys.stdin.buffer.read(core.MAX_IN))
        args = request.get("args") or {} if isinstance(request, dict) else None
        op = OPS.get(str(request.get("op"))) if isinstance(args, dict) else None
        if op is None: raise Problem("bad-request", "unknown request")
        if request["op"] == "dispatch": graceful()
        try: answer = {"ok": True, "version": core.VERSION, "value": op(core.Store(home), **args)}
        except TypeError as ex: raise Problem("bad-request", f"request does not fit: {ex}"[:200]) from None
    except Problem as ex: answer = {"ok": False, "version": core.VERSION, "code": ex.code, "text": str(ex), "detail": ex.detail}
    except sqlite3.Error as ex: answer = {"ok": False, "version": core.VERSION, "code": "database", "text": type(ex).__name__, "detail": {}}
    except (OSError, ValueError, KeyError, RuntimeError) as ex:
        known = type(ex).__name__ == "GatewayError"
        answer = {"ok": False, "version": core.VERSION, "code": "gateway" if known else "internal", "text": str(ex)[:300] if known else type(ex).__name__, "detail": {}}
    emit(answer)
    return 0


# ---------------------------------------------------------------- readable status

def when(seconds, now):
    if not seconds: return "never"
    local = time.localtime(seconds)
    return time.strftime("%H:%M" if abs(seconds - now) < 43200 else "%a %d %b %H:%M", local)


def print_status(view, only=None):
    now, usage = view["now"], view["usage"]
    names = {"five_hour": "5-hour", "seven_day": "weekly"}
    parts = [f"{names.get(k, k)} {w['used']}%" + (f" (resets {when(w['resets_at'], now)})" if w["resets_at"] else "") for k, w in (usage["windows"] or {}).items()]
    print("usage    " + (" · ".join(parts) + f" · read {when(usage['at'], now)}" if parts else f"not read yet{': ' + usage['error'] if usage['error'] else ''}"))
    for x in view["sessions"]:
        if only not in (None, x["session"]): continue
        flags = [x["mode"], x["presence"]] + (["tracking off"] if not x["enabled"] else []) + (["run in progress"] if x["running"] else [])
        print(f"\n{x['session']}  {x['title'] or ''}\n  {x['cwd']}  [{', '.join(flags)}]")
        if x["needs"] == "permission review":
            run = next(r for r in x["runs"] if r["action"] == "resume")
            print("  pending  review denied permissions for " + ", ".join(run["denied"]))
        if x.get("checkpoint"): print("  checkpoint", x["checkpoint"])
        if x["incident"]: print(f"  limit    {x['incident']['text'] or x['incident']['kind'] or 'usage limit'} · resets {when(x['incident']['reset_at'], now)} · {x['resume']['text']}")
        for g in x["goals"]:
            state = "finished" if g["finished"] else g["gate"]["text"]
            last = g["reviewed"] and f" · last review {g['reviewed']['verdict'] or g['reviewed']['status']}"
            print(f"  goal     {g['id']}: {state}{last or ''}{'' if g['monitor'] or g['finished'] else ' (monitoring off)'}")
    if not view["sessions"]: print("no tracked sessions")
    for a in view["attention"]:
        if only in (None, a["session"]): print(f"\nneeds you: {a['code']} in {a['session'][:8] if a['session'] else a['root']}" + (f", goal {a['goal']}" if a.get("goal") else ""))


# ---------------------------------------------------------------- arguments

def parser():
    import judge_gateway as gateway
    p = argparse.ArgumentParser(prog="session-watch", description=f"{core.NAME}: continue Claude Code sessions after a usage limit resets, then hand finished goals to Codex for a read-only review.")
    p.add_argument("--home", type=P, default=DEFAULT_HOME, help="state directory (default: %(default)s)")
    p.add_argument("--version", action="version", version=core.VERSION)
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")
    def command(name, text, session=False, goal=False, optional=False):
        x = sub.add_parser(name, help=text, description=text)
        if session: x.add_argument("session", nargs="?" if optional else None)
        if goal: x.add_argument("--goal", help="goal id; needed when the session has several")
        return x
    x = command("status", "show sessions, goals and what each one waits for", True, optional=True)
    x.add_argument("--json", action="store_true")
    x = command("sessions", "list Claude Code sessions that can be tracked")
    x.add_argument("--workspace", type=P)
    x = command("track-limits", "track an existing local session without injecting goals or sending reviews", True)
    x.add_argument("--workspace", type=P, default=P.cwd())
    x.add_argument("--title")
    x.add_argument("--last-active", help="last confirmed activity as an ISO timestamp with time zone")
    x.add_argument("--limit-notice", help="only the latest, still unresolved official limit notice for this session")
    x.add_argument("--monitor", action="store_true", help="enable monitoring")
    x.add_argument("--mode", choices=core.MODES, default="observe", help="managed may start the official client and spend subscription quota")
    x.add_argument("--checkpoint-score", type=int, default=0, help="AI quota checkpoint threshold 1-100, 0 disables gateway assessment")
    x.add_argument("--when-open", choices=core.WHEN_OPEN, default="notify", help="idle appends to the original session. Do not use its panel concurrently: messages may be lost")
    x.add_argument("--permissions", choices=core.PERMISSIONS, default="readonly")
    x.add_argument("--all-external-jobs-tracked", action="store_true")
    x = command("enroll", "track goals for a session", True)
    x.add_argument("--workspace", type=P, default=P.cwd())
    x.add_argument("--goal", type=P, action="append", required=True, help="goal file; repeat for several goals")
    x.add_argument("--mode", choices=core.MODES, default="observe")
    x.add_argument("--permissions", choices=core.PERMISSIONS, default="readonly", help="what automatic continuations may do")
    x.add_argument("--checkpoint-score", type=int, default=0, help="AI quota checkpoint threshold 1-100, 0 disables gateway assessment")
    x.add_argument("--when-open", choices=core.WHEN_OPEN, default="notify", help="idle appends to the original session. Do not use its panel concurrently: messages may be lost")
    x.add_argument("--claude-model", help="model for managed runs, e.g. haiku")
    x.add_argument("--max-turns", type=int, default=30)
    x.add_argument("--review", choices=core.REVIEWS, default="cli")
    x.add_argument("--gui-thread")
    x.add_argument("--confirm-gui-review-readonly", action="store_true")
    x.add_argument("--idle-seconds", type=int, default=600)
    x.add_argument("--max-hours", type=float, default=168)
    x.add_argument("--all-external-jobs-tracked", action="store_true")
    x.add_argument("--require-close", action="store_true")
    x.add_argument("--no-announce", action="store_true", help="do not tell Claude about the goals through hook context")
    x.add_argument("--monitor", action="store_true", help="switch automatic steps on right away")
    command("hooks", "print the hook configuration").add_argument("--discover-workspace", type=P, help=argparse.SUPPRESS)
    for name, text in (("hooks-install", "add the hooks to a project"), ("hooks-remove", "remove the hooks from a project")):
        x = command(name, text)
        x.add_argument("--workspace", type=P, default=P.cwd())
        x.add_argument("--dry-run", action="store_true", help="only show what would change")
    command("picked", "sessions that sent a WATCH_PICK code").add_argument("code")
    x = command("arm-reset", "record a reset time shown by Claude Code", True)
    x.add_argument("--kind", choices=("5h", "weekly"), required=True)
    x.add_argument("--time", required=True, help="ISO time with time zone")
    x.add_argument("--from-official-display", action="store_true", required=True)
    for name in ("job-start", "job-done"): command(name, "register an external job" if name == "job-start" else "an external job ended", True).add_argument("name")
    command("events", "recorded events of a session", True)
    command("disable", "stop tracking a session or one goal", True, True)
    x = command("monitor", "switch automatic steps of a goal on or off", True, True)
    x.add_argument("switch", choices=("on", "off"))
    command("pause-all", "switch off every automatic step")
    command("confirm", "the last completion still stands after later activity", True, True)
    command("accept", "the user considers a goal finished", True, True)
    command("retry", "review the same completion once more", True, True)
    command("forget", "delete a session's records and review material", True)
    for name, text in (("tick", "do what may be done for a session right now"), ("watch", "keep doing so; without a session: every monitored goal")):
        x = command(name, text, True, optional=name == "watch")
        x.add_argument("--live", action="store_true", help="really start Claude Code or Codex; otherwise only show")
        gateway.add_args(x)
        if name == "watch": x.add_argument("--interval", type=int, default=30)
    gateway.add_args(command("judge-check", "send one fictional example to the pre-check gateway"))
    x = command("run-owned", "start or reopen a managed session in this terminal", True)
    x.add_argument("--new", action="store_true")
    x.add_argument("--headless", action="store_true")
    x.add_argument("--prompt")
    x.add_argument("--confirm-only-owner", action="store_true")
    x = command("unlock", "release a stale lease or action only after verifying its processes have exited", True)
    x.add_argument("token", help="exact running or action ID from status --json")
    x.add_argument("--confirm-exited", required=True, action="store_true")
    command("stop", "end a running step").add_argument("action")
    command("usage", "read plan usage from Claude Code now")
    command("limits", "show or change limits").add_argument("change", nargs="*", metavar="NAME=NUMBER")
    command("doctor", "check clients, sign-in, hooks and isolation")
    command("mod-install", "install the local Claude Code Mod for opted-in idle sessions")
    command("purge", "delete old review material").add_argument("--days", type=int, default=30)
    command("new-id", "a fresh session id")
    command("rpc", "JSON interface for the VS Code extension")
    x = command("dispatch", "one automatic step, used by the VS Code extension", True, True)
    x.add_argument("--action", choices=("resume", "review"), required=True)
    return p


def main(argv=None):
    args = argv or sys.argv[1:]
    if len(args) == 6 and args[0] == "--home" and args[2] == "mod":
        import watch_mod
        emit(watch_mod.receive(core.Store(args[1]), *args[3:]))
        return 0
    if (argv or sys.argv[1:])[2:3] == ["rpc"]: return rpc((argv or sys.argv[1:])[1])      # skips building the full parser
    a = parser().parse_args(argv)
    if a.cmd == "new-id": print(uuid.uuid4()); return 0
    if a.cmd == "hooks": emit(setup.make_hooks(a.home)); return 0
    if a.cmd == "rpc": return rpc(a.home)
    judge = None
    if a.cmd in ("tick", "watch", "judge-check"):
        import judge_gateway as gateway
        judge = gateway.from_args(a, required=a.cmd == "judge-check")
        if a.cmd == "judge-check":
            emit({"provider": judge.provider, "fixture": True, "label": gateway.classify(judge, gateway.SMOKE)})
            return 0
    st = core.Store(a.home)
    if a.cmd == "mod-install":
        import watch_mod
        emit(watch_mod.install(st))
        return 0
    if a.cmd in ("tick", "watch", "dispatch") or (a.cmd == "run-owned" and a.headless): graceful()
    if a.cmd == "status":
        view = show(st)
        if a.session and core.sid(a.session) not in {x["session"] for x in view["sessions"]}: raise Problem("untracked", "session is not enrolled")
        emit(view) if a.json else print_status(view, a.session)
    elif a.cmd == "sessions":
        for x in setup.sessions(st, a.workspace and a.workspace.resolve())["sessions"]:
            print(f"{x['session']}  {x['status'] or 'closed':8}  {'tracked' if x['tracked'] else '':8} {x['title'] or ''}  {x['cwd'] or ''}")
    elif a.cmd == "track-limits":
        options = dict(mode=a.mode, checkpoint_score=a.checkpoint_score, permissions=a.permissions,
                       external=a.all_external_jobs_tracked, when_open=a.when_open)
        if a.title: options["title"] = a.title
        emit(track_limits(st, a.workspace, a.session, {"monitor": a.monitor}, options,
                          last_active=a.last_active, notice=a.limit_notice))
    elif a.cmd == "enroll":
        if a.review == "gui-queue" and not a.confirm_gui_review_readonly: raise Problem("bad-rule", "configure the dedicated GUI reviewer as read-only, then explicitly confirm")
        emit(enroll(st, a.workspace, [core.load_goal(g) for g in a.goal], a.session,
                       dict(review=a.review, gui_thread=a.gui_thread, idle=a.idle_seconds, hours=a.max_hours, require_close=a.require_close, monitor=a.monitor),
                       dict(mode=a.mode, checkpoint_score=a.checkpoint_score, permissions=a.permissions, when_open=a.when_open, model=a.claude_model, max_turns=a.max_turns,
                            external=a.all_external_jobs_tracked, announce=not a.no_announce)))
    elif a.cmd in ("hooks-install", "hooks-remove"):
        plan = setup.hooks_plan(a.workspace, st.home, a.cmd == "hooks-remove")
        if a.dry_run: emit(plan)
        else:
            done = setup.hooks_apply(a.workspace, st.home, a.cmd == "hooks-remove", plan["expect"])
            if a.cmd == "hooks-install" and not setup.covered(st, a.workspace): st.add_project(a.workspace)
            setup.remember_folder(st, a.workspace, a.cmd == "hooks-remove")
            emit(done)
    elif a.cmd == "picked": emit(st.picked(a.code))
    elif a.cmd == "arm-reset": emit(st.arm(a.session, a.kind, core.timestamp(a.time)))
    elif a.cmd in ("job-start", "job-done"): emit(st.job(a.session, a.name, a.cmd == "job-start"))
    elif a.cmd == "events": emit(st.history(a.session))
    elif a.cmd == "disable": emit(st.disable(a.session, a.goal))
    elif a.cmd == "monitor": emit(st.monitor(a.session, a.goal, a.switch == "on"))
    elif a.cmd == "pause-all": emit(st.pause_all())
    elif a.cmd == "confirm": emit(st.confirm(a.session, a.goal))
    elif a.cmd == "accept": emit(st.accept(a.session, a.goal))
    elif a.cmd == "retry": emit(st.retry(a.session, a.goal))
    elif a.cmd == "forget": emit(setup.forget_session(st, a.session))
    elif a.cmd == "unlock": emit(st.unlock(a.session, a.token))
    elif a.cmd == "stop": emit(st.stop(a.action))
    elif a.cmd == "usage": emit(usage_now(st))
    elif a.cmd == "limits":
        try: emit(st.limits(**{k: int(v) for k, v in (x.split("=", 1) for x in a.change)}))
        except ValueError as ex: raise ex if isinstance(ex, Problem) else Problem("bad-limit", "use NAME=NUMBER") from None
    elif a.cmd == "doctor": emit(setup.doctor(st))
    elif a.cmd == "purge": emit(setup.purge(st, a.days))
    elif a.cmd == "run-owned": return run.run_owned(st, a.session, a.new, a.prompt, a.confirm_only_owner, a.headless)
    elif a.cmd == "dispatch": emit(run.dispatch(st, a.session, a.action, a.goal, automatic=True))
    elif a.cmd == "tick": emit(run.tick(st, a.session, a.live, judge))
    elif a.cmd == "watch":
        if a.interval < 10: raise Problem("bad-option", "watch interval must be at least 10 seconds")
        run.watch(st, a.session and core.sid(a.session), a.live, a.interval, judge, emit)
    return 0


def entry():
    try: return main()
    except KeyboardInterrupt: return 130
    except (Problem, sqlite3.Error, OSError, RuntimeError, ValueError) as ex:
        print(f"session-watch: {ex}", file=sys.stderr)
        return 2
