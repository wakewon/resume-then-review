"""Processes, hooks, packets and command line, with stand-ins for the official clients. Nothing here reaches a network."""
import contextlib, datetime as dt, json, os, pathlib, shlex, signal, subprocess, sys, tempfile, threading, time, unittest, uuid
from unittest import mock
import watch_cli as cli, watch_core as w, watch_run as run, watch_setup as setup
from test_watch import A, B, Base, goal

P = pathlib.Path
HERE = P(__file__).resolve().parent
CLAUDE = r'''
import json, os, subprocess, sys, time
here = os.path.dirname(os.path.abspath(__file__)); conf = json.load(open(here + "/claude.json")); argv = sys.argv[1:]
def note(**x): open(here + "/claude.log", "a").write(json.dumps(x) + "\n")
if argv == ["--version"]: print(conf.get("version", "2.1.355") + " (Claude Code)"); sys.exit()
if argv[:2] == ["auth", "status"]: print(json.dumps({"loggedIn": conf.get("login", True), "email": "someone", "subscriptionType": conf.get("plan", "max")})); sys.exit()
if argv[:1] == ["agents"]: time.sleep(conf.get("agents_delay", 0)); print(json.dumps(conf.get("agents", []))); sys.exit(conf.get("agents_rc", 0))
text = sys.stdin.read()
note(argv=argv, text=text, cwd=os.getcwd(), env={k: v for k, v in os.environ.items() if k.startswith(("WATCH_", "CLAUDE", "ANTHROPIC", "OPENAI", "VSCODE"))})
if text.strip() == "/usage":
    time.sleep(conf.get("usage_delay", 0)); print(json.dumps({"type": "result", "is_error": False, "num_turns": 0, "result": ""} | conf.get("usage", {}))); sys.exit()
s = argv[argv.index("--session-id") + 1] if "--session-id" in argv else argv[argv.index("--resume") + 1]
def say(**x): print(json.dumps({"session_id": s} | x), flush=True)
def hook(event, **x): subprocess.run([sys.executable, conf["tool"], "--home", conf["home"], "hook"], input=json.dumps({"session_id": s, "cwd": os.getcwd(), "hook_event_name": event} | x), text=True)
hook("SessionStart", source="fork" if "--fork-session" in argv else "resume"); hook("UserPromptSubmit", prompt=text)
say(type="system", subtype="init")
for step in conf.get("steps", []):
    if "raw" in step: sys.stdout.write(step["raw"]); sys.stdout.flush()
    elif "sleep" in step: time.sleep(step["sleep"])
    elif "child" in step:
        kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]); note(kid=kid.pid)
    elif "file" in step: open(step["file"], "w").write(step["data"])
    elif "hook" in step: hook(step["hook"], **step["fields"])
    else: say(**step)
hook("SessionEnd", reason="other"); sys.exit(conf.get("rc", 0))
'''
CODEX = r'''
import json, os, sys, time
here = os.path.dirname(os.path.abspath(__file__)); conf = json.load(open(here + "/codex.json")); argv = sys.argv[1:]
if argv == ["--version"]: print("codex-cli 0.179.0"); sys.exit()
if argv[:2] == ["login", "status"]: sys.exit(0 if conf.get("login", True) else 1)
if argv[:2] == ["features", "list"]: print("apps  stable  true\nhooks  stable  true\nshell_tool  stable  true"); sys.exit()
if argv[:1] == ["sandbox"]:
    if os.name == "nt" and 'windows.sandbox="mxc"' not in argv: sys.exit("this back end cannot confine reads")
    if "del" in argv:
        if conf.get("deletes"): os.unlink(argv[-1])
        sys.exit(0)
    sys.exit(0 if argv[-1].endswith("request.json") or conf.get("leaky") else 1)
if argv[:1] == ["queue"]: open(here + "/codex.log", "a").write(json.dumps({"argv": argv}) + "\n"); sys.exit(conf.get("rc", 0))
text = sys.stdin.read()
open(here + "/codex.log", "a").write(json.dumps({"argv": argv, "text": text, "cwd": os.getcwd(), "files": sorted(os.listdir("evidence")), "request": json.load(open("request.json", encoding="utf-8"))}) + "\n")
print(json.dumps({"type": "thread.started", "thread_id": "00000000-0000-4000-8000-0000000000aa"}), flush=True)
time.sleep(conf.get("delay", 0))
for x in conf.get("events", [{"type": "turn.completed"}]): print(json.dumps(x), flush=True)
if conf.get("verdict"): open(argv[argv.index("--output-last-message") + 1], "w").write(json.dumps(conf["verdict"]))
sys.exit(conf.get("rc", 0))
'''
USAGE = """You are currently using your subscription to power your Claude Code usage

Current session: 34% used · 2h 49m of 5h · resets Dec 23 at 12:20am (Asia/Kuala_Lumpur)
Current week (all models): 62% used · day 5 of 7 · resets Dec 25 at 1am (Asia/Kuala_Lumpur)
Current week (Fable): 0% used

What's contributing to your usage?
  87%  Start fresh when you switch tasks"""
OK = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "result": "Next step done."}


def verdict(kind, *findings):
    return {"verdict": kind, "summary": "概要", "findings": list(findings), "checked": ["proof.txt"], "uncertainties": [], "next_step": ""}


def fixtures(folder):
    """Only test processes see this prelude. Use the same scripts on Windows without .cmd or a shell."""
    for name, code in (("claude", CLAUDE), ("codex", CODEX)):
        (folder / name).write_text(f"#!{sys.executable}\n{code}", encoding="utf-8")
        (folder / name).chmod(0o755)
    return f"""
import subprocess, sys
_bin = {str(folder)!r}
def locate(name):
    return str(P(_bin) / name)
_popen = subprocess.Popen
def _fixture_popen(args, *a, **kw):
    if args[0] in (locate("claude"), locate("codex")):
        args = [sys.executable, "-X", "utf8", *args]
    return _popen(args, *a, **kw)
subprocess.Popen = _fixture_popen
"""


class Clients(Base):
    """Stand-in `claude` and `codex` first on PATH, configured through JSON files."""
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        prelude = fixtures(self.bin)
        self.entry = HERE / "watch.py"
        if os.name == "nt":
            self.entry = self.tmp / "watch.py"
            self.entry.write_text(f"import sys; sys.path.insert(0, {str(HERE)!r})\nimport watch_run as r, watch_cli\n"
                                  f"exec({prelude!r}, vars(r))\nsys.exit(watch_cli.entry())\n", encoding="utf-8")
            ns = {"P": P}
            self.addCleanup(setattr, subprocess, "Popen", subprocess.Popen)
            exec(prelude, ns)
            patch = mock.patch.object(run, "locate", ns["locate"])
            patch.start()
            self.addCleanup(patch.stop)
        self.claude(usage={"result": self.usage_text(3, 40)})
        self.codex(verdict=verdict("complete"))
        for p in (mock.patch.dict(os.environ, {"PATH": str(self.bin) + os.pathsep + (os.environ["PATH"] if os.name == "nt" else "/usr/bin:/bin")}), mock.patch.object(run, "STOP", threading.Event())):
            p.start()
            self.addCleanup(p.stop)

    def usage_text(self, five, week):
        when = lambda s: dt.datetime.fromtimestamp(self.now + s).strftime("%b %d at %I:%M%p").lower().replace("dec", "Dec")
        return f"Current session: {five}% used · 1h of 5h · resets {when(7200)}\nCurrent week (all models): {week}% used · day 2 of 7 · resets {when(86400 * 2)}\n"

    def claude(self, **conf): (self.bin / "claude.json").write_text(json.dumps({"tool": str(HERE / "watch.py"), "home": str(self.store.home)} | conf))
    def codex(self, **conf): (self.bin / "codex.json").write_text(json.dumps(conf))
    def calls(self, name="claude"):
        log = self.bin / f"{name}.log"
        return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

    def catch_up(self):
        """The stand-ins' hooks run on real time. On a busy computer a run can take longer than the allowed clock difference."""
        self.now = max(self.now, time.time())

    def limited(self, s=A, **options):
        """A managed session that stopped at a limit whose reset lies just behind. Uses the real clock: hooks run in their own process."""
        self.now = time.time()
        self.enroll(s, mode="managed", **options)
        self.limit(s)
        if options.get("when_open") != "fork": self.hook("SessionEnd", s, reason="other")
        reset = self.now - w.NATIVE_FIRST - 5
        self.store.update(s, "test", lambda d, t: (d["incident"].update(reset_at=reset, seen=reset - 60), None)[1])

    def finished(self, **kw):
        self.enroll(**kw)
        self.stop(goal())
        self.now += 601

    def record(self, action="review"):
        with self.store.tx(False) as c: row = c.execute("select status,body from actions where action=? order by ts desc", (action,)).fetchone()
        return (row["status"], json.loads(row["body"])) if row else (None, {})


