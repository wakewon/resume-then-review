"""Regressions found on a real Windows computer. Processes, folders and settings are throwaway; no official client is started.
Checks that need the Windows kernel are skipped elsewhere, the others hold on every system."""
import contextlib
import ctypes
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import time
import unittest
import uuid
from unittest import mock

import install
import watch_cli as cli
import watch_core as core
import watch_mod
import watch_run as run
import watch_setup as setup
from test_run import Clients, OK
from test_watch import A, B, Base, goal

P = pathlib.Path
nt = unittest.skipUnless(os.name == "nt", "needs the Windows kernel")
HIDDEN, WinDLL = run.HIDDEN, getattr(ctypes, "WinDLL", None)
# argv: folder, "leave" or "stay". Starts a second process that starts a third one, and reports every id in the folder.
# With "leave" the second one exits, so nothing links the third one to the client any more.
KIDS = r'''
import os, subprocess, sys, time
folder, how, level = sys.argv[1], sys.argv[2], int((sys.argv + ["0"])[3])
with open(os.path.join(folder, "t%d" % level), "w") as f: f.write(str(os.getpid()))
os.replace(os.path.join(folder, "t%d" % level), os.path.join(folder, "pid%d" % level))
if level < 2: subprocess.Popen([sys.executable, "-S", __file__, folder, how, str(level + 1)], stdin=subprocess.DEVNULL, stdout=None if how == "pipe" else subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if level == 1 and how == "leave": time.sleep(.3); sys.exit()
time.sleep(40)
'''


def junction(link, target):
    if os.name == "nt": subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True, creationflags=HIDDEN)
    else: link.symlink_to(target, target_is_directory=True)


