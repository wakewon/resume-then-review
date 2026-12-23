"""Cross-platform regressions with isolated clients, state and projects."""
import datetime as dt
import json
import os
import pathlib
import subprocess
import time
import uuid
import zoneinfo
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

import watch_cli as cli
import watch_core as core
import watch_run as run
import watch_setup as setup
from test_watch import A, B, Base, goal
from test_run import Clients, OK

P = pathlib.Path


class Paths(Clients):
    def test_live_worktree_and_closed_subfolder_use_their_own_files(self):
        def git(*args):
            subprocess.run(["git", "-C", self.root, "-c", "user.name=test", "-c", "user.email=t@example.invalid", *args],
                           check=True, capture_output=True)
        git("init", "-q")
        git("add", "proof.txt")
        git("commit", "-qm", "base")
        tree, sub = self.tmp / "checkout", self.root / "sub"
        git("worktree", "add", "-q", "--detach", tree)
        sub.mkdir()
        self.hook("SessionEnd", B, cwd=str(sub))
        self.claude(agents=[{"sessionId": A, "status": "idle", "cwd": str(tree)}])
        for session, folder in ((A, tree), (B, sub)):
            proof = folder / "proof.txt"
            proof.write_text("not yet")
            cli.enroll(self.store, self.root, [goal()], session, {"review": "dot"}, {"external": True})
            self.assertEqual((self.d(session)["root"], self.d(session)["cwd"]), (str(self.root), str(folder)))
            self.stop(goal(), s=session, cwd=str(folder))
            self.assertIsNone(self.g(s=session)["candidate"])
            proof.write_text("rows=1\nfrom checkout")
            self.stop(goal(), s=session, cwd=str(folder))
            self.now += 601
            result = run.review(self.store, session, "toy")
            self.assertEqual((P(result["packet"]) / "evidence/01-proof.txt").read_bytes(), proof.read_bytes())

    def test_legacy_first_stop_checks_the_reported_folder_before_polling(self):
        self.enroll()
        self.store.update(A, "legacy", lambda d, t: (d.pop("cwd"), None)[1])
        sub = self.root / "sub"
        sub.mkdir()
        self.stop(goal(), cwd=str(sub))
        self.assertEqual(self.d()["cwd"], str(sub))
        self.assertIsNone(self.g()["candidate"])

    def test_legacy_session_in_an_unrelated_folder_stays_blocked(self):
        self.enroll()
        self.stop(goal())
        self.store.update(A, "legacy", lambda d, t: (d.pop("cwd"), None)[1])
        self.hook("SessionEnd", cwd=str(self.tmp))
        self.store.reap({})
        self.assertEqual(self.why(), "session-folder")
        self.assertTrue(self.g()["candidate"]["suspended"])
        self.assertIn("session-folder", {a["code"] for a in run.overview(self.store)["attention"]})

    def test_background_resume_changes_only_its_subdirectory(self):
        sub = self.root / "sub"
        sub.mkdir()
        self.hook("SessionEnd", cwd=str(sub))
        self.limited()
        self.reading()
        self.claude(steps=[{"file": "proof.txt", "data": "sub"}, OK])
        self.assertEqual(run.resume(self.store, A)["status"], "recovered")
        self.assertEqual((sub / "proof.txt").read_text(), "sub")
        self.assertEqual((self.root / "proof.txt").read_text(), "rows=1\n")

    def test_closed_session_registration_and_reenrollment(self):
        self.now = time.time()
        when = dt.datetime.fromtimestamp(self.now + 3600).strftime("%H:%M")
        existing = {"at": self.now, "open": False, "notice": "5-hour limit · resets " + when}
        for _ in range(2):
            self.store.enroll(A, self.root, [core.LIMIT_GOAL], {"review": "none", "monitor": True},
                              {"mode": "managed", "external": True}, existing=existing)
            self.assertEqual(self.store.presence(self.d(), A, {}), "closed")
            self.store.disable(A)

    def test_other_project_is_not_a_pick_or_enrollment(self):
        code = str(uuid.uuid4())
        self.hook("UserPromptSubmit", prompt="WATCH_PICK " + code, cwd=str(self.tmp))
        self.assertEqual(cli.OPS["picked"](self.store, code, self.root), [])
        with self.problem("other-project"): self.enroll()

    def test_selected_session_disappearing_before_enrollment_cannot_fall_back_to_root(self):
        folder = self.root / "sub"
        folder.mkdir()
        self.claude(agents=[])
        with self.problem("other-project"):
            cli.enroll(self.store, self.root, [goal()], A, expected_cwd=str(folder))
        self.hook("SessionEnd", cwd=str(folder))
        cli.enroll(self.store, self.root, [goal()], A, expected_cwd=str(folder))
        self.assertEqual(self.d()["cwd"], str(folder))

    def test_library_canonicalizes_both_lookups(self):
        alias = self.root / "sub" / ".."
        if os.name == "nt": alias = str(self.root)[0].swapcase() + str(self.root)[1:]
        self.store.save_goal(self.root, goal())
        self.assertEqual(self.store.goals(alias)[0]["spec"]["id"], "toy")
        self.store.delete_goal(alias, "toy")
        self.assertFalse(self.store.goals())

    def test_windows_native_paths_and_hook_json(self):
        first = self.tmp / "shims"
        first.mkdir()
        (first / "claude.cmd").touch()
        (self.bin / "claude.exe").touch()
        self.assertEqual(run.windows_executable("claude", [".", str(first), str(self.bin)], ()), str(self.bin / "claude.exe"))
        with patch.dict(os.environ, {"HOME": str(self.tmp), "USERPROFILE": str(self.tmp)}):
            self.assertEqual(run.windows_executable("claude", [], ("~/bin/claude",)), str(self.bin / "claude.exe"))
        self.enroll()
        hook = setup.direct_hook(self.store.home)
        self.assertTrue(setup.ours(hook))
        raw = json.dumps(dict(session_id=A, hook_event_name="UserPromptSubmit", prompt="中文", cwd=str(self.root)),
                         ensure_ascii=False).encode()
        p = subprocess.run([hook["command"], *hook["args"]], input=raw, capture_output=True, timeout=10, check=True)
        self.assertEqual(json.loads(p.stdout)["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertEqual(self.d()["phase"], "active")

    def test_windows_stop_requests_tree_cleanup_and_hides_the_console(self):
        process = Mock(pid=123)
        process.poll.side_effect = [None, 1]
        with patch.object(run, "os", SimpleNamespace(name="nt", environ={"SystemRoot": "C:/Windows"})), patch.object(subprocess, "run") as kill:
            run.end_process(process)
        self.assertEqual(kill.call_args.args[0], [str(P("C:/Windows/System32/taskkill.exe")), "/PID", "123", "/T", "/F"])
        self.assertEqual(kill.call_args.kwargs["creationflags"], run.HIDDEN)
        process.kill.assert_not_called()

    def test_reparse_points_are_links(self):
        self.assertTrue(core.is_link(Mock(lstat=lambda: Mock(st_mode=0, st_file_attributes=0x400))))

    def test_read_usage_error_cannot_be_reported_as_success(self):
        self.claude(usage={"is_error": True})
        with self.problem("usage-failed"): cli.usage_now(self.store)


class Quota(Base):
    def ready(self, when_open="notify"):
        self.enroll(mode="managed", when_open=when_open)
        self.limit()
        self.hook("SessionEnd")
        self.now = self.d()["incident"]["reset_at"] + core.NATIVE_FIRST
        self.reading()

    def test_missing_timezone_database_uses_local_wall_time(self):
        with patch("zoneinfo.ZoneInfo", side_effect=zoneinfo.ZoneInfoNotFoundError):
            self.assertFalse(core.has_zone_data())
            self.assertEqual(core.parse_reset("3pm (Asia/Shanghai)", self.now), self.now + 10800)
            self.assertIsNone(core.parse_reset("3pm (Not/AZone)", self.now))

    def test_model_limit_without_time_is_not_transient(self):
        self.enroll(mode="managed")
        self.limit(text="Sonnet limit · resets later")
        self.hook("SessionEnd")
        windows = run.parse_usage("Current week (Sonnet only): 100% used\nCurrent week: 40% used", self.now)
        self.store.usage_reading(windows)
        self.assertEqual(self.d()["incident"]["kind"], "model:sonnet")
        self.assertIsNone(self.d()["incident"]["confirmed"])
        self.assertIsNone(run.usage_due(self.store.meta("usage"), core.LIMITS, [self.d()], self.now + 300))
        self.assertEqual(run.usage_due(self.store.meta("usage"), core.LIMITS, [self.d()], self.now + 1800), "limited")
        self.now += 10800
        windows["model:sonnet"]["used"] = 20
        self.store.usage_reading(windows)
        self.now += core.GRACE
        self.assertEqual(self.why("resume"), "ready")

    def test_ultra_weekly_only_does_not_invent_a_meter_or_override_a_visible_limit(self):
        self.enroll(mode="managed")
        self.limit()
        self.hook("SessionEnd")
        self.now = self.d()["incident"]["reset_at"] + core.GRACE
        def read(report, plan="ultra"):
            usage = json.dumps({"num_turns": 0, "is_error": False, "result": report})
            auth = json.dumps({"loggedIn": True, "subscriptionType": plan})
            answers = [subprocess.CompletedProcess([], 0, stdout=x) for x in (usage, auth)]
            with patch.object(run, "locate", return_value="mock"), patch.object(run, "capture", side_effect=answers):
                return run.read_usage(self.store)
        weekly = "Current week (all models): 70% used"
        read(weekly, "max")
        self.assertEqual(self.why("resume"), "unconfirmed")
        self.assertIn("usage-incomplete", {a["code"] for a in run.overview(self.store)["attention"]})
        read("Current session: unavailable\n" + weekly)
        self.assertEqual(self.why("resume"), "unconfirmed")
        read("Current session: 100% used\n" + weekly)
        self.assertEqual(self.why("resume"), "unconfirmed")
        self.assertIsNone(read("Showing last-known usage\n" + weekly))
        self.assertEqual(self.why("resume"), "unconfirmed")
        self.assertEqual(list(read(weekly)), ["seven_day"])
        self.assertEqual(self.why("resume"), "ready")
        self.assertNotIn("five_hour", self.store.meta("usage")["windows"])
        read("Current week: 100% used · resets Mon 10am")
        self.assertEqual(self.why("resume"), "grace")

    def test_routine_reads_leave_ten_reset_probes(self):
        self.enroll(mode="managed")
        self.hook("UserPromptSubmit")
        usage = {"log": [self.now] * 50}
        self.assertIsNone(run.usage_due(usage, core.LIMITS, [self.d()], self.now))
        self.limit()
        self.hook("SessionEnd")
        self.now = self.d()["incident"]["reset_at"] + core.GRACE
        self.assertEqual(run.usage_due(usage, core.LIMITS, [self.d()], self.now), "reset")
        self.store.put("usage", {"log": [self.now] * 60})
        self.assertIn("usage-budget", {x["code"] for x in run.overview(self.store)["attention"]})

    def test_zero_budget_does_not_break_polling(self):
        self.ready()
        self.store.limits(resume_per_day=0)
        self.assertEqual(run.overview(self.store)["sessions"][0]["resume"]["code"], "budget")
        self.assertEqual(self.store.claim(A, "resume")[1]["code"], "budget")

    def test_missed_prompt_after_reset_and_failure_with_no_progress(self):
        self.ready()
        self.hook("Notification", notification_type="quota_auto_resume_fired")
        self.hook("StopFailure", error="overloaded")
        self.assertIsNotNone(self.d()["incident"])
        self.assertFalse(core.attempted(self.d()["incident"]))
        self.assertEqual(self.why("resume"), "grace")
        self.stop(goal())
        self.assertTrue(self.g()["completed"])
        self.assertIsNone(self.d()["incident"])

    def test_sleep_restarts_both_idle_and_native_timers(self):
        self.ready("idle")
        live = {A: dict(pid=1, status="idle", startedAt=1, kind="interactive", cwd=str(self.root))}
        self.store.reap(live, poll=True)
        self.now += 3600
        self.store.reap(live, poll=True)
        self.assertEqual(self.why("resume", agents=live), "idle-check")
        self.now += 61
        self.assertEqual(self.why("resume", agents=live), "native-first")
        self.now += core.NATIVE_FIRST
        self.assertEqual(self.why("resume", agents=live), "ready")

    def test_reset_correction_can_move_earlier_and_prompt_clears_block(self):
        self.enroll(mode="managed")
        self.limit()
        self.store.arm(A, "5h", self.now + 300)
        self.assertEqual(self.d()["incident"]["reset_at"], self.now + 300)
        self.store.blocked(A, "resume", None, {"code": "login"})
        self.hook("UserPromptSubmit")
        self.assertFalse(self.d()["blocked"])

    def test_missing_hooks_back_off_in_both_polling_modes(self):
        self.ready("idle")
        live = {A: dict(pid=1, status="idle", startedAt=1, kind="interactive", cwd=str(self.root))}
        self.store.reap(live)
        self.now += 61
        with patch.object(run, "agents", return_value=live):
            self.assertEqual(run.dispatch(self.store, A, "resume")["code"], "hooks-required")
            for only in (None, A):
                view = run.poll(self.store, "test", only=only)
                self.assertFalse(view["ready"])
                self.assertIn("hooks-required", {a.get("why") for a in view["attention"]})
            for _ in range(core.TRY_AGAIN // 60):
                self.now += 60
                self.store.reap(live, poll=True)
            self.now += 1
            self.assertEqual(run.poll(self.store, "test")["ready"][0]["action"], "resume")

    def test_idle_list_loss_needs_three_consecutive_failures(self):
        self.ready("idle")
        live = {A: dict(pid=1, status="idle", startedAt=1, kind="interactive", cwd=str(self.root))}
        self.store.reap(live)
        self.now += 61
        q, _ = self.store.claim(A, "resume", agents=live)
        self.store.begin(q, live)
        check = run.stop_resume(self.store, q)
        with patch.object(run, "agents", side_effect=[None, live, None, None, None]), patch("time.monotonic", side_effect=range(0, 100, 6)):
            self.assertEqual([check() for _ in range(5)], [False] * 4 + ["no-list"])

    def test_a_slow_computer_gets_more_time_for_the_list(self):
        self.ready("idle")
        live = {A: dict(pid=1, status="idle", startedAt=1, kind="interactive", cwd=str(self.root))}
        self.store.reap(live)
        self.now += 61
        q, _ = self.store.claim(A, "resume", agents=live)
        self.store.begin(q, live)
        check, limits = run.stop_resume(self.store, q), []
        def slow(ignore_pid=None, timeout=20):              # an answer takes ten seconds here
            limits.append(timeout)
            return live if timeout >= 10 else None
        with patch.object(run, "agents", side_effect=slow), patch("time.monotonic", side_effect=range(0, 1000, 6)):
            self.assertEqual([check() for _ in range(9)], [False] * 9)
        self.assertEqual(limits, [4, 8, 16] * 3)

    def test_reused_pid_missing_pid_and_clock_rollback(self):
        self.ready()
        q, _ = self.store.claim(A, "resume")
        self.store.begin(q)
        self.store.runner("old")
        self.now -= 300
        self.assertTrue(self.store.runner("new")[0])
        self.now += 400
        with patch.object(core, "process_start", return_value="different birth"):
            self.store.reap({})
        self.assertFalse(self.d()["lease"])
        self.assertEqual(run.overview(self.store)["sessions"][0]["runs"][0]["status"], "uncertain")
        self.store.update(A, "fixture", lambda d, t: d.update(lease="legacy", pids=[]))
        self.store.reap({})
        self.assertFalse(self.d()["lease"])

    def test_unlock_only_the_confirmed_token(self):
        self.ready()
        q, _ = self.store.claim(A, "resume")
        self.store.begin(q)
        with self.problem("not-running"): self.store.unlock(A, "old")
        self.store.unlock(A, q.id)
        self.assertIsNone(self.d()["lease"])
        self.assertTrue(self.store.stopping(q.id))

    def test_no_database_churn_on_long_title(self):
        self.enroll()
        live = {A: {"name": "a" * 201, "status": "idle"}}
        self.store.reap(live)
        version = self.store.get(A)[0]
        self.store.reap(live)
        self.assertEqual(self.store.get(A)[0], version)


class Ownership(Clients):
    def test_user_takeover_stops_background_worker_and_preserves_user_completion(self):
        self.limited()
        self.reading()
        self.store.clock = time.time
        self.claude(steps=[{"sleep": 4}, {"file": "late", "data": "must never happen"}, OK])
        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(run.resume, self.store, A)
            deadline = time.monotonic() + 60                # only an upper bound, for a busy computer
            while not any(e["event"] == "UserPromptSubmit" for e in self.store.history(A)):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.04)
            self.hook("SessionStart", source="resume")
            self.hook("UserPromptSubmit", prompt="my turn")
            self.stop(goal())
            result = task.result(timeout=8)
        self.assertEqual((result["status"], result["reason"]), ("stopped", "conflict"))
        self.assertFalse((self.root / "late").exists())
        self.assertTrue(self.g()["completed"])
        self.assertFalse(self.g()["candidate"]["suspended"])

    def test_disable_stops_worker_and_cancels_review_preparation(self):
        self.limited()
        self.reading()
        q, _ = self.store.claim(A, "resume")
        self.store.begin(q)
        self.store.disable(A)
        self.assertTrue(run.stop_resume(self.store, q)())
        self.store.release(A, q.id, success=False)
        self.store.finish(q, "stopped", {})
        self.enroll(B)
        self.stop(goal(), s=B)
        self.now += 601
        real = run.prepare_packet
        def cancel(store, q):
            result = real(store, q)
            store.stop(q.id)
            return result
        with patch.object(run, "prepare_packet", cancel):
            run.review(self.store, B, "toy")
        self.assertFalse(self.calls("codex"))
        self.assertEqual(self.record()[0], "stopped")

    def test_late_result_follows_evidence_and_frozen_handoff(self):
        self.enroll(goals=[goal(), goal("other")])
        self.stop(goal())
        self.now += 601
        q, _ = self.store.claim(A, "review", "toy")
        self.store.begin(q)
        self.hook("UserPromptSubmit")
        self.stop(goal("other"))
        self.assertNotEqual(self.g()["candidate"]["id"], q.bucket)
        self.assertEqual(self.store.finish(q, "reviewed", {}, "complete"), "reviewed")
        self.assertTrue(self.g()["finished"])
        self.store.rules(A, "other", review="gui-queue", gui_thread=B)
        self.store.rules(A, "other", review="dot")
        self.assertIsNone(self.g("other")["gui_thread"])
        self.now += 601
        run.review(self.store, A, "other")
        self.store.rules(A, "other", review="cli")
        handoff = next(a for a in run.overview(self.store)["attention"] if a["code"] == "handoff")
        self.assertEqual(handoff["how"], "dot")

    def test_permission_denial_can_be_confirmed_and_changed_file_requires_new_marker(self):
        self.limited()
        self.reading()
        q, _ = self.store.claim(A, "resume")
        self.store.begin(q)
        self.stop(goal(), owner=q.id)
        self.store.release(A, q.id, success=False, denied=True)
        self.assertEqual(self.why(), "suspended")
        self.store.confirm(A)
        self.now += 601
        (self.root / "proof.txt").write_text("rows=1\nchanged")
        run.review(self.store, A, "toy")
        self.assertIn("evidence-changed", {x["code"] for x in run.overview(self.store)["attention"]})
        self.assertEqual(self.why(), "suspended")
