"""Simultaneous window/terminal dispatches with separate SQLite connections and fake clients."""
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import mock

from test_run import Clients, OK
from test_watch import A, B, goal
import watch_core as core
import watch_run as run


class ConcurrentDispatch(Clients):
    def idle(self):
        self.limited(when_open="idle")
        self.store.update(A, "fixture", lambda d, t: d["incident"].update(kind="five_hour"))
        self.reading()
        self.live = {"sessionId": A, "status": "idle", "kind": "interactive", "cwd": str(self.root), "pid": 101, "startedAt": 20}
        self.agents = {A: self.live}
        self.store.reap(self.agents)
        self.assertEqual(self.why("resume", agents=self.agents), "idle-check")
        self.now += core.IDLE_SECONDS + 1
        self.assertEqual(self.why("resume", agents=self.agents), "ready")

    def test_idle_requires_one_unchanged_interactive_client(self):
        self.idle()
        for change in ({"kind": "background"}, {"duplicate": True}, {"pid": 102}, {"startedAt": 21},
                       {"status": "unknown"}, {"cwd": "/"}, {"waitingFor": "permission prompt"}, {"status": "busy"}):
            self.assertNotEqual(self.why("resume", agents={A: self.live | change}), "ready", change)
        self.store.reap(None)
        self.assertEqual(self.why("resume", agents=self.agents), "idle-check")

    def test_idle_never_switches_clients_during_preflight(self):
        self.idle()
        for listing in (None, {}, {A: self.live | {"pid": 102}}, {A: self.live | {"waitingFor": "input needed"}}):
            q, _ = self.store.claim(A, "resume", agents=self.agents, automatic=True)
            self.assertIsNone(self.store.begin(q, listing))
        self.assertFalse(self.d()["resumes"])
        self.hook("UserPromptSubmit", prompt="I'll handle it")
        self.assertEqual(self.why("resume", agents=self.agents), "native")

    def test_idle_uses_original_once_and_stops_on_foreign_input(self):
        self.idle()
        q, _ = self.store.claim(A, "resume", agents=self.agents, automatic=True)
        self.assertEqual((q.how, self.store.begin(q, self.agents)), ("idle", A))
        self.assertIsNone(self.store.claim(A, "resume", agents=self.agents)[0])
        check = run.stop_resume(self.store, q)
        with mock.patch.object(run, "agents", return_value=self.agents):
            self.assertFalse(check())
            self.hook("UserPromptSubmit", prompt="manual")
            self.assertTrue(check())
        self.store.release(A, q.id, success=False)
        self.assertEqual((self.d()["host"], self.d()["child"]), ("open", None))

    def test_idle_launch_requires_installed_hooks_and_keeps_id(self):
        self.idle()
        self.claude(agents=[self.live], steps=[OK])
        self.assertEqual(run.dispatch(self.store, A, "resume", automatic=True)["code"], "hooks-required")
        self.assertFalse(run.overview(self.store, self.agents)["ready"])
        import watch_setup
        watch_setup.hooks_apply(self.root, self.store.home)
        outcome = run.dispatch(self.store, A, "resume", automatic=True)
        self.assertEqual(outcome["status"], "recovered")
        args = self.calls()[-1]["argv"]
        self.assertEqual(args[args.index("--resume") + 1], A)
        self.assertNotIn("--fork-session", args)
        self.assertIsNone(self.d()["child"])

    def race(self, items, before_start=None):
        """Let all reservations succeed before any launch, and finish all checks before any client exits."""
        claimed = Barrier(len(items), action=before_start, timeout=15)
        checked = Barrier(len(items), timeout=15)

        class Window(core.Store):
            def begin(self, *args, **kwargs):
                claimed.wait()
                worker = super().begin(*args, **kwargs)
                checked.wait()
                return worker

        def dispatch(item):
            window = Window(self.store.home, self.store.clock)
            return run.dispatch(window, *item, automatic=True)["code"]

        with ThreadPoolExecutor(max_workers=len(items)) as pool:
            return sorted(pool.map(dispatch, items))

    def test_two_quota_stops_share_one_resume_slot(self):
        for s in (A, B): self.limited(s)
        self.reading()
        self.claude(steps=[OK])
        self.assertEqual(self.race([(A, "resume"), (B, "resume")]), ["changed", "done"])
        calls = [c["argv"] for c in self.calls() if "--resume" in c["argv"]]
        self.assertEqual(len(calls), 1)
        winner = calls[0][calls[0].index("--resume") + 1]
        other = B if winner == A else A
        self.assertEqual((self.d(winner)["resumes"], self.d(other)["resumes"]), (1, 0))
        self.assertEqual(self.record("resume")[0], "recovered")
        self.assertEqual(self.why("resume", s=other), "spacing")
        self.assertEqual(run.overview(self.store)["today"]["resume"], 1)
        self.now += self.store.limits()["resume_gap_minutes"] * 60 + 1
        self.assertEqual([x["session"] for x in run.overview(self.store)["ready"]], [other])
        self.assertEqual(run.dispatch(self.store, other, "resume", automatic=True)["status"], "recovered")
        self.assertEqual((self.d(A)["resumes"], self.d(B)["resumes"]), (1, 1))

    def test_separate_processes_start_one_client(self):
        """VS Code windows and terminals are processes of their own, with only the database file between them."""
        self.limited()
        self.reading()
        self.claude(steps=[{"sleep": 1}, OK])
        argv = [sys.executable, "-B", "-X", "utf8", str(self.entry), "--home", str(self.store.home), "dispatch", A, "--action", "resume"]
        many = [subprocess.Popen(argv, stdout=subprocess.PIPE, encoding="utf-8", cwd=self.root, creationflags=run.HIDDEN) for _ in range(6)]
        answers = [json.loads(p.communicate(timeout=90)[0])["code"] for p in many]
        self.assertEqual(answers.count("done"), 1, answers)
        self.assertEqual(sum("--resume" in c["argv"] for c in self.calls()), 1)
        self.assertEqual((self.d()["resumes"], self.d()["lease"], self.record("resume")[0]), (1, None, "recovered"))

    def test_native_progress_at_final_check_prevents_a_later_resume(self):
        self.limited()
        self.reading()
        self.claude(steps=[OK])
        with mock.patch.object(run, "agents", side_effect=[{}, {A: {"status": "busy"}}]):
            self.assertEqual(run.dispatch(self.store, A, "resume", automatic=True)["code"], "changed")
        self.assertEqual(run.dispatch(self.store, A, "resume", automatic=True)["code"], "native")
        self.assertEqual(self.calls(), [])

    def test_idle_duplicate_cannot_hide_a_busy_window(self):
        self.limited(when_open="fork")
        self.reading()
        busy = {"sessionId": A, "pid": 1234, "status": "busy"}
        idle = {"sessionId": A, "pid": 1235, "status": "idle"}
        for rows in ([busy, idle], [idle, busy]):
            self.claude(agents=rows, steps=[OK])
            self.assertEqual(run.agents()[A]["status"], "busy")
        self.claude(agents=[busy, idle], steps=[OK])
        self.assertEqual(run.dispatch(self.store, A, "resume", automatic=True)["code"], "native")
        self.assertEqual(self.calls(), [])
        self.assertIsNone(self.d()["child"])

    def test_reviews_share_slots_and_deferred_goal_is_not_lost(self):
        goals = [goal(k) for k in ("one", "two", "three")]
        self.enroll(goals=goals)
        self.stop(*goals)
        self.now += 601
        self.store.limits(review_parallel=2)
        items = [(A, "review", g["id"]) for g in goals]
        self.assertEqual(self.race(items), ["changed", "done", "done"])
        self.assertEqual(len(self.calls("codex")), 2)
        self.assertEqual(len(list((self.store.home / "review-inbox").iterdir())), 2)
        remaining, = run.overview(self.store)["ready"]
        self.assertEqual(run.dispatch(self.store, A, "review", remaining["goal"], automatic=True)["status"], "reviewed")
        self.assertCountEqual([x["request"]["goal"]["id"] for x in self.calls("codex")], ["one", "two", "three"])

    def test_pause_in_another_window_cancels_reservations(self):
        self.limited(B)
        self.finished()
        self.reading()
        items = [(A, "review", "toy"), (B, "resume")]
        self.assertEqual(self.race(items, self.store.pause_all), ["changed", "changed"])
        self.assertEqual(self.calls() + self.calls("codex"), [])
        self.assertEqual(run.overview(self.store)["today"], {"resume": 0, "review": 0})
        self.assertIsNotNone(self.d(B)["incident"])
        self.assertIsNotNone(self.g()["candidate"])
        self.assertEqual(run.overview(self.store)["ready"], [])

    def test_last_monitored_goal_expires_during_preflight(self):
        self.limited()
        self.enroll(goals=[goal("paused")], rules={"monitor": False})
        self.reading()
        self.store.update(A, "test", lambda d, t: d["goals"]["toy"].update(deadline=t + 1))
        def expire():
            self.now += 2
        self.assertEqual(self.race([(A, "resume")], expire), ["changed"])
        self.assertEqual(list(core.active_goals(self.d(), self.now)), ["paused"])
        self.assertEqual(self.d()["resumes"], 0)
        self.assertEqual(self.calls(), [])

    def test_reopened_panel_needs_two_fresh_misses(self):
        self.limited()
        self.reading()
        self.store.reap({A: {"status": "idle"}})
        self.store.reap({})
        self.now += 21
        self.store.reap({})
        self.assertEqual(self.d()["host"], "ended")
        self.hook("SessionStart", source="resume")
        self.store.reap({})
        self.assertEqual(self.d()["host"], "open")
        self.assertEqual(self.why("resume", agents={}), "open")

    def test_owner_exits_between_lease_check_and_overview(self):
        self.finished()
        self.store.runner("one")
        first = self.store

        class NextWindow(core.Store):
            def runner(self, *args):
                result = super().runner(*args)
                first.leave("one")
                return result

        second = NextWindow(first.home, first.clock)
        view = run.poll(second, "two")
        if not view["mine"]:
            self.assertEqual(view["ready"], [])
            view = run.poll(second, "two")
        self.assertTrue(view["mine"])
        self.assertEqual([x["goal"] for x in view["ready"]], ["toy"])

    def test_surviving_client_keeps_its_slot_after_window_exit(self):
        self.store.limits(review_parallel=1)
        self.enroll(goals=[goal(), goal("second")])
        self.stop(goal(), goal("second"))
        self.now += 601
        q, _ = self.store.claim(A, "review", "toy", automatic=True)
        self.assertEqual(self.store.begin(q), A)
        self.store.action_pid(q.id, os.getpid())
        with self.store.tx() as c:
            c.execute("update actions set body=json_set(body,'$.pid',0) where id=?", (q.id,))
        self.now += 61
        self.store.reap({})
        self.assertEqual(self.record()[0], "dispatching")
        self.assertEqual(self.why(goal="second"), "running")
        self.store.action_pid(q.id, 0)
        self.store.reap({})
        self.assertEqual(self.record()[0], "uncertain")
        self.assertEqual(self.why(), "claimed")
        self.assertEqual(self.why(goal="second"), "ready")