def wait_for(check, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check(): return True
        time.sleep(.05)
    return False


class Processes(Base):
    def setUp(self):
        super().setUp()
        self.script, self.kids = self.tmp / "kids.py", self.tmp / "kids"
        self.script.write_text(KIDS)
        self.kids.mkdir()
        self.addCleanup(self.sweep)
        stop = mock.patch.object(run, "STOP", threading.Event())
        stop.start()
        self.addCleanup(stop.stop)

    def pid(self, level):
        self.assertTrue(wait_for((self.kids / f"pid{level}").exists), f"process {level} did not start")
        return int((self.kids / f"pid{level}").read_text())

    def runs(self, level):
        """Whether that very process is still there. Windows soon gives the id of an ended process to an unrelated one, which was
        then created after ours had written its file. Anything uncertain counts as not ours."""
        file = self.kids / f"pid{level}"
        if not file.exists(): return False
        pid = int(file.read_text())
        if os.name != "nt": return core.alive(pid)
        born = core.process_start(pid) if core.alive(pid) else None
        return bool(born) and int(born) / 1e7 - 11644473600 < file.stat().st_mtime         # FILETIME counts from 1601

    def left(self): return [n for n in range(3) if self.runs(n)]

    def sweep(self):
        for n in self.left():
            with contextlib.suppress(OSError): os.kill(self.pid(n), 9)
        wait_for(lambda: not self.left(), 5)

    def client(self, how, **kw):
        flag, out = threading.Event(), {}
        thread = threading.Thread(target=lambda: out.update(r=run.stream([sys.executable, "-S", str(self.script), str(self.kids), how], self.tmp, "", print, kw.pop("seconds", 60),
                                                                         stopping=flag.is_set, **kw)))
        thread.start()
        return flag, out, thread

    @nt
    def test_stop_ends_a_grandchild_without_a_living_parent(self):
        flag, out, thread = self.client("leave")
        self.pid(2)
        self.assertTrue(wait_for(lambda: self.left() == [0, 2]))
        flag.set()
        thread.join(20)
        self.assertEqual((out["r"], self.left()), ((None, "stopped"), []))

    @nt
    def test_time_limit_ends_the_whole_tree(self):
        flag, out, thread = self.client("leave", seconds=6)
        self.pid(2)
        thread.join(30)
        self.assertEqual((out["r"], self.left()), ((None, "time"), []))

    @nt
    def test_nothing_runs_before_the_job_holds_the_client(self):
        """A busy computer can take the processor away from us right after the client was created."""
        class Late(run.Job):
            def __init__(self, proc=None):
                time.sleep(1.2)
                super().__init__(proc)
        with mock.patch.object(run, "Job", Late):
            with self.problem("client-timeout"): run.capture([sys.executable, "-S", str(self.script), str(self.kids), "leave"], 5)
        self.assertEqual((sorted(f.name for f in self.kids.glob("pid*")), self.left()), (["pid0", "pid1", "pid2"], []))

    @nt
    def test_a_client_that_cannot_be_released_is_not_left_behind(self):
        real, made = subprocess.Popen, []
        def popen(*a, **k):
            made.append(real(*a, **k))
            return made[-1]
        with mock.patch.object(subprocess, "Popen", popen), mock.patch("ctypes.WinDLL", side_effect=lambda name, **k: mock.Mock(NtResumeProcess=mock.Mock(return_value=-1)) if name == "ntdll" else WinDLL(name, **k)):
            with self.problem("client-start"): run.capture([sys.executable, "-c", "pass"])
        self.assertIsNotNone(made[0].wait(10))

    @nt
    def test_a_registered_external_job_outlives_the_stop(self):
        flag, out, thread = self.client("leave", spare=lambda: True)
        self.pid(2)
        self.assertTrue(wait_for(lambda: self.left() == [0, 2]))
        flag.set()
        thread.join(20)
        self.assertEqual(self.left(), [2])

    def test_an_unreadable_record_does_not_prevent_the_stop(self):
        flag, out, thread = self.client("stay", spare=mock.Mock(side_effect=core.Problem("untracked", "gone")))
        self.pid(2)
        flag.set()
        thread.join(20)
        self.assertEqual(out["r"], (None, "stopped"))
        self.assertFalse(self.runs(0))

    @nt
    def test_a_client_never_outlives_its_supervisor(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import watch_run as r\n"
                "r.stream([sys.executable, '-S', sys.argv[2], sys.argv[3], 'leave'], sys.argv[4], '', print, 60)")
        supervisor = subprocess.Popen([sys.executable, "-c", code, str(P(run.__file__).parent), str(self.script), str(self.kids), str(self.tmp)], creationflags=HIDDEN)
        self.pid(2)
        self.assertTrue(self.runs(0))
        supervisor.kill()
        supervisor.wait()
        self.assertTrue(wait_for(lambda: not self.left(), 10))

    def test_a_short_command_keeps_its_time_limit_when_a_child_holds_the_pipe(self):
        start = time.monotonic()
        with self.problem("client-timeout"): run.capture([sys.executable, "-S", str(self.script), str(self.kids), "pipe"], 4)
        self.assertLess(time.monotonic() - start, 14)
        if os.name == "nt": self.assertEqual(self.left(), [])

    def test_a_short_command_passes_text_both_ways(self):
        p = run.capture([sys.executable, "-X", "utf8", "-c", "import sys; t = sys.stdin.read(); print(t[::-1]); print('记录', file=sys.stderr); sys.exit(7)"], 20, "中文\n输入")
        self.assertEqual((p.returncode, p.stdout.split(), p.stderr.strip()), (7, ["入输", "文中"], "记录"))
        with self.problem("client-start"): run.capture([str(self.tmp / "missing.exe")])

    @nt
    def test_an_id_given_to_a_service_is_not_our_process(self):
        self.assertFalse(core.same_process(4, "133700000000000000"))            # the System process belongs to another account
        self.assertTrue(core.same_process(os.getpid(), core.process_start(os.getpid())))
        self.assertFalse(core.same_process(os.getpid(), "1"))
        self.enroll()
        self.store.update(A, "restart", lambda d, t: d.update(lease="old", pids=[4], starts={"4": "133700000000000000"}))
        self.store.reap({})
        self.assertIsNone(self.d()["lease"])

    @nt
    def test_ctrl_c_ends_a_long_wait_at_once(self):
        code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import watch_cli, watch_run as r\n"
                "watch_cli.graceful(); open(sys.argv[2], 'w').close(); r.rest(30); sys.exit(5 if r.STOP.is_set() else 6)")
        # A console of its own; an inherited "ignore Ctrl-C" is cleared before the program under test starts.
        launch = ("import ctypes, os, subprocess, sys, time; k = ctypes.windll.kernel32; k.SetConsoleCtrlHandler(None, False)\n"
                  "p = subprocess.Popen(sys.argv[1:4] + sys.argv[4:]); end = time.time() + 20\n"
                  "while not os.path.exists(sys.argv[-1]) and time.time() < end: time.sleep(.05)\n"
                  "time.sleep(.5); k.SetConsoleCtrlHandler(None, True); k.GenerateConsoleCtrlEvent(0, 0); p.wait(25); sys.exit(p.returncode)")
        start = time.monotonic()
        p = subprocess.run([sys.executable, "-c", launch, sys.executable, "-c", code, str(P(run.__file__).parent), str(self.tmp / "ready")], creationflags=HIDDEN, timeout=60)
        self.assertEqual(p.returncode, 5)
        self.assertLess(time.monotonic() - start, 20)