class Resume(Clients):
    def test_denied_calls_require_attention_despite_successful_exit_and_marker(self):
        self.limited()
        self.reading()
        self.store.clock = time.time
        self.claude(steps=[{"hook": "Stop", "fields": {"last_assistant_message": "Done\n" + w.marker(goal()),
                    "stop_hook_active": False, "background_tasks": [], "session_crons": []}},
                    OK | {"permission_denials": [{"tool_name": "Read"}, {"tool_name": "Bash"}, {"tool_name": "Read"}]}])
        result = run.dispatch(self.store, A, "resume")
        self.assertEqual((result["status"], result["reason"], result["denied"]), ("partial", "permission-denied", ["Bash", "Read"]))
        self.assertTrue(self.g()["candidate"]["suspended"])
        self.assertFalse(self.g()["completed"])
        self.assertEqual(run.overview(self.store)["ready"], [])
        self.assertEqual(run.overview(self.store)["sessions"][0]["needs"], "permission review")
        # A previously recorded process exit can be successful while action is still needed.
        with self.store.tx() as db: db.execute("update actions set status='recovered' where action='resume'")
        self.store.update(A, "fixture", lambda d, t: d.update(phase="idle", host="open"))
        self.assertEqual(run.overview(self.store)["attention"][0]["needs"], "permission review")
        self.hook("UserPromptSubmit", prompt="I'll handle that")
        self.assertIsNone(run.overview(self.store)["sessions"][0]["needs"])

    def test_successful_client_exit_with_a_quota_checkpoint_is_partial(self):
        self.limited()
        self.reading()
        msg = "本次用量已到上限，我先停在这里。"
        self.claude(steps=[{"hook": "Stop", "fields": {"last_assistant_message": msg, "stop_hook_active": False,
                                                      "background_tasks": [], "session_crons": []}}, OK | {"result": msg}])
        result = run.dispatch(self.store, A, "resume")
        self.assertEqual((result["status"], result["reason"]), ("partial", "limited"))
        self.catch_up()
        self.assertEqual((self.why(), self.why("resume")), ("quota", "no-reset"))
        self.assertEqual(run.overview(self.store)["attention"][0]["code"], "reported-limit")
        self.assertFalse(self.g()["completed"])

    def test_suspected_checkpoint_remains_unconfirmed_after_successful_process(self):
        self.limited()
        self.reading()
        msg = "当前用量快到上限，我先停在这里。下一步是核对文件。"
        self.claude(steps=[{"hook": "Stop", "fields": {"last_assistant_message": msg, "stop_hook_active": False,
                                                      "background_tasks": [], "session_crons": []}}, OK | {"result": msg}])
        result = run.dispatch(self.store, A, "resume")
        self.assertEqual((result["status"], result["reason"]), ("partial", "suspected-checkpoint"))
        self.assertEqual(run.overview(self.store)["attention"][0]["code"], "suspected-checkpoint")
        events = [x["detail"] for x in self.store.history(A) if x["event"] == "Stop"]
        self.assertTrue(events[-1]["watcher"])
        self.assertNotIn(msg, str(events))

    def test_success(self):
        self.limited(permissions="edit")
        self.claude(usage={"result": self.usage_text(3, 40)}, steps=[{"file": "proof.txt", "data": "rows=1\n"},
                    {"hook": "Stop", "fields": {"last_assistant_message": "Done\n" + w.marker(goal()), "stop_hook_active": False, "background_tasks": [], "session_crons": []}}, OK])
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k", "CLAUDE_CODE_USE_BEDROCK": "1", "WATCH_GATEWAY_API_KEY": "g", "CLAUDECODE": "1", "VSCODE_PID": "1"}):
            result = run.dispatch(self.store, A, "resume")
        self.assertEqual((result["status"], result["turns"]), ("recovered", 2))
        usage, call = self.calls()
        self.assertEqual(usage["text"], "/usage")
        argv = call["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], A)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "acceptEdits")
        self.assertEqual(argv[argv.index("--permission-prompts") + 1], "none")
        self.assertFalse([x for x in argv if "dangerously" in x or "bypass" in x or "usage limit" in x])
        self.assertIn("usage limit that stopped this session has reset", call["text"])
        self.assertEqual({k for k in call["env"] if not k.startswith("CLAUDE_CODE_RETRY_WATCHDOG")}, {"WATCH_OWNER"})
        self.assertEqual(call["env"]["CLAUDE_CODE_RETRY_WATCHDOG_MAX_USAGE_LIMIT_WAIT_MS"], str(6 * 3600_000))
        self.assertEqual(call["cwd"], str(self.root))
        d = self.d()
        self.assertEqual((d["lease"], d["host"], d["incident"], d["conflict"], self.g()["completed"]), (None, "closed", None, False, True))
        self.assertEqual(self.record("resume")[0], "recovered")
        self.catch_up()
        self.assertEqual(self.why("resume"), "goals-done")

    def test_permission_profiles(self):
        d = w.new_session("/x", 0)
        read = run.claude_args(d | {"permissions": "readonly"}, True)
        self.assertEqual(read[read.index("--tools") + 1], "Read,Glob,Grep")
        own = run.claude_args(d | {"permissions": "project", "model": "haiku"}, True)
        self.assertEqual((own[own.index("--permission-mode") + 1], "--tools" in own, "--strict-mcp-config" in own, own[:2]), ("default", False, False, ["--model", "haiku"]))
        self.assertEqual(run.claude_args(d, False), ["--permission-mode", "default"])

    def test_limited_again_waits_for_the_new_reset(self):
        self.limited()
        text = "You've hit your weekly limit · resets " + dt.datetime.fromtimestamp(self.now + 3 * 86400).strftime("%b %d at %I%p")
        for via_hook in (True, False):
            self.claude(usage={"result": self.usage_text(3, 40)}, rc=1, steps=([{"hook": "StopFailure", "fields": {"error": "rate_limit", "last_assistant_message": text}}] if via_hook else [])
                        + [OK | {"is_error": True, "result": text}])
            result = run.dispatch(self.store, A, "resume")
            self.catch_up()
            self.assertEqual((result["reason"], self.d()["incident"]["kind"], self.why("resume")), ("limited", "seven_day", "grace"))
            self.store.put("cooldown", None)
            self.store.limits(resume_gap_minutes=1)
            self.now = time.time() + 61
            self.store.update(A, "test", lambda d, t: (d["incident"].update(reset_at=t - 900, seen=t - 1000, confirmed=t), None)[1])
            self.reading(five=1, week=1)

    def test_paid_credits_need_permission(self):
        reset = int(time.time()) + 7200
        event = {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour", "resetsAt": reset, "isUsingOverage": True,
                 "unifiedWindows": {"five_hour": {"status": "rejected", "utilization": 1.02, "resetsAt": reset}, "seven_day": {"status": "allowed", "utilization": 0.4, "resetsAt": reset + 90000}}}}
        self.limited()
        self.claude(usage={"result": self.usage_text(3, 40)}, steps=[event, {"sleep": 20}, OK])
        began = time.monotonic()
        result = run.dispatch(self.store, A, "resume")
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual((result["status"], result["reason"]), ("partial", "paid"))
        inc = self.d()["incident"]
        self.catch_up()
        self.assertEqual((inc["kind"], inc["reset_at"], self.d()["lease"], self.why("resume")), ("five_hour", reset, None, "grace"))      # goes on after the next reset
        self.limited(B)
        self.store.put("cooldown", None)
        self.store.put("usage", None)
        self.store.limits(paid_usage=1, resume_gap_minutes=1)
        with self.store.tx() as c: c.execute("update actions set ts=ts-600")
        self.claude(usage={"result": self.usage_text(3, 40)}, steps=[event, OK])
        self.assertEqual(run.dispatch(self.store, B, "resume")["status"], "recovered")

    def test_ends_that_are_not_success(self):
        for conf, reason, status in (({"steps": [OK | {"num_turns": 0}]}, "no-turn", "failed"), ({"steps": [OK | {"subtype": "error_max_turns", "is_error": True, "num_turns": 30}], "rc": 1}, "max-turns", "partial"),
                                     ({"steps": []}, "client-failed", "failed"), ({"steps": [OK | {"is_error": True, "result": "Please run /login"}], "rc": 1}, "run-login", "partial")):
            with self.subTest(reason):
                s = str(uuid.uuid4())
                self.limited(s)
                self.store.limits(resume_gap_minutes=1, resume_per_day=24)
                self.claude(usage={"result": self.usage_text(3, 40)}, **conf)
                self.store.put("usage", None)
                with self.store.tx() as c: c.execute("update actions set ts=ts-600")
                result = run.dispatch(self.store, s, "resume")
                self.assertEqual((result.get("reason"), result.get("status")), (reason, status))
                self.assertIsNone(self.d(s)["lease"])

    def test_copy_of_an_open_session(self):
        self.limited(when_open="fork")
        listing = [{"sessionId": A, "status": "idle", "pid": 1, "kind": "interactive"}]
        self.claude(usage={"result": self.usage_text(3, 40)}, agents=listing, steps=[OK])
        self.assertEqual(run.dispatch(self.store, A, "resume")["status"], "recovered")
        argv = self.calls()[-1]["argv"]
        child = argv[argv.index("--session-id") + 1]
        self.assertIn("--fork-session", argv)
        self.assertEqual((self.d()["child"], self.d(child)["parent"], self.d(child)["host"]), (child, A, "closed"))
        shown = {x["session"]: (len(x["goals"]), [r["status"] for r in x["runs"]]) for x in run.overview(self.store, run.agents())["sessions"]}
        self.assertEqual(shown, {A: (0, []), child: (1, ["recovered"])})          # goals and the run are shown where the work goes on

    def test_usage_check_comes_first(self):
        self.limited()
        self.claude(usage={"result": self.usage_text(100, 40)})
        self.assertEqual(run.dispatch(self.store, A, "resume")["code"], "grace")
        self.assertGreater(self.d()["incident"]["reset_at"], self.now + 7000)
        self.assertEqual(run.dispatch(self.store, A, "resume")["code"], "grace")
        self.limited(B)
        self.assertEqual(self.why("resume", s=B), "used-up")
        self.store.put("usage", None)
        self.claude(usage={"is_error": True})
        self.assertEqual(run.dispatch(self.store, B, "resume")["code"], "unconfirmed")
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(run.dispatch(self.store, B, "resume")["code"], "unconfirmed")       # no immediate second reading
        self.assertEqual(len(self.calls()), 2)

    def test_preconditions_cost_no_attempt(self):
        self.limited()
        self.store.usage_reading({"five_hour": {"used": 1, "resets_at": self.now + 9999}})
        self.claude(version="2.1.200")
        self.assertEqual(run.dispatch(self.store, A, "resume")["code"], "old-claude")
        self.claude(login=False)
        self.assertEqual(run.dispatch(self.store, A, "resume")["code"], "login")
        self.claude(agents_rc=1, steps=[OK])
        self.assertEqual(self.record("resume"), (None, {}))
        self.assertEqual(run.dispatch(self.store, A, "resume")["status"], "recovered")

    def test_stop_request_ends_the_client_and_its_children(self):
        self.limited()
        self.claude(usage={"result": self.usage_text(3, 40)}, steps=[{"child": 1}, {"sleep": 60}])
        out = {}
        t = threading.Thread(target=lambda: out.update(run.dispatch(self.store, A, "resume")))
        t.start()
        for _ in range(100):
            if any("kid" in x for x in self.calls()): break
            time.sleep(.1)
        with self.store.tx(False) as c: action = c.execute("select id from actions where status='dispatching'").fetchone()["id"]
        self.assertEqual(self.d()["lease"], action)
        self.store.stop(action)
        t.join(15)
        self.assertEqual((out.get("status"), self.d()["lease"]), ("stopped", None))
        kid = next(x["kid"] for x in self.calls() if "kid" in x)
        time.sleep(.2)
        if os.name == "nt":
            self.assertFalse(w.alive(kid))
            return
        self.assertNotIn(subprocess.run(["ps", "-o", "stat=", "-p", str(kid)], capture_output=True, text=True).stdout.strip()[:1], tuple("SR"))

    def test_waiting_in_place_is_visible(self):
        self.limited()
        until = int(time.time()) + 3600
        self.claude(usage={"result": self.usage_text(3, 40)}, steps=[{"type": "system", "subtype": "api_retry", "usage_limit": {"resets_at": until, "rate_limit_type": "five_hour"}}, {"sleep": 1.5},
                    {"type": "assistant", "message": {}}, OK])
        t = threading.Thread(target=run.dispatch, args=(self.store, A, "resume"))
        t.start()
        seen = []
        while t.is_alive():
            seen.append(self.d()["waiting"])
            time.sleep(.05)
        self.assertIn({"until": until, "kind": "five_hour"}, seen)
        self.assertIsNone(self.d()["waiting"])

    def test_run_owned(self):
        self.enroll(mode="managed")
        with self.problem("bad-option"): run.run_owned(self.store, A, False, None)
        self.claude(steps=[OK])
        self.assertEqual(run.run_owned(self.store, A, True, "check it", headless=True), 0)
        self.assertEqual(self.calls()[-1]["text"], "check it")
        self.claude(agents=[{"sessionId": A, "status": "idle"}])
        with self.problem("open"): run.run_owned(self.store, A, False, "x", True, True)
        self.claude(agents_rc=1)
        with self.problem("no-list"): run.run_owned(self.store, A, False, "x", True, True)


