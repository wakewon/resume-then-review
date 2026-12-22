"""No network, live session or user directory. Exercise the shared CLI/Mod dispatch transaction."""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import judge_gateway
import watch_core as core
import watch_mod as mod
import watch_run as run
import watch_setup
from test_checkpoint import NEAR, CONFIG
from test_watch import A, Base, goal


class InProcess(Base):
    def ready(self, checkpoint=False, **opts):
        self.pid = os.getppid()
        self.live = {A: {"pid": self.pid, "startedAt": 135, "cwd": str(self.root), "kind": "interactive", "status": "idle"}}
        self.enroll(mode="managed", when_open="idle", checkpoint_score=75 if checkpoint else 0,
                    **({"permissions": "project"} | opts))
        watch_setup.hooks_apply(self.root, self.store.home)
        self.store.put("mod", {"version": core.VERSION})
        if checkpoint:
            self.store.put("judge", CONFIG)
            self.stop(text=NEAR)
            with patch.object(judge_gateway, "checkpoint", return_value=88):
                self.assertTrue(run.assess_checkpoint(self.store, A, self.d()["incident"]["id"], CONFIG))
            self.assertEqual(self.why("resume", agents=self.live), "checkpoint")
        else:
            self.limit(text="You've hit your 5-hour limit · resets 3:45pm")
        self.store.reap(self.live)
        self.reading(five=100)
        self.now = self.d()["incident"]["reset_at"] + core.NATIVE_FIRST + 1
        self.reading()
        self.assertEqual(self.why("resume", agents=self.live), "ready")

    def reserve(self):
        q, why = self.store.claim(A, "resume", agents=self.live, automatic=True)
        self.assertIsNone(why)
        self.assertTrue(self.store.offer_mod(q, self.now + 15))
        self.q = q

    def take(self, live=None):
        with patch.object(run, "agents", return_value=self.live if live is None else live):
            return mod.receive(self.store, "take", A, self.q.id)

    def grant(self):
        self.ready()
        self.reserve()
        self.granted = self.take()
        self.assertIn("text", self.granted)

    def report(self, outcome):
        return self.store.mod_report(A, self.q.id, self.pid, outcome)

    def test_gateway_and_official_readings_then_mod(self):
        self.ready(checkpoint=True)
        self.reserve()
        grant = self.take()
        self.assertNotIn(NEAR, grant["text"])
        self.assertTrue(grant["text"].endswith(grant["marker"]))
        self.assertFalse(self.take())
        self.assertIsNone(self.store.begin(self.q, self.live))

    def test_gateway_binding_must_hold_through_handoff(self):
        self.ready(checkpoint=True)
        self.reserve()
        self.store.put("judge", CONFIG | {"model": "different"})
        self.assertFalse(self.take())
        self.assertFalse(self.d()["resumes"])

    def test_no_change_in_cli_permission_or_model_policy(self):
        self.ready(permissions="readonly")
        for options in ({"permissions": "readonly"}, {"permissions": "edit"}, {"permissions": "project", "model": "haiku"}):
            self.store.configure(A, **options)
            q, _ = self.store.claim(A, "resume", agents=self.live, automatic=True)
            self.assertFalse(self.store.offer_mod(q, self.now + 15))
            self.store.configure(A, announce=False)
            self.assertIsNone(self.store.begin(q, self.live))

    def test_first_dispatch_wins_across_processes_and_windows(self):
        self.ready()
        self.reserve()
        barrier = threading.Barrier(9)
        def compete(i):
            db = core.Store(self.store.home, self.store.clock)
            barrier.wait(10)
            if i == 0: return db.begin(self.q, self.live)
            return db.begin(self.q._replace(how="mod"), self.live, mod_pid=self.pid)
        with ThreadPoolExecutor(9) as pool: outcomes = list(pool.map(compete, range(9)))
        self.assertEqual(outcomes.count(A), 1)
        self.assertEqual(self.d()["resumes"], 1)
        self.assertEqual(sum(e["event"] == "dispatch-resume" for e in self.store.history(A)), 1)

    def test_mismatched_parent_or_client_cannot_take(self):
        self.ready()
        self.reserve()
        for field in ({"pid": 123}, {"startedAt": 888}, {"duplicate": True}, {"cwd": "/"}, {"waitingFor": "input needed"}):
            self.assertIsNone(self.store.begin(self.q._replace(how="mod"), {A: self.live[A] | field}, mod_pid=self.pid))
        self.assertIsNone(self.store.begin(self.q._replace(how="mod"), self.live, mod_pid=4))
        self.assertTrue(self.take())

    def test_windows_drive_case_only(self):
        d = {"root": r"C:\Work\Project"}
        live = dict(pid=11, startedAt=12, kind="interactive", status="idle")
        with patch.object(core.os, "name", "nt"):
            for cwd in (r"c:\Work\Project", "c:/Work/Project"):
                self.assertEqual(self.store.idle_client(d, dict(live, cwd=cwd)), [11, 12])
            for cwd in (r"c:\work\Project", "C:Work/Project", None, "C:/Work/../Project"):
                self.assertIsNone(self.store.idle_client(d, dict(live, cwd=cwd)))
        with patch.object(core.os, "name", "posix"):
            self.assertIsNone(self.store.idle_client(d, dict(live, cwd=r"c:\Work\Project")))

    def test_expired_offer_then_cli_consumes_it_once(self):
        self.ready()
        self.reserve()
        self.now += 16
        self.assertFalse(self.take())
        self.assertEqual(self.store.begin(self.q, self.live), A)
        self.assertFalse(self.take())
        self.assertEqual(self.d()["lease"], self.q.id)

    def test_automatic_handoff_no_cli_process(self):
        self.ready()
        def receiver():
            path = self.store.home / "mod-inbox" / A
            until = time.monotonic() + 5
            while not path.exists() and time.monotonic() < until: time.sleep(.02)
            token = path.read_text()
            self.assertEqual(len(token), 32)
            return mod.receive(self.store, "take", A, token)
        with patch.object(run, "agents", return_value=self.live), patch.object(run, "need_claude"), \
                patch.object(run, "signed_in", return_value=True), patch.object(run, "locate", return_value="fixture"), \
                patch.object(run, "run_claude", side_effect=AssertionError("unexpected CLI")), ThreadPoolExecutor(2) as pool:
            receipt = pool.submit(receiver)
            result = run.dispatch(self.store, A, "resume", automatic=True)
            self.assertEqual(result["how"], "mod")
            self.assertIn("text", receipt.result())
            self.assertNotEqual(run.dispatch(self.store, A, "resume", automatic=True)["code"], "done")
        self.assertFalse((self.store.home / "mod-inbox" / A).exists())

    def test_human_input_before_grant(self):
        self.ready()
        self.reserve()
        self.hook("UserPromptSubmit", prompt="continue myself")
        self.assertFalse(self.take())
        self.assertIsNone(self.store.begin(self.q, self.live))
        self.assertEqual(self.d()["resumes"], 0)

    def test_human_input_after_grant_never_counts_as_our_turn(self):
        self.grant()
        self.assertIsNot(self.hook("UserPromptSubmit", prompt="my own next step"), core.MOD_BLOCK)
        self.assertIs(self.hook("UserPromptSubmit", prompt=self.granted["text"]), core.MOD_BLOCK)
        self.report("started")
        self.stop(text="Manual reply")
        self.report("ended")
        self.assertEqual(run.overview(self.store)["sessions"][0]["runs"][0]["status"], "uncertain")

    def test_closed_during_a_permission_prompt_does_not_count_as_a_clean_stop(self):
        self.grant()
        self.hook("UserPromptSubmit", prompt=self.granted["text"])
        self.report("started")
        self.hook("SessionEnd")
        self.report("ended")
        self.assertEqual(run.overview(self.store)["sessions"][0]["runs"][0]["status"], "uncertain")

    def test_approval_and_activity_do_not_make_a_late_cli_fallback_eligible(self):
        self.ready()
        self.reserve()
        self.assertTrue(self.report("decline"))
        self.assertIsNone(self.store.begin(self.q, self.live))
        self.assertFalse(self.take())
        self.assertEqual(self.d()["resumes"], 0)
        self.assertEqual(self.why("resume", agents=self.live), "claimed")

    def test_native_attempt_while_mod_is_queued_vetoes_submission(self):
        self.grant()
        self.hook("Notification", notification_type="quota_auto_resume_fired")
        self.assertIs(self.hook("UserPromptSubmit", prompt=self.granted["text"]), core.MOD_BLOCK)
        self.assertIsNot(self.hook("UserPromptSubmit", prompt="continue myself"), core.MOD_BLOCK)
        self.report("refused")
        self.assertIsNone(self.store.begin(self.q, self.live))

    def test_stop_and_disable_veto_delivery(self):
        self.grant()
        self.store.stop(self.q.id)
        self.assertTrue((self.store.home / "mod-inbox" / ("stop-" + self.q.id)).exists())
        self.assertIs(self.hook("UserPromptSubmit", prompt=self.granted["text"]), core.MOD_BLOCK)
        self.store.pause_all()
        self.assertIs(self.hook("UserPromptSubmit", prompt=self.granted["text"]), core.MOD_BLOCK)
        self.report("cancelled")
        self.assertFalse(self.d()["pending_result"])
        self.assertFalse(self.d()["pids"])

    def test_no_duplicate_before_or_after_ack_and_no_automatic_goal_completion(self):
        self.grant()
        text = self.granted["text"]
        self.assertIsNot(self.hook("UserPromptSubmit", prompt=text), core.MOD_BLOCK)
        self.assertIs(self.hook("UserPromptSubmit", prompt=text), core.MOD_BLOCK)
        self.assertTrue(self.report("started"))
        self.assertFalse(self.report("started"))
        self.stop(text="I have more to do")
        self.assertTrue(self.report("ended"))
        self.assertIs(self.hook("UserPromptSubmit", prompt=text), core.MOD_BLOCK)
        self.assertEqual(self.d()["resumes"], 1)
        self.assertFalse(self.g()["completed"])
        self.assertNotIn(text, str(self.store.history(A)))
        self.assertEqual(run.overview(self.store)["sessions"][0]["runs"][0]["status"], "submitted")

    def test_unknown_after_crash_is_not_retried(self):
        self.grant()
        self.now += 61
        self.store.reap(self.live)
        self.assertFalse(self.report("started"))
        self.assertFalse(self.take())
        self.assertIsNone(self.store.begin(self.q, self.live))
        self.assertFalse(self.d()["pending_result"])
        self.assertEqual(run.overview(self.store)["sessions"][0]["runs"][0]["status"], "uncertain")

    def test_denied_tool_vetoes_completion(self):
        self.grant()
        self.hook("UserPromptSubmit", prompt=self.granted["text"])
        self.report("started")
        self.stop(goal())
        self.assertFalse(self.g()["completed"])
        self.report("denied")
        self.assertFalse(self.g()["completed"])
        self.assertEqual(self.why(), "suspended")

    def test_mod_install_is_local_idempotent_and_preserves_edits(self):
        plugin = self.tmp / "my plugin"
        for _ in range(2): mod.install(self.store, plugin)
        script = plugin / "hooks/register.js"
        self.assertNotIn("__RTR_", script.read_text())
        self.assertEqual(json.loads((plugin/"hooks/hooks.json").read_text())["modules"], ["./register.js"])
        script.write_text("local edit")
        with self.problem("settings-file"): mod.install(self.store, plugin)
        self.assertEqual(script.read_text(), "local edit")