class Folders(Base):
    def test_another_folder_in_place_of_the_project_is_not_read(self):
        self.enroll(rules={"review": "dot"})
        (self.root / "proof.txt").write_text("not yet")
        other = self.tmp / "other"
        other.mkdir()
        (other / "proof.txt").write_text("rows=1\n")
        self.root.rename(self.tmp / "moved")
        junction(self.root, other)
        self.addCleanup(lambda: os.rmdir(self.root) if os.name == "nt" else self.root.unlink())
        self.stop(goal())
        self.assertEqual((self.g()["candidate"], self.g()["note"]["code"]), (None, "folder-moved"))
        with self.problem("folder-moved"): run.session_folder(self.d())
        # Its own check inside the open file, for a swap after the folder was looked at.
        if os.name == "nt":
            with self.problem("file-kind"): core.read_evidence(self.root, "proof.txt")

    def test_a_folder_that_is_gone_is_reported_as_such(self):
        self.enroll()
        self.root.rename(self.tmp / "moved")
        self.stop(goal())
        self.assertEqual(self.g()["note"]["code"], "folder-moved")

    @nt
    def test_other_spellings_of_a_sensitive_name_do_not_open_it(self):
        (self.root / "server.pem").write_text("x")
        (self.root / "server.pem.txt").write_text("x")
        self.assertEqual(core.read_evidence(self.root, "SERVER.PEM.TXT"), b"x")
        for name in ("server.pem.", "server.pem ", "proof.txt."):
            with self.subTest(name), self.problem("file-kind"): core.read_evidence(self.root, name)
        short = ctypes.create_unicode_buffer(300)
        ctypes.windll.kernel32.GetShortPathNameW(str(self.root / "server.pem.txt"), short, 300)
        alias = short.value.rpartition("\\")[2]
        if alias.lower() != "server.pem.txt":               # short names can be switched off for a drive
            with self.problem("file-kind"): core.read_evidence(self.root, alias)

    def test_lower_case_drive_and_library(self):
        other = str(self.root)
        if os.name == "nt": other = other[0].swapcase() + other[1:].replace("\\", "/")
        self.assertTrue(core.in_place(other.replace("/", os.sep)))
        self.store.save_goal(other, goal())
        self.assertEqual([(x["root"], x["spec"]["id"]) for x in self.store.goals(self.root)], [(str(self.root), "toy")])
        self.store.add_project(other)
        with self.store.tx(False) as c: self.assertEqual([r["root"] for r in c.execute("select root from projects")], [str(self.root)])
        self.store.delete_goal(other, "toy")
        self.store.drop_project(other)
        self.assertEqual(self.store.goals(), [])

    @nt
    def test_only_this_user_can_open_the_state_folder(self):
        def others(path):
            text = subprocess.run(["icacls", str(path)], capture_output=True, creationflags=HIDDEN).stdout.decode("mbcs", "replace")
            who = [x.replace(str(path), "").strip().partition(":(")[0] for x in text.splitlines() if ":(" in x]
            me = os.environ["USERNAME"].lower()
            return [x for x in who if not x.lower().endswith(("\\" + me, "\\system", "\\administrators"))]
        self.assertEqual((others(self.store.home), others(self.store.db)), ([], []))
        old = self.tmp / "old"
        old.mkdir()
        (old / "watch.db").write_text("kept")
        subprocess.run(["icacls", str(old), "/grant", "*S-1-5-32-545:(OI)(CI)RX"], check=True, capture_output=True, creationflags=HIDDEN)      # Users
        self.assertTrue(others(old / "watch.db"))
        self.assertTrue(core.only_me(old))
        self.assertEqual((others(old), others(old / "watch.db"), (old / "watch.db").read_text()), ([], [], "kept"))

    def test_replacing_waits_for_a_reader(self):
        file = self.tmp / "settings.json"
        file.write_text("old")
        held = file.open()
        threading.Timer(.4, held.close).start()
        core.atomic(file, "new")
        self.assertEqual(file.read_text(), "new")
        self.assertEqual([x.name for x in self.tmp.glob("settings.json*")], ["settings.json"])
        with file.open():
            install.write(self.tmp / "other", "x", 0o600)
        self.assertEqual((self.tmp / "other").read_text(), "x")