class Stream(Clients):
    def go(self, code, seconds=20, **kw):
        got = []
        return run.stream([sys.executable, "-c", code], self.tmp, "in", got.append, seconds, **kw), got

    def test_odd_output(self):
        with mock.patch.object(w, "MAX_IN", 1000):
            (code, why), got = self.go("import sys; print('{\"a\":1}'); print('{broken'); print('x'*5000); print('[1]'); print('{\"in\":\"%s\"}' % sys.stdin.read()); sys.exit(3)")
        self.assertEqual((code, why, got), (3, None, [{"a": 1}, {"in": "in"}]))

    def test_time_limit_and_lingering_child(self):
        start = time.monotonic()
        self.assertEqual(self.go("import time; time.sleep(60)", 1)[0], (None, "time"))
        (code, why), got = self.go("import json,subprocess,sys; print(json.dumps({'kid': subprocess.Popen([sys.executable,'-c','import time; time.sleep(8)']).pid}), flush=True)")
        self.assertEqual((code, why, len(got)), (0, None, 1))
        self.assertLess(time.monotonic() - start, 15)
        self.assertTrue(w.alive(got[0]["kid"]))             # what a client leaves behind after its own regular end is not ours to stop
        while w.alive(got[0]["kid"]): time.sleep(.1)        # Windows cannot remove a folder that a process still uses

    def test_global_stop(self):
        run.STOP.set()
        self.assertEqual(self.go("import time; time.sleep(60)")[0], (None, "stopped"))

    def test_missing_program(self):
        with self.assertRaises(OSError): run.stream([str(self.tmp / "none")], self.tmp, "", print, 1)