class HookPlaces(Clients):
    """Claude Code for Windows reads local settings from the start folder; elsewhere from the repository root."""
    def setUp(self):
        super().setUp()
        self.git("init", "-q")
        nothing = self.tmp / "no-excludes"
        nothing.write_text("")
        self.git("config", "core.excludesFile", str(nothing))
        self.git("add", "proof.txt")
        self.git("commit", "-qm", "x")
        self.tree, self.sub = self.tmp / "工作 树", self.root / "子 [1]"
        self.git("worktree", "add", "-q", "--detach", str(self.tree))
        self.sub.mkdir()
        (self.sub / "proof.txt").write_text("rows=1\n")
        self.store.add_project(self.root)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd or self.root, check=True, capture_output=True, encoding="utf-8").stdout

    def track(self, folder, s=A, **options):
        self.hook("SessionEnd", s, cwd=str(folder))
        return cli.enroll(self.store, self.root, [goal()], s, {"monitor": True}, {"external": True} | options)

    def look(self): return cli.with_hooks(self.store, run.overview(self.store))

    def test_the_folder_that_the_client_reads_needs_the_hooks(self):
        setup.hooks_apply(self.root, self.store.home)
        self.track(self.root)
        self.assertEqual((self.look()["attention"], self.look()["projects"][0]["folders"]), ([], []))
        for s, folder in ((B, self.tree), ("00000000-0000-4000-8000-00000000000c", self.sub)):
            self.track(folder, s)
            asks = [a for a in self.look()["attention"] if a["code"] == "hooks"]
            if os.name != "nt":
                self.assertEqual(asks, [])                  # the repository's hooks reach every folder of it
                continue
            self.assertEqual(asks, [{"code": "hooks", "session": None, "root": str(folder), "project": str(self.root), "state": "none"}])
            plan = setup.hooks_plan(folder, self.store.home)
            self.assertEqual(plan["file"], str(folder / setup.SETTINGS))
            cli.OPS["hooks-apply"](self.store, str(folder), plan["expect"])
            self.assertEqual([a for a in self.look()["attention"] if a["code"] == "hooks"], [])
            self.assertEqual(setup.session_hooks(self.d(s), self.store.home)["state"], "ok")
            self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all", cwd=folder).strip(), "" if folder == self.tree else '?? "\\345\\255\\220 [1]/proof.txt"')
        if os.name != "nt": return
        view = self.look()
        self.assertEqual([(f["root"], f["hooks"]["state"]) for f in view["projects"][0]["folders"]], [(str(self.tree), "ok"), (str(self.sub), "ok")])
        self.assertEqual([x["root"] for x in view["projects"]], [str(self.root)])
        checks = [(x["root"], x["ok"]) for x in setup.doctor(self.store, False) if x["id"] == "hooks"]
        self.assertEqual(checks, [(str(self.root), True), (str(self.tree), True), (str(self.sub), True)])
        # Still listed, and removable, after the session has been forgotten.
        setup.forget_session(self.store, B)
        self.assertIn(str(self.tree), [f["root"] for f in self.look()["projects"][0]["folders"]])
        cli.OPS["hooks-apply"](self.store, str(self.tree), setup.hooks_plan(self.tree, self.store.home, True)["expect"], True)
        self.assertNotIn(str(self.tree), [f["root"] for f in self.look()["projects"][0]["folders"]])

    @nt
    def test_a_project_folder_that_no_session_uses_is_not_a_fault(self):
        self.track(self.tree)
        checks = lambda: {x["root"]: x["ok"] for x in setup.doctor(self.store, False) if x["id"] == "hooks"}
        self.assertEqual(checks(), {str(self.root): None, str(self.tree): False})
        self.assertEqual([a["root"] for a in self.look()["attention"] if a["code"] == "hooks"], [str(self.tree)])
        self.track(self.root, B)
        self.assertEqual(checks(), {str(self.root): False, str(self.tree): False})

    def test_sessions_to_pick_from_say_where_hooks_are_missing(self):
        setup.hooks_apply(self.root, self.store.home)
        self.claude(agents=[{"sessionId": A, "status": "idle", "cwd": str(self.root)}, {"sessionId": B, "status": "idle", "cwd": str(self.tree)}])
        rows = {x["session"]: x.get("hooks") for x in setup.sessions(self.store, self.root)["sessions"]}
        self.assertIsNone(rows[A])
        self.assertEqual(rows[B] and (rows[B]["root"], rows[B]["state"]), (str(self.tree), "none") if os.name == "nt" else None)

    def test_an_idle_continuation_asks_for_the_hooks_of_its_own_folder(self):
        setup.hooks_apply(self.root, self.store.home)
        self.track(self.sub, mode="managed", when_open="idle")
        state = setup.session_hooks(self.d(), self.store.home)
        self.assertEqual((state["state"], state["root"]), ("none", str(self.sub)) if os.name == "nt" else ("ok", str(self.root)))

    @nt
    def test_the_desktop_app_reads_the_main_checkout_for_its_worktrees(self):
        setup.hooks_apply(self.root, self.store.home)
        self.track(self.tree)
        self.assertEqual(setup.session_hooks(self.d(), self.store.home)["state"], "none")
        self.store.hook({"hook_event_name": "UserPromptSubmit", "session_id": A, "cwd": str(self.tree)}, client="claude-desktop")
        self.assertEqual(setup.session_hooks(self.d(), self.store.home)["state"], "ok")

    def test_command_line_does_not_turn_a_worktree_into_a_project(self):
        for remove in (False, True):
            with contextlib.redirect_stdout(open(os.devnull, "w")):
                cli.main(["--home", str(self.store.home), "hooks-remove" if remove else "hooks-install", "--workspace", str(self.tree)])
        with self.store.tx(False) as c: roots = [r["root"] for r in c.execute("select root from projects")]
        self.assertEqual(roots.count(str(self.root)), 1)
        if os.name == "nt": self.assertEqual(roots, [str(self.root)])
        self.assertIsNone(self.store.meta("hook_folders"))

    def test_byte_order_mark_and_line_ends_survive(self):
        file = self.root / setup.SETTINGS
        file.parent.mkdir()
        for mark in (b"", b"\xef\xbb\xbf"):
            raw = mark + json.dumps({"permissions": {"allow": ["Bash(ls)"]}, "说明": "保留"}, ensure_ascii=False, indent=2).replace("\n", "\r\n").encode() + b"\r\n"
            file.write_bytes(raw)
            self.assertEqual(setup.hooks_state(self.root, self.store.home)["state"], "none")
            setup.hooks_apply(self.root, self.store.home)
            now = file.read_bytes()
            self.assertEqual((now.startswith(b"\xef\xbb\xbf"), now.count(b"\n") - now.count(b"\r\n")), (bool(mark), 0))
            self.assertEqual(setup.hooks_state(self.root, self.store.home)["state"], "ok")
            self.assertIn(raw, [x.read_bytes() for x in (self.store.home / "backups").iterdir()])
            setup.hooks_apply(self.root, self.store.home, remove=True)
            self.assertEqual(file.read_bytes(), raw)

    @nt
    def test_hooks_of_earlier_versions_are_recognised_and_replaced(self):
        parts = [sys.executable, "-E", "-s", str(setup.TOOL), "--home", str(self.store.home), "hook"]
        call = "& " + " ".join("'" + x.replace("'", "''") + "'" for x in parts) + " 2>$null"
        shell = lambda command: {"type": "command", "command": command, "timeout": 10, "shell": "powershell"}
        old = {"hooks": {e: [{"hooks": [shell(call + "; exit 0")]}] for e in core.EVENTS} | {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "mine.exe", "args": ["x"]}]}]}, "env": {"KEEP": "1"}}
        old["hooks"]["PostToolBatch"] = [{"hooks": [shell(f"if (Test-Path '{self.store.home}\\notice') {{ {call} }}; exit 0")]}]
        old["hooks"]["Stop"].insert(0, {"hooks": [{"type": "command", "command": "say done"}]})
        file = self.root / setup.SETTINGS
        file.parent.mkdir()
        file.write_text(json.dumps(old))
        self.assertEqual(setup.hooks_state(self.root, self.store.home)["state"], "old")
        setup.hooks_apply(self.root, self.store.home)
        new = json.loads(file.read_text(encoding="utf-8"))
        self.assertEqual(setup.hooks_state(self.root, self.store.home)["state"], "ok")
        self.assertEqual((new["env"], new["hooks"]["PreToolUse"], new["hooks"]["Stop"][0]), (old["env"], old["hooks"]["PreToolUse"], old["hooks"]["Stop"][0]))
        self.assertNotIn("powershell", file.read_text(encoding="utf-8"))
        self.assertIn("-S", new["hooks"]["PostToolBatch"][0]["hooks"][0]["args"])
        setup.hooks_apply(self.root, self.store.home, remove=True)
        self.assertEqual(json.loads(file.read_text(encoding="utf-8")), {"env": old["env"], "hooks": {"PreToolUse": old["hooks"]["PreToolUse"], "Stop": old["hooks"]["Stop"][:1]}})


class Programs(Base):
    def test_the_newest_codex_of_an_official_app_is_found(self):
        local, home = self.tmp / "Local", self.tmp / "home"
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local), "USERPROFILE": str(home)}):
            self.assertIsNone(run.windows_copy("codex"))
            editor = home / ".vscode/extensions/openai.chatgpt-26.1-win32-x64/bin/windows-x86_64/codex.exe"
            for n, file in enumerate((local / "OpenAI/Codex/bin/aaaa/codex.exe", local / "OpenAI/Codex/bin/bbbb/codex.exe", editor)):
                file.parent.mkdir(parents=True)
                file.write_text("")
                os.utime(file, (1000 - n, 1000 - n))
            (local / "OpenAI/Codex/bin/cccc/codex.exe").mkdir(parents=True)         # not a file
            self.assertEqual(run.windows_copy("codex"), str(local / "OpenAI/Codex/bin/aaaa/codex.exe"))
            self.assertIsNone(run.windows_copy("claude"))
            os.environ["LOCALAPPDATA"] = "."                                         # never relative to the current folder
            self.assertEqual(run.windows_copy("codex"), str(editor))

    def test_test_and_review_name_the_same_confining_back_end(self):
        seen = []
        def answer(argv, *a, **k):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0 if argv[-1].endswith("request.json") else 1, "", "")
        with mock.patch.object(run, "capture", side_effect=answer):
            self.assertTrue(run.isolated("codex", self.tmp, self.store.db))
            review = run.codex_args("codex", self.tmp, True)
            wide = run.codex_args("codex", self.tmp, False)
        backend = 'windows.sandbox="mxc"'
        for argv in (*seen[:2], review): self.assertEqual(backend in argv, os.name == "nt")
        self.assertNotIn(backend, wide)
        if os.name == "nt":
            tool = P(seen[0][seen[0].index("--") + 1])
            self.assertTrue(tool.is_absolute() and tool.is_file(), tool)

    @nt
    def test_a_read_only_back_end_that_lets_files_be_deleted_is_refused(self):
        (self.tmp / "request.json").write_text("{}")
        for deletes in (True, False):
            def answer(argv, *a, **k):
                if "del" in argv:
                    self.assertEqual(P(argv[-1]).name, argv[-1])               # a plain name in the packet, so no quoting can make this test pass by accident
                    if deletes: (self.tmp / argv[-1]).unlink()
                    return subprocess.CompletedProcess(argv, 0, "", "")
                return subprocess.CompletedProcess(argv, 0 if argv[-1].endswith("request.json") else 1, "", "")
            with self.subTest(deletes=deletes), mock.patch.object(run, "capture", side_effect=answer):
                self.assertEqual(run.isolated("codex", self.tmp, self.store.db), not deletes)
                self.assertEqual(list(self.tmp.glob("guard-*")), [])

    def test_a_back_end_that_refuses_is_no_proof(self):
        for codes in ((1, 1), (0, 0), (1, 0)):
            with self.subTest(codes), mock.patch.object(run, "capture", side_effect=[subprocess.CompletedProcess([], c, "", "") for c in codes]):
                self.assertFalse(run.isolated("codex", self.tmp, self.store.db))