class Usage(Clients):
    def test_simultaneous_reset_queries_share_one_reading(self):
        self.limited()
        self.claude(usage={"result": self.usage_text(1, 40)}, usage_delay=.3)
        d = self.d()
        threads = [threading.Thread(target=run.refresh_usage, args=(self.store, [d])) for _ in range(5)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual([x["text"] for x in self.calls()], ["/usage"])
        self.assertEqual(self.why("resume"), "ready")

    def test_auto_dispatch_with_no_list_stops_before_a_resume(self):
        self.limited()
        self.reading()
        for lists in ([None], [{}, None]):
            with mock.patch.object(run, "agents", side_effect=lists):
                result = run.dispatch(self.store, A, "resume", automatic=True)
                self.assertIn(result["code"], ("no-list", "changed"))
                self.assertEqual(self.calls(), [])
                self.assertEqual(self.record("resume"), (None, {}))

    def test_parse(self):
        now = dt.datetime(2026, 12, 22, 21, 30, tzinfo=dt.timezone(dt.timedelta(hours=8))).timestamp()
        got = run.parse_usage(USAGE, now)
        self.assertEqual({k: v["used"] for k, v in got.items()}, {"five_hour": 34, "seven_day": 62, "model:fable": 0})
        if w.has_zone_data(): self.assertEqual(got["five_hour"]["resets_at"], dt.datetime(2026, 12, 23, 0, 20, tzinfo=dt.timezone(dt.timedelta(hours=8))).timestamp())
        self.assertIsNone(got["model:fable"]["resets_at"])
        self.assertEqual(run.parse_usage("Current session: 99.7% used", now)["five_hour"]["used"], 99)
        for text in ("", None, "Usage is billed through your API key", "87% used"): self.assertEqual(run.parse_usage(text, now), {})

    def test_reading_needs_no_model_and_stops_if_it_does(self):
        self.assertEqual(run.read_usage(self.store)["seven_day"]["used"], 40)
        call = self.calls()[0]
        self.assertEqual((call["argv"][call["argv"].index("--tools") + 1], "--no-session-persistence" in call["argv"], call["cwd"]), ("", True, str(self.store.home / "probe")))
        self.claude(usage={"num_turns": 1, "result": "Let me explain usage"})
        self.assertIsNone(run.read_usage(self.store))
        usage = self.store.meta("usage")
        self.assertEqual((usage["error"], usage["windows"]["five_hour"]["used"], self.store.readable(usage)), ("usage-model-call", 3, False))
        d = w.new_session("/x", self.now) | {"incident": w.new_incident(self.now), "goals": {"g": w.new_goal(goal(), self.now)}}
        self.assertIsNone(run.usage_due(usage, w.LIMITS, [d], self.now + 7200))

    def test_when_to_read(self):
        t = self.now
        def due(usage=None, now=t, **change):
            d = w.new_session("/x", t) | {"goals": {"g": w.new_goal(goal(), t)}} | change
            return run.usage_due(usage or {}, w.LIMITS, [d], now)
        fresh = {"at": t, "tried": t, "windows": {"five_hour": {"used": 80, "resets_at": t + 9999}}, "log": []}
        self.assertIsNone(run.usage_due({}, w.LIMITS, [], t))
        self.assertEqual(due(incident=w.new_incident(t)), "limited")
        self.assertIsNone(due(incident=w.new_incident(t, reset_at=t + 600), now=t + 600))
        self.assertEqual(due(incident=w.new_incident(t, reset_at=t + 600), now=t + 600 + w.GRACE), "reset")
        self.assertIsNone(due(incident=w.new_incident(t, reset_at=t, confirmed=t), now=t + 600))
        self.assertIsNone(due(incident=w.new_incident(t, manual_attempt=True)))
        self.assertEqual(due(phase="idle", last=t), "stopped")
        self.assertIsNone(due(fresh, now=t + 100, phase="idle", last=t + 50))
        self.assertIsNone(due(fresh, now=t + 300, phase="active", last=t + 290))
        self.assertEqual(due(fresh, now=t + 400, phase="active", last=t + 390), "working")
        self.assertIsNone(due(fresh | {"windows": {}}, now=t + 400, phase="active", last=t + 390))
        self.assertIsNone(due(phase="active", last=t, wrapup=False))
        self.assertIsNone(due(phase="idle", last=t, enabled=False))
        self.assertIsNone(due({"tried": t, "failures": 4}, now=t + 1000, phase="active", last=t + 990))
        self.assertIsNone(due({"log": [t] * 60}, phase="active", last=t))


class Review(Clients):
    def test_gateway_changed_in_another_window(self):
        config = {"model": "example", "provider": "anthropic", "base": "https://one.example/v1", "auth": "bearer"}
        self.store.put("judge", config | {"base": "https://two.example/v1"})
        for binding in [json.dumps(config), "not json"]:
            with mock.patch.dict(os.environ, {"WATCH_GATEWAY_CONFIG": binding}), mock.patch("judge_gateway.classify") as classify:
                with self.problem("judge-missing"): run.prejudge(self.store, {})
                classify.assert_not_called()

    def test_goal_credentials_block_before_precheck(self):
        self.enroll(goals=[goal(title="sk-ant-" + "a1" * 20)], rules={"judge": True})
        self.stop(goal())
        self.now += 601
        with mock.patch.object(run, "prejudge") as judge:
            self.assertEqual(run.dispatch(self.store, A, "review", "toy")["reason"], "credential")
            judge.assert_not_called()

    def test_complete(self):
        self.finished()
        result = run.dispatch(self.store, A, "review", "toy")
        self.assertEqual((result["status"], result["verdict"], result["isolation"]), ("reviewed", "complete", "packet-only"))
        call = self.calls("codex")[0]
        argv = " ".join(call["argv"])
        for part in ("--ignore-user-config", "--ignore-rules", 'approval_policy="never"', 'web_search="disabled"', "packet_review", "--disable apps", "--disable hooks"): self.assertIn(part, argv)
        self.assertNotIn("image_generation", argv)
        self.assertEqual((call["files"], call["request"]["evidence_manifest"][0]["source"]), (["01-proof.txt"], "proof.txt"))
        packet = P(result["packet"])
        self.assertEqual(call["cwd"], str(packet))
        if os.name != "nt": self.assertEqual((call["cwd"], packet.stat().st_mode & 0o777, (packet / "request.json").stat().st_mode & 0o777), (str(packet), 0o700, 0o600))
        self.assertIn("已完成", (packet / "verdict.md").read_text())
        self.assertEqual(self.why(), "finished")
        detail = setup.review_detail(self.store, packet.name)
        self.assertEqual((detail["verdict"]["verdict"], detail["goal"], detail["link"]), ("complete", "toy", "codex://threads/00000000-0000-4000-8000-0000000000aa"))
        with self.problem("no-review"): setup.review_detail(self.store, "../../x")

    def test_rework_is_shown_and_not_repeated(self):
        self.finished()
        self.codex(verdict=verdict("rework", "proof.txt:1 是手写的"))
        run.dispatch(self.store, A, "review", "toy")
        self.assertEqual(run.dispatch(self.store, A, "review", "toy")["code"], "same")
        self.assertEqual([x["code"] for x in run.overview(self.store)["attention"]], ["verdict"])

    def test_failures(self):
        self.finished()
        self.codex(rc=1, events=[{"type": "turn.failed", "error": {"message": "stream disconnected"}}])
        self.assertEqual(run.dispatch(self.store, A, "review", "toy")["reason"], "codex-failed")
        self.assertEqual(self.why(), "again")
        self.now += 301
        self.codex(rc=1, events=[{"type": "error", "message": "You've hit your usage limit. Upgrade or try again at 6:00 PM."}])
        self.assertEqual(run.dispatch(self.store, A, "review", "toy")["reason"], "codex-limit")
        self.assertEqual(self.store.meta("codex_cooldown")["until"], dt.datetime(2026, 12, 22, 18).timestamp() + w.GRACE)
        self.now += 901
        self.assertEqual(self.why(), "cooldown")
        self.store.put("codex_cooldown", None)
        self.codex(verdict=verdict("complete") | {"verdict": "fine"})
        self.assertEqual(run.dispatch(self.store, A, "review", "toy")["reason"], "verdict")
        self.codex(login=False)
        self.store.retry(A, "toy")
        self.assertEqual(run.dispatch(self.store, A, "review", "toy"), w.gate("login", client="codex"))

    def test_isolation_must_be_proven(self):
        self.finished()
        self.codex(leaky=True, verdict=verdict("complete"))
        self.assertEqual(run.dispatch(self.store, A, "review", "toy")["reason"], "isolation")
        self.assertEqual(self.calls("codex"), [])
        self.store.limits(broad_read=1)
        self.store.retry(A, "toy")
        result = run.dispatch(self.store, A, "review", "toy")
        if os.name == "nt":              # its read-only commands can delete files, so there is no wide mode
            self.assertEqual((result["status"], result["reason"], self.calls("codex")), ("hold", "isolation", []))
            return
        self.assertEqual(result["isolation"], "read-only-sandbox")
        self.assertIn("--sandbox read-only", " ".join(self.calls("codex")[0]["argv"]))

    def test_credentials_are_held_back(self):
        (self.root / "extra.txt").write_text("key = sk-ant-" + "a1" * 20)
        self.enroll(goals=[goal(review_files=["extra.txt"])])
        self.stop(goal())
        self.now += 601
        result = run.dispatch(self.store, A, "review", "toy")
        self.assertEqual((result["status"], result["reason"], result["file"]), ("hold", "credential", "extra.txt"))
        self.assertEqual((self.calls("codex"), list((self.store.home / "review-inbox").glob("*"))), ([], []))
        self.assertEqual([x["code"] for x in run.overview(self.store)["attention"]], ["review-stopped"])
        self.store.retry(A, "toy", allow_flagged=True)
        self.assertEqual(run.dispatch(self.store, A, "review", "toy")["status"], "reviewed")

    def test_changed_evidence(self):
        self.finished()
        (self.root / "proof.txt").write_text("rows=1\nlater\n")
        self.assertEqual(run.dispatch(self.store, A, "review", "toy")["reason"], "changed")

    def test_pre_check_can_only_hold(self):
        import judge_gateway as gateway
        self.finished(rules={"judge": True})
        self.assertEqual(run.dispatch(self.store, A, "review", "toy")["reason"], "judge-missing")
        self.store.put("judge", {"model": "haiku", "base": "https://gateway.example/v1", "auth": "bearer"})
        for answer, reason in (("PARTIAL", "judge-veto"), (gateway.GatewayError("HTTP 500"), "judge-failed")):
            self.store.retry(A, "toy")
            with mock.patch.object(gateway, "classify", side_effect=[answer]): self.assertEqual(run.dispatch(self.store, A, "review", "toy")["reason"], reason)
        self.store.retry(A, "toy")
        with mock.patch.object(gateway, "classify", return_value="COMPLETE"): self.assertEqual(run.dispatch(self.store, A, "review", "toy")["status"], "reviewed")

    def test_handoffs(self):
        thread = str(uuid.uuid4())
        self.enroll(goals=[goal("one")], rules={"review": "gui"})
        self.enroll(goals=[goal("two")], rules={"review": "gui-queue", "gui_thread": thread})
        self.enroll(goals=[goal("three")], rules={"review": "dot"})
        self.stop(goal("one"), goal("two"), goal("three"))
        self.now += 601
        self.assertEqual([run.dispatch(self.store, A, "review", n)["status"] for n in ("one", "two", "three")], ["handoff_ready", "queued_unverified", "handoff_ready"])
        argv = self.calls("codex")[0]["argv"]
        self.assertEqual((argv[0], argv[argv.index("--thread") + 1]), ("queue", thread))
        self.assertTrue(run.codex_link("/a b/包").startswith("codex://threads/new?path=%2Fa%20b%2F%E5%8C%85&prompt="))
        waiting = lambda: [(a["goal"], a["how"]) for a in run.overview(self.store)["attention"] if a["code"] == "handoff"]
        self.assertEqual(waiting(), [("one", "gui"), ("three", "dot"), ("two", "gui-queue")])
        self.store.accept(A, "one")                   # these reviews report nothing back, so the user closes the goal
        self.assertEqual((waiting(), self.why(goal="one"), self.g("one")["monitor"]), ([("three", "dot"), ("two", "gui-queue")], "finished", False))
        with self.assertRaises(w.Problem): self.store.accept(A, "one")

    def test_activity_during_preparation(self):
        self.finished()
        real = run.prepare_packet
        def slow(store, q):
            made = real(store, q)
            self.hook("UserPromptSubmit", prompt="wait")
            return made
        with mock.patch.object(run, "prepare_packet", slow): self.assertEqual(run.dispatch(self.store, A, "review", "toy")["code"], "changed")
        self.assertEqual((self.why(), list((self.store.home / "review-inbox").glob("*"))), ("suspended", []))


class Loop(Clients):
    def test_preview_and_single_session_do_not_take_the_global_lease(self):
        self.finished()
        self.store.runner("window")
        run.poll(self.store)
        self.assertEqual(self.calls(), [])
        self.assertTrue(run.poll(self.store, "terminal", only=A)["mine"])
        self.assertEqual(self.store.meta("runner")["id"], "window")

    def test_poll_and_overview(self):
        self.finished()
        self.assertEqual(run.overview(self.store)["ready"], [{"session": A, "action": "review", "goal": "toy"}])
        self.claude(usage={"result": self.usage_text(3, 40)}, agents=[{"sessionId": A, "status": "idle", "name": "Parser", "cwd": str(self.root)}])
        view = run.poll(self.store, "one", "window")
        x = view["sessions"][0]
        self.assertEqual((x["title"], x["presence"], x["goals"][0]["marker"], view["mine"], view["listed"]), ("Parser", "idle", w.marker(goal()), True, True))
        self.assertEqual(view["usage"]["windows"]["five_hour"]["used"], 3)
        self.assertEqual(run.poll(self.store, "two")["ready"], [])
        self.assertNotIn("Done.", json.dumps(view))
        self.store.monitor(A, "toy", False)
        self.assertEqual(run.overview(self.store)["ready"], [])

    def test_a_finished_run_with_open_goals_needs_the_user(self):
        self.limited()
        self.claude(usage={"result": self.usage_text(3, 40)}, steps=[{"hook": "Stop", "fields": {"last_assistant_message": "Half done.", "stop_hook_active": False}}, OK])
        self.store.clock = time.time                  # the stand-in's hooks run in their own process, on real time
        self.assertEqual(run.dispatch(self.store, A, "resume")["status"], "recovered")
        needs = lambda: [a["code"] for a in run.overview(self.store)["attention"]]
        self.assertEqual(needs(), ["unfinished"])
        self.store.clock = lambda: self.now
        self.now = time.time() + 60
        self.hook("UserPromptSubmit", prompt="go on")
        self.stop(text="Still working on it.")
        self.assertEqual(needs(), [])

    def test_a_step_that_cannot_start_is_shown_and_tried_later(self):
        self.finished()
        self.codex(login=False)
        self.assertEqual(run.dispatch(self.store, A, "review", "toy")["code"], "login")
        view = run.overview(self.store)
        self.assertEqual((view["ready"], view["next_due"]), ([], self.now + w.TRY_AGAIN))
        self.assertEqual([(x["code"], x["why"], x["client"]) for x in view["attention"]], [("blocked", "login", "codex")])
        self.now += w.TRY_AGAIN
        self.assertEqual(len(run.overview(self.store)["ready"]), 1)
        self.codex(verdict=verdict("complete"))
        self.assertEqual(run.dispatch(self.store, A, "review", "toy")["verdict"], "complete")
        self.assertEqual(run.overview(self.store)["attention"], [])

    def test_another_window_takes_over(self):
        self.finished()
        self.assertTrue(run.poll(self.store, "one")["mine"])
        view = run.poll(self.store, "two")
        self.assertEqual((view["mine"], view["ready"], view["next_due"]), (False, [], self.now + w.RUNNER_TTL))
        self.now += w.RUNNER_TTL
        self.assertEqual(len(run.poll(self.store, "two")["ready"]), 1)

    def test_looking_does_not_write(self):
        """Windows are woken by changes of the database file, so a look that changes nothing must leave it alone."""
        self.finished()
        self.claude(usage={"result": self.usage_text(3, 40)}, agents=[{"sessionId": A, "status": "idle", "name": "Parser"}])
        run.poll(self.store, "one")
        before = self.store.db.read_bytes()
        self.now += 5
        run.poll(self.store, "one")
        run.poll(self.store, "two")
        self.assertEqual(self.store.db.read_bytes(), before)

    def test_next_due_is_the_recorded_reset(self):
        self.enroll()
        self.limit()
        view = run.overview(self.store)
        self.assertEqual(view["next_due"], dt.datetime(2026, 12, 22, 15, 45).timestamp() + w.GRACE)
        self.assertEqual(view["attention"], [])
        self.now = view["next_due"]
        self.assertEqual(run.overview(self.store)["attention"], [])
        self.reading()
        todo = run.overview(self.store)["attention"]
        self.assertEqual([(x["code"], x["why"]) for x in todo], [("continue", "observe")])

    def test_open_session_gets_ten_minutes_for_native_resume(self):
        self.enroll(mode="managed")
        self.limit()
        live = {A: {"status": "idle"}}
        reset = self.d()["incident"]["reset_at"]
        self.now = reset + w.GRACE
        self.reading()
        view = run.overview(self.store, live)
        self.assertEqual((view["attention"], view["next_due"]), ([], reset + w.NATIVE_FIRST))
        self.now = view["next_due"]
        self.assertEqual(run.overview(self.store, live)["attention"][0]["why"], "open")
        self.store.reap({A: {"status": "busy"}})
        self.assertEqual(run.overview(self.store, live)["attention"], [])
        self.assertEqual(self.d()["recovery"]["status"], "activity-observed")
        self.assertFalse(self.d()["incident"]["progress"])
        self.assertEqual(self.why("resume", agents=live), "native")

    def test_native_waiting_asks_for_enter_after_long_sleep(self):
        self.enroll(mode="managed")
        self.limit()
        self.now = self.d()["incident"]["reset_at"] + 3600
        self.hook("Notification", notification_type="quota_auto_resume_stale")
        self.assertEqual(run.overview(self.store)["attention"][0]["code"], "native-waiting")

    def test_terminal_loop(self):
        self.finished(rules={"monitor": False})
        said = []
        with mock.patch.object(run, "rest", lambda seconds: time.sleep(.2)): run.watch(self.store, A, True, 10, tell=said.append)
        self.assertEqual([x["result"]["verdict"] for x in said if "result" in x], ["complete"])
        self.assertIsNone(self.store.meta("runner"))
        with self.problem("untracked"): run.watch(self.store, B, tell=said.append)

    def test_dry_tick(self):
        self.finished()
        self.assertEqual({k: v["code"] for k, v in run.tick(self.store, A).items()}, {"resume": "observe", "review:toy": "ready"})
        self.assertEqual(self.record(), (None, {}))


class Hooks(Clients):
    def test_windows_commands_are_identifiable_and_keep_quotes(self):
        command = r"& 'C:\Program Files\python.exe' '-E' '-s' 'C:\Users\测试\watch.py' '--home' 'C:\O''Brien\state' 'hook' 2>$null; exit 0"
        self.assertTrue(setup.OURS.search(command))
        self.assertEqual(setup.command_home(command), r"C:\O'Brien\state")
        self.assertFalse(setup.OURS.search(command.replace("watch.py", "unrelated-watch.py")))

    def test_hook_preview_is_bound_to_file_and_operation(self):
        other = self.tmp / "other"
        other.mkdir()
        plan = setup.hooks_plan(self.root, self.store.home)
        with self.problem("settings-changed"): setup.hooks_apply(other, self.store.home, expect=plan["expect"])
        with self.problem("settings-changed"): setup.hooks_apply(self.root, self.store.home, remove=True, expect=plan["expect"])
        self.assertFalse((other / setup.SETTINGS).exists())

    def git(self, folder, *args): subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], check=True, capture_output=True)

    def repo(self):
        self.git(self.root, "init", "-q")
        # Test the repository's own exclude handling even when the developer's
        # global ignore file already covers .claude/settings.local.json.
        nothing = self.tmp / "no-excludes"               # Git for Windows does not accept the null device here
        nothing.write_text("")
        self.git(self.root, "config", "--local", "core.excludesFile", str(nothing))
        self.git(self.root, "add", "proof.txt")
        self.git(self.root, "commit", "-qm", "x")
        (self.root / "sub" / "deep").mkdir(parents=True)

    def test_an_old_client_would_warn_about_unknown_events(self):
        self.claude(version="2.1.334")
        with self.assertRaises(w.Problem) as caught: setup.hooks_apply(self.root, self.store.home)
        self.assertEqual((caught.exception.code, (self.root / setup.SETTINGS).exists()), ("old-claude", False))
        (self.bin / "claude").unlink()                         # only the editor's own copy: nothing to compare with
        with mock.patch.dict(run.PLACES, {"claude": ()}): setup.hooks_apply(self.root, self.store.home)
        self.claude(version="2.1.334")
        setup.hooks_apply(self.root, self.store.home, remove=True)            # removing always works

    def test_where_settings_live(self):
        self.assertEqual(setup.settings_root(self.root), self.root)
        self.repo()
        tree = self.tmp / "tree"
        self.git(self.root, "worktree", "add", "-q", str(tree))
        for folder in (self.root / "sub/deep", tree):
            self.assertEqual(setup.project_root(folder), self.root)
            # Claude Code for Windows reads the local settings of the start folder only.
            self.assertEqual(setup.settings_root(folder), folder if os.name == "nt" else self.root)
        module = self.root / "module"
        module.mkdir()
        (self.root / ".git/modules/module").mkdir(parents=True)
        (module / ".git").write_text("gitdir: ../.git/modules/module\n")
        self.assertEqual((setup.settings_root(module), setup.project_root(module)), (module, module))
        with mock.patch.object(P, "home", return_value=self.root): self.assertEqual(setup.project_root(self.root / "sub"), self.root / "sub")

    def test_install_keeps_everything_else(self):
        self.repo()
        file = self.root / ".claude/settings.local.json"
        file.parent.mkdir()
        old = {"permissions": {"allow": ["Bash(ls)"]}, "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]},
               {"hooks": [{"type": "command", "command": "/py '/old/watch.py' --home /old/state hook --discover-workspace /x"}]}], "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "check"}]}]}}
        file.write_text(json.dumps(old, indent=4))
        file.chmod(0o640)
        self.assertEqual(setup.hooks_state(self.root, self.store.home)["state"], "other")
        plan = setup.hooks_plan(self.root if os.name == "nt" else self.root / "sub", self.store.home)
        self.assertEqual((plan["file"], plan["replaces"], plan["exclude"]), (str(file), ["/old/state"], True))
        with self.problem("settings-changed"): setup.hooks_apply(self.root, self.store.home, expect="0")
        setup.hooks_apply(self.root, self.store.home, expect=plan["expect"])
        text = file.read_text()
        now = json.loads(text)
        self.assertTrue(text.startswith('{\n    "permissions"'))
        self.assertEqual((now["permissions"], now["hooks"]["PreToolUse"], now["hooks"]["Stop"][0], len(now["hooks"]["Stop"])), (old["permissions"], old["hooks"]["PreToolUse"], old["hooks"]["Stop"][0], 2))
        self.assertEqual(setup.hooks_state(self.root, self.store.home)["state"], "ok")
        if os.name != "nt": self.assertEqual(file.stat().st_mode & 0o777, 0o640)
        self.assertEqual(json.loads(next((self.store.home / "backups").iterdir()).read_text()), old)
        self.assertIn("/.claude/settings.local.json\n", (self.root / ".git/info/exclude").read_text())
        again = setup.hooks_plan(self.root, self.store.home)
        self.assertEqual((again["changed"], again["exclude"]), (False, False))
        self.assertEqual(setup.hooks_state(self.root, self.tmp / "elsewhere")["state"], "other")
        setup.hooks_apply(self.root, self.store.home, remove=True)
        left = json.loads(file.read_text())
        self.assertEqual(left["hooks"], {"Stop": old["hooks"]["Stop"][:1], "PreToolUse": old["hooks"]["PreToolUse"]})

    def test_refusals(self):
        file = self.root / ".claude/settings.local.json"
        file.parent.mkdir()
        for text, code in (("{ // note\n}", "settings-json"), ('{"hooks": []}', "settings-json"), ("[]", "settings-json"), ('{"disableAllHooks": true}', "hooks-disabled")):
            file.write_text(text)
            with self.subTest(text), self.problem(code): setup.hooks_apply(self.root, self.store.home)
            self.assertEqual(file.read_text(), text)
        file.unlink()
        try: file.symlink_to(self.tmp / "x")
        except OSError as ex:
            if getattr(ex, "winerror", None) == 1314: return
            raise
        with self.problem("settings-link"): setup.hooks_plan(self.root, self.store.home)

    def test_linked_exclude_does_not_leave_an_unignored_setting(self):
        self.repo()
        target = self.tmp / "elsewhere"
        target.write_text("")
        exclude = self.root / ".git/info/exclude"
        exclude.unlink(missing_ok=True)
        try: exclude.symlink_to(target)
        except OSError as ex:
            if getattr(ex, "winerror", None) == 1314: self.skipTest("symlink privilege unavailable")
            raise
        with self.problem("settings-link"): setup.hooks_apply(self.root, self.store.home)
        self.assertFalse((self.root / setup.SETTINGS).exists())
        self.assertEqual(target.read_text(), "")

    def shell(self, event, home=None, **x):
        hook = setup.make_hooks(home or self.store.home)["hooks"][event][0]["hooks"][0]
        argv = [hook["command"], *hook["args"]] if "args" in hook else ["sh", "-c", hook["command"]]
        return subprocess.run(argv, input=json.dumps({"hook_event_name": event, "session_id": A, "cwd": str(self.root)} | x), capture_output=True, text=True, timeout=30)

    def test_installed_command(self):
        self.enroll()
        p = self.shell("UserPromptSubmit", prompt="hello")
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        out = json.loads(p.stdout)["hookSpecificOutput"]
        self.assertEqual((out["hookEventName"], w.marker(goal()) in out["additionalContext"]), ("UserPromptSubmit", True))
        self.assertEqual(self.d()["phase"], "active")
        p = self.shell("Stop", last_assistant_message="x\n" + w.marker(goal()), stop_hook_active=False, background_tasks=[], session_crons=[])
        self.assertEqual((p.returncode, p.stdout, self.g()["candidate"] is not None), (0, "", True))

    def test_broken_tracker_never_blocks_claude(self):
        self.enroll()
        (self.store.home / "watch.db").write_bytes(b"not a database" * 100)
        for event in ("UserPromptSubmit", "Stop", "SessionStart"):
            p = self.shell(event, prompt="x")
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
        self.assertIn("DatabaseError", (self.store.home / "hook-errors.log").read_text())
        if os.name != "nt":
            with mock.patch.object(setup, "TOOL", self.tmp / "gone.py"): self.assertEqual((self.shell("Stop").returncode, self.shell("Stop").stdout), (0, ""))
        blocked = self.tmp / "file"
        blocked.write_text("")
        self.assertEqual(self.shell("UserPromptSubmit", blocked, prompt="x").returncode, 0)

    def test_tool_hook_is_skipped_without_a_note(self):
        self.enroll()
        self.assertEqual(self.shell("PostToolBatch").returncode, 0)
        self.assertEqual(self.shell("PostToolBatch").stdout, "")
        (self.store.home / "notice").touch()
        self.assertIn("toy", self.shell("PostToolBatch").stdout)

    def test_quoting(self):
        home = self.tmp / "it's a $HOME `x`"
        if os.name != "nt": self.assertEqual(shlex.split(setup.hook_command(home, "Stop"))[5], str(home))
        self.assertEqual(self.shell("SessionStart", home, source="startup").returncode, 0)
        self.assertTrue((home / "watch.db").exists())


class Tools(Clients):
    def test_sessions_to_pick_from(self):
        self.hook("SessionEnd", B, session_title="Older")
        other = self.tmp / "other"
        other.mkdir()
        self.claude(agents=[{"sessionId": A, "status": "busy", "name": "Parser", "cwd": str(self.root / "sub"), "startedAt": 1000}, {"sessionId": str(uuid.uuid4()), "cwd": str(other), "status": "idle"},
                            {"sessionId": str(uuid.uuid4()), "state": "done"}, {"sessionId": 5}, "x"])
        self.assertEqual({k: v["status"] for k, v in run.agents().items() if k == A}, {A: "busy"})
        got = setup.sessions(self.store, self.root)
        self.assertEqual([(x["title"], x["status"]) for x in got["sessions"]], [("Parser", "busy"), ("Older", None)])
        self.assertEqual(len(setup.sessions(self.store)["sessions"]), 3)

    def test_official_list(self):
        self.claude(agents=[{"sessionId": A, "status": "waiting", "waitingFor": "permission prompt", "pid": 1}, {"sessionId": B, "state": "working"}, {"sessionId": str(uuid.uuid4()), "state": "stopped"}])
        self.assertEqual({k: (v["status"], v["waitingFor"]) for k, v in run.agents().items()}, {A: ("waiting", "permission prompt"), B: ("busy", None)})
        self.enroll()
        view = run.overview(self.store, run.agents())
        self.assertEqual([(x["code"], x["needs"]) for x in view["attention"]], [("waiting", "permission prompt")])
        self.assertEqual(view["sessions"][0]["presence"], "busy")

    def test_goal_check(self):
        got = setup.check_goal(self.root, goal(review_files=["missing.txt"]))
        self.assertEqual((got["checks"]["rows"], got["files"]["missing.txt"]["code"], got["files"]["proof.txt"]), (None, "file-missing", {"bytes": (self.root / "proof.txt").stat().st_size}))

    def test_purge_and_forget(self):
        self.finished()
        packet = P(run.dispatch(self.store, A, "review", "toy")["packet"])
        self.assertEqual(setup.purge(self.store, 1)["folders"], 0)
        os.utime(packet, (self.now - 3 * 86400,) * 2)
        self.assertEqual(setup.purge(self.store, 1)["folders"], 1)
        self.assertEqual((packet.exists(), self.record()[0]), (False, "reviewed"))
        packet.mkdir()
        setup.forget_session(self.store, A)
        self.assertFalse(packet.exists())

    def test_doctor(self):
        self.store.add_project(self.root)
        got = {x["id"]: x["ok"] for x in setup.doctor(self.store)}
        self.assertEqual(got, {"timezone": True if w.has_zone_data() else None, "python": True, "tool": True, "claude": True, "claude-login": True, "codex": True, "codex-login": True, "list": True, "usage": None,
                               "isolation": True, "hooks": False, "hook-errors": True})
        self.assertNotIn("someone", json.dumps(setup.doctor(self.store, False)))