class Plans(Clients):
    """Verified Ultra accounts have no five-hour limit: https://support.claude.com/en/articles/17728952-what-is-the-ultra-plan
    The stand-in answers `/usage` and `auth status` as separate processes, the way the official client does."""
    def after_reset(self, report, plan="ultra", **conf):
        """What a five-hour stop waits for once its reset has passed and one reading was taken."""
        s = conf.pop("session", A)
        self.limited(s)
        self.store.update(s, "kind", lambda d, t: d["incident"].update(kind="five_hour"))
        self.store.put("usage", None)
        usage = report if isinstance(report, dict) else {"result": report}
        self.claude(plan=plan, usage=usage, **conf)
        run.read_usage(self.store)
        return self.why("resume", s=s)

    def test_only_a_verified_ultra_account_may_lack_the_five_hour_window(self):
        week = "Current week (all models): 70% used · day 3 of 7 · resets Dec 30 at 1am\nCurrent week (Fable): 4% used"
        full = "Current week (all models): 100% used · day 3 of 7 · resets " + time.strftime("%b %d at %I%p", time.localtime(time.time() + 2 * 86400))
        session = "Current session: {}% used · 1h of 5h · resets " + time.strftime("%I:%M%p", time.localtime(time.time() + 7200)).lower() + "\n"
        for name, expected, args in (
                ("verified, weekly bar only", "ready", dict(report=week)),
                ("not verified yet, temporary limit still full", "grace", dict(report=session.format(100) + week)),
                ("not verified yet, temporary limit recovered", "ready", dict(report=session.format(2) + week)),
                ("week used up", "grace", dict(report=full)),
                ("bar without a number", "unconfirmed", dict(report="Current session: unavailable\n" + week)),
                ("cached reading", "unconfirmed", dict(report="Showing last-known usage\n" + week)),
                ("unknown format", "unconfirmed", dict(report="Usage: plenty left")),
                ("error", "unconfirmed", dict(report={"is_error": True, "result": week})),
                ("signed out", "unconfirmed", dict(report=week, login=False)),
                ("Max", "unconfirmed", dict(report=week, plan="max")),
                ("Pro", "unconfirmed", dict(report=week, plan="pro")),
                ("plan not reported", "unconfirmed", dict(report=week, plan=None))):
            with self.subTest(name):
                s = str(uuid.uuid4())
                self.assertEqual(self.after_reset(session=s, **args), expected)
                self.assertNotIn({"used": 0, "resets_at": None}, (self.store.meta("usage") or {}).get("windows", {}).values())      # never shown as a reading
                self.store.disable(s)