class Command(Clients):
    def test_page_quota_only_resumes_once_without_goal_messages_or_review(self):
        self.now = time.time()
        setup.hooks_apply(self.root, self.store.home)
        args = dict(root=str(self.root), session=A, expected_cwd=str(self.root), goals=[],
                    rules={"review": "none", "monitor": True, "hours": 72},
                    options={"mode": "managed", "external": True, "permissions": "project", "when_open": "idle",
                             "announce": True, "wrapup": True, "max_turns": 12})
        self.claude(agents=[{"sessionId": A, "status": "idle", "cwd": str(self.root), "name": "论文"}])
        self.assertTrue(self.rpc("enroll", **args)["ok"])
        self.catch_up()
        d, g = self.d(), self.g("limits")
        self.assertEqual((d["title"], d["phase"], d["when_open"], d["max_turns"]), ("论文", "idle", "idle", 12))
        self.assertFalse(d["announce"] or d["wrapup"])
        self.assertEqual((g["review"], g["monitor"], g["deadline"] - g["created"]), ("none", True, 72 * 3600))
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="continue"))
        self.stop(w.LIMIT_GOAL)
        self.assertEqual(run.overview(self.store)["ready"], [])
        self.limit()
        self.hook("SessionEnd")
        self.store.update(A, "test", lambda d, t: d["incident"].update(reset_at=t-400, seen=t-900))
        self.assertEqual(self.why("resume", agents={}), "unconfirmed")
        self.reading()
        self.claude(steps=[OK])
        self.assertEqual(run.dispatch(self.store, A, "resume", automatic=True)["status"], "recovered")
        self.catch_up()
        view = run.overview(self.store)
        self.assertEqual((view["ready"], view["attention"], self.calls("codex")), ([], [], []))
        self.assertEqual(len([x for x in self.calls() if "--resume" in x["argv"]]), 1)
        self.assertIsNone(self.g("limits")["candidate"])

    def test_quota_only_registration_checks_session_directory_and_preserves_existing_goals(self):
        args = dict(root=str(self.root), session=A, goals=[], rules={"review": "none"})
        self.assertEqual(self.rpc("enroll", **(args | {"rules": {}}))["code"], "no-goal")
        self.assertEqual(self.rpc("enroll", **args, expected_cwd=str(self.tmp))["code"], "other-project")
        self.enroll()
        before = self.d()
        self.assertEqual(self.rpc("enroll", **args, options={"mode": "managed"})["code"], "goal-exists")
        self.assertEqual(self.d(), before)

    def test_quota_only_new_session_is_available_for_interactive_start(self):
        got = self.rpc("enroll", root=str(self.root), goals=[], rules={"review": "none", "monitor": True},
                       options={"mode": "observe"})
        s = got["value"]["session"]
        self.assertEqual((self.d(s)["phase"], self.d(s)["mode"]), ("enrolled", "observe"))
        self.assertTrue(self.g("limits", s)["monitor"])
        self.assertIsNone(self.hook("SessionStart", s, source="startup"))
        self.assertIsNone(self.hook("UserPromptSubmit", s, prompt="Task"))
        self.assertEqual(self.why("resume", s=s), "observe")

    def test_adopt_existing_without_goal_injection_or_review(self):
        self.now = time.time()
        self.assertEqual(self.call("track-limits", A, "--monitor", "--title", "论文").returncode, 0)
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="continue"))
        self.stop(text="Quoted notice: 5-hour limit · resets 3pm\n" + w.marker(w.LIMIT_GOAL))
        self.now += 6000
        self.assertEqual(self.why(goal="limits"), "tracking")
        self.assertIsNone(self.g("limits")["candidate"])
        self.assertIsNone(self.d()["incident"])
        self.assertEqual(run.overview(self.store)["ready"], [])
        self.assertEqual(self.call("track-limits", A, "--mode", "managed").returncode, 2)
        self.assertEqual(self.d()["mode"], "observe")

    def test_historical_limit_must_still_be_current(self):
        self.now = time.time()
        when = dt.datetime.fromtimestamp(self.now + 3600).strftime("%H:%M")
        args = ["track-limits", A, "--monitor", "--mode", "managed", "--all-external-jobs-tracked",
                "--last-active", w.utc(self.now - 60), "--limit-notice"]
        self.assertEqual(self.call(*args, "All done!").returncode, 2)
        self.claude(agents=[{"sessionId": A, "cwd": str(self.root), "status": "waiting", "waitingFor": "input needed"}])
        self.assertEqual(self.call(*args, "5-hour limit · resets " + when).returncode, 2)
        self.claude(agents=[{"sessionId": A, "cwd": str(self.root), "status": "idle"}])
        self.assertEqual(self.call(*args, "5-hour limit · resets " + when).returncode, 0)
        self.assertEqual(self.why("resume"), "grace")
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        self.reading()
        self.assertEqual(self.why("resume", agents=run.agents()), "open")
        self.store.reap({A: {"status": "busy"}})
        self.hook("SessionEnd")
        self.assertEqual(self.why("resume", agents={}), "native")

    def call(self, *args, text="", home=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("COV")}
        return subprocess.run([sys.executable, "-B", "-X", "utf8", str(self.entry), "--home", str(home or self.store.home), *args], input=text, capture_output=True, text=True, timeout=60, encoding="utf-8", env=env, cwd=self.root)

    def rpc(self, op, **args): return json.loads(self.call("rpc", text=json.dumps({"op": op, "args": args})).stdout)

    def test_interface(self):
        got = self.rpc("enroll", root=str(self.root), goals=[goal()], session=A, rules={"review": "cli"}, options={"mode": "observe"})
        self.assertEqual((got["ok"], got["version"], got["value"]["goals"]), (True, w.VERSION, ["toy"]))
        self.assertEqual(self.rpc("enroll", root=str(self.root), goals=[goal()], session=A)["code"], "goal-exists")
        self.assertEqual(self.rpc("monitor", session=A, goal="toy", on=True)["code"], "external")
        view = self.rpc("overview")["value"]
        self.assertEqual((view["sessions"][0]["session"], view["projects"][0]["hooks"]["state"], view["attention"]), (A, "none", []))
        self.assertTrue(self.rpc("configure", session=A, options={"external": True})["ok"])
        self.assertTrue(self.rpc("monitor", session=A, goal="toy", on=True)["ok"])
        self.assertEqual([x["code"] for x in self.rpc("poll", me="w")["value"]["attention"]], ["hooks"])
        self.assertTrue(self.rpc("configure", session=A, options={"external": False})["ok"])
        self.assertEqual(self.rpc("history", session=A)["value"][0]["event"], "enroll")
        for op, args in (("nope", {}), ("get", {}), ("enroll", {}), ("limits", {"changes": 5}), ("forget", {"session": 3}), ("monitor", {"session": A, "goal": "toy", "on": True, "x": 1})):
            with self.subTest(op): self.assertFalse(self.rpc(op, **args)["ok"])
        for text in ("", "[]", "{}", '{"op":[]}'): self.assertFalse(json.loads(self.call("rpc", text=text).stdout)["ok"], text)

    def test_gateway_settings_hold_no_secret(self):
        good = {"model": "haiku", "provider": "anthropic", "base": "https://gateway.example/v1", "auth": "bearer"}
        self.assertTrue(self.rpc("judge-save", config=good)["ok"])
        self.assertEqual(self.store.meta("judge"), good)
        bad = self.rpc("judge-save", config=good | {"base": "http://gateway.example"})
        self.assertEqual((bad["ok"], bad["code"]), (False, "gateway"))
        self.assertTrue(self.rpc("judge-save")["ok"])
        self.assertIsNone(self.store.meta("judge"))

    def test_commands(self):
        (self.root / "goal.json").write_text(json.dumps(goal()))
        s = self.call("new-id").stdout.strip()
        self.assertEqual(self.call("enroll", s, "--goal", "goal.json", "--all-external-jobs-tracked", "--monitor").returncode, 0)
        self.assertEqual(self.call("hooks-install").returncode, 0)
        out = self.call("status").stdout
        self.assertIn("goal     toy: no validated final completion", out)
        self.assertEqual(json.loads(self.call("tick", s).stdout)["review:toy"]["code"], "marker")
        self.assertEqual(self.call("limits", "review_per_day=5").returncode, 0)
        p = self.call("status", B)
        self.assertEqual((p.returncode, p.stderr), (2, "session-watch: session is not enrolled\n"))
        self.assertEqual(self.call("enroll", s, "--goal", "nope.json").returncode, 2)
        self.assertEqual(self.call("judge-check").returncode, 2)
        for name in ("--help", "--version"): self.assertEqual(self.call(name).returncode, 0)

    def test_termination_is_recorded(self):
        self.limited()
        self.claude(usage={"result": self.usage_text(3, 40)}, steps=[{"child": 1}, {"sleep": 60}])
        p = subprocess.Popen([sys.executable, "-B", "-X", "utf8", str(self.entry), "--home", str(self.store.home), "dispatch", A, "--action", "resume"], stdout=subprocess.PIPE, text=True)
        for _ in range(100):
            if any("kid" in x for x in self.calls()): break
            time.sleep(.1)
        if os.name == "nt": self.store.stop(self.d()["lease"])
        else: p.send_signal(signal.SIGTERM)
        self.assertEqual(json.loads(p.communicate(timeout=20)[0])["status"], "stopped")
        self.assertEqual((self.record("resume")[0], self.d()["lease"]), ("stopped", None))


if __name__ == "__main__": unittest.main()