class MovedFolder(Clients):
    def test_no_client_starts_in_a_folder_that_took_the_place_of_the_session_folder(self):
        self.limited()
        self.reading()
        other = self.tmp / "other"
        other.mkdir()
        self.root.rename(self.tmp / "moved")
        junction(self.root, other)
        self.addCleanup(lambda: os.rmdir(self.root) if os.name == "nt" else self.root.unlink())
        self.claude(steps=[OK])
        self.assertEqual(run.dispatch(self.store, A, "resume")["code"], "folder-moved")
        self.assertEqual((self.calls(), self.d()["resumes"], self.record("resume")), ([], 0, (None, {})))
        self.assertIn("folder-moved", {a.get("why") for a in run.overview(self.store)["attention"]})


@nt
class Update(Base):
    """Runs the commands of docs/windows.md exactly as they are written there. The home folder with the clone in it, the remote and
    the installation are throwaway, and VS Code is a stand-in that only records how it was called."""
    def setUp(self):
        super().setUp()
        here, system = P(run.__file__).resolve().parent, P(os.environ["SystemRoot"]) / "System32"
        self.home, self.remote, self.tools = self.tmp / "home", self.tmp / "remote", self.tmp / "tools"
        git = P(run.windows_executable("git", os.get_exec_path(), ()))
        self.git_exe = next((str(p / "cmd/git.exe") for p in git.parents if (p / "cmd/git.exe").is_file()), str(git))     # Git Bash puts another one on PATH that only works inside it
        self.clone, self.shell_exe = self.home / "Documents/Dev/resume-then-review", system / "WindowsPowerShell/v1.0/powershell.exe"
        roaming, local = self.home / "AppData/Roaming", self.home / "AppData/Local"                                       # without them PowerShell keeps its caches in the current folder
        for folder in (self.clone.parent, self.tools, roaming, local): folder.mkdir(parents=True)
        (self.tools / "code.cmd").write_text(f'@echo %*>>"%~dp0calls.txt"\n@if "%~1"=="--list-extensions" echo session-watch-local.session-watch@{core.VERSION}\n')
        path = (self.tools, P(self.git_exe).parent, P(sys.executable).parent, system, self.shell_exe.parent)
        self.env = {k: v for k, v in os.environ.items() if k != "PSMODULEPATH" and not k.startswith(("WATCH_", "CLAUDE", "GIT_", "XDG_", "PYTHON"))} | {
            "PATH": os.pathsep.join(map(str, path)), "USERPROFILE": str(self.home), "HOME": str(self.home), "HOMEDRIVE": self.home.drive, "HOMEPATH": str(self.home)[2:],
            "APPDATA": str(roaming), "LOCALAPPDATA": str(local)}
        self.assertEqual(self.shell("$HOME").stdout.strip(), str(self.home))              # nothing below may reach the real home folder
        shutil.copytree(here, self.remote, ignore=shutil.ignore_patterns(".git", ".claude", ".scratch", ".venv", "venv", "local_assets", "node_modules", "__pycache__"))
        self.git("init", "-q")
        self.git("checkout", "-q", "-b", "main")
        self.commit("first")
        self.git("clone", "-q", str(self.remote), str(self.clone))
        # Start with a checkout on the old branch and no local main. Only the remote main will advance.
        self.git("branch", "-m", "legacy", cwd=self.clone)
        self.guide = (here / "docs/windows.md").read_text(encoding="utf-8")
        self.first, self.later = re.findall(r"^```powershell\n((?:(?!```).)*install-dev\.ps1.*?)^```", self.guide, re.M | re.S)

    def git(self, *args, cwd=None):
        return subprocess.run([self.git_exe, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd or self.remote, env=self.env, check=True, capture_output=True, encoding="utf-8").stdout.strip()

    def commit(self, text):
        (self.remote / "docs/note.md").write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", text)
        return self.git("rev-parse", "HEAD")

    def shell(self, text):
        return subprocess.run([str(self.shell_exe), "-NoProfile", "-Command", text], cwd=self.tmp, env=self.env, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                              creationflags=HIDDEN, timeout=300)

    def installed(self, block, tip):
        p = self.shell(block)
        said = "".join((p.stdout + p.stderr).split())                                      # PowerShell wraps long lines
        self.assertIn("".join(f"Installed {core.VERSION} from origin/main at {tip}.".split()), said, p.stdout[-1500:] + p.stderr[-1500:])
        self.assertEqual(self.git("branch", "--show-current", cwd=self.clone), "main")
        self.assertEqual((self.git("rev-parse", "HEAD", cwd=self.clone), self.git("status", "--porcelain", cwd=self.clone)), (tip, ""))
        facts = json.loads((self.home / ".local/share/session-watch/install.json").read_text(encoding="utf-8"))
        self.assertEqual((facts["version"], P(facts["python"]).resolve()), (core.VERSION, P(sys.executable).resolve()))
        self.assertTrue((self.home / ".local/bin/session-watch.cmd").is_file())
        calls = (self.tools / "calls.txt").read_text().splitlines()
        self.assertRegex(calls[-2], rf"^--install-extension .*resume-then-review-{re.escape(core.VERSION)}\.vsix\"? --force$")
        self.assertTrue((self.clone / f"local_assets/resume-then-review-{core.VERSION}.vsix").is_file())
        return len(calls)

    def test_documented_commands_install_the_fetched_commit(self):
        self.assertEqual(self.installed(self.first, self.commit("second")), 2)
        (self.clone / "notes.txt").write_text("mine")
        tip = self.commit("third")
        p = self.shell(self.later)
        self.assertIn("Saveorstashlocalchanges", "".join(p.stderr.split()))
        self.assertEqual(len((self.tools / "calls.txt").read_text().splitlines()), 2)      # nothing was installed over it
        (self.clone / "notes.txt").unlink()
        self.git("checkout", "-q", "legacy", cwd=self.clone)                            # the installer must select main itself
        self.assertEqual(self.installed(self.later, tip), 4)
        self.assertEqual(len(list((self.home / ".local/share/session-watch").glob("backup-*"))), 1)
        self.git("commit", "--allow-empty", "-qm", "local change", cwd=self.clone)
        local = self.git("rev-parse", "HEAD", cwd=self.clone)
        p = self.shell(self.later)
        self.assertIn("Localmainhasuniquecommits", "".join(p.stderr.split()))
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.clone), local)
        self.assertEqual(len((self.tools / "calls.txt").read_text().splitlines()), 4)
        # The advice for an SSH path without quotes: Windows PowerShell 5.1 drops inner double quotes and would store the same broken value.
        self.shell(re.search(r"`(git config --global core\.sshCommand .+?)`", self.guide)[1])
        self.assertEqual(self.git("config", "--global", "core.sshCommand"), "'C:/Program Files/OpenSSH/ssh.exe'")


if __name__ == "__main__": unittest.main()
