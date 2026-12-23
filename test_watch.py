"""Rules, storage and state machine. No client is started here; see test_run.py for processes."""
import contextlib, datetime as dt, json, os, pathlib, sqlite3, subprocess, sys, tempfile, threading, unittest, uuid
import watch_core as w

P = pathlib.Path
HERE = P(__file__).resolve().parent
A, B, C = (str(uuid.UUID(int=n, version=4)) for n in (1, 2, 3))
T0 = dt.datetime(2026, 12, 22, 12, 0).timestamp()        # a Tuesday


def goal(name="toy", path="proof.txt", line="rows=1", **extra):
    return {"id": name, "goal": f"Finish {name}", "criteria": {"rows": {"description": "one row", "path": path, "exact_line": line}}, "review_files": []} | extra


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = P(folder.name).resolve()
        self.root = self.tmp / "project"
        self.root.mkdir()
        (self.root / "proof.txt").write_text("rows=1\n")
        self.now = T0
        self.store = w.Store(self.tmp / "state", lambda: self.now)

    def enroll(self, s=A, goals=None, external=True, rules=None, **options):
        return self.store.enroll(s, self.root, goals or [goal()], {"monitor": True} | (rules or {}), {"external": external} | options)

    def hook(self, event, s=A, owner=None, **fields):
        return self.store.hook({"hook_event_name": event, "session_id": s, "cwd": str(self.root)} | fields, owner)

    def stop(self, *goals, s=A, owner=None, text=None, **fields):
        text = "Done.\n" + "\n".join(w.marker(g) for g in goals) if text is None else text
        return self.hook("Stop", s, owner, **{"last_assistant_message": text, "stop_hook_active": False, "background_tasks": [], "session_crons": []} | fields)

    def limit(self, s=A, text="You've hit your session limit · resets 3:45pm", owner=None):
        self.hook("StopFailure", s, owner, error="rate_limit", last_assistant_message=text)

    def d(self, s=A): return self.store.get(s)[1]
    def g(self, name="toy", s=A): return self.d(s)["goals"][name]
    def why(self, action="review", goal="toy", s=A, agents=None):
        x = self.store.check(s, action, None if action == "resume" else goal, agents)
        return x["code"] if x else "ready"

    def reading(self, five=10, week=10, five_reset=3600, week_reset=86400):
        self.store.usage_reading({"five_hour": {"used": five, "resets_at": self.now + five_reset}, "seven_day": {"used": week, "resets_at": self.now + week_reset}})

    @contextlib.contextmanager
    def problem(self, code):
        with self.assertRaises(w.Problem) as caught: yield caught
        self.assertEqual(caught.exception.code, code)


class Evidence(Base):
    def test_paths(self):
        for bad in ("/etc/passwd", "../x", "a/../b", "a\\b", ".env", "a/.git/config", "keys/server.pem", "my-secret.txt", "api_token.txt",
                    "id_rsa", "C:/x", "", "a//b", "./a", "transcript.jsonl", "nul\0", "credentials.json", "password.txt"):
            with self.subTest(bad), self.assertRaises(w.Problem): w.safe_parts(bad)
        for good in ("proof.txt", "src/tokenizer.py", "docs/结果.md", "a b/c.txt", "keyboard.ts"): self.assertTrue(w.safe_parts(good))

    def test_links_devices_and_size(self):
        outside = self.tmp / "outside.txt"
        outside.write_text("rows=1\n")
        try:
            (self.root / "link.txt").symlink_to(outside)
            (self.root / "folder").symlink_to(self.tmp, target_is_directory=True)
        except OSError as ex:
            if getattr(ex, "winerror", None) != 1314: raise
        (self.root / "big.txt").write_bytes(b"x" * (w.MAX_FILE + 1))
        if hasattr(os, "mkfifo"): os.mkfifo(self.root / "pipe.txt")
        for name, code in (("link.txt", "file-kind"), ("folder/outside.txt", "file-missing"), ("big.txt", "file-large"), ("pipe.txt", "file-kind"),
                           ("none.txt", "file-missing"), ("proof.txt/x", "file-missing")):
            if not (self.root / name.split("/")[0]).exists() and name != "none.txt": continue
            with self.subTest(name), self.assertRaises(w.Problem) as e: w.read_evidence(self.root, name)
            self.assertIn(e.exception.code, (code, "file-kind"))

    def test_criteria(self):
        (self.root / "log.txt").write_text("\ufeffall 12 tests passed\n", encoding="utf-8")
        (self.root / "empty.txt").write_text("")
        (self.root / "image.png").write_bytes(b"\x89PNG\xff\x00")
        spec = lambda **c: w.normalize_goal({"id": "g", "goal": "x", "criteria": {"c": {"description": "d"} | c}})
        for ok, c in ((True, {"path": "log.txt", "contains": "12 tests"}), (True, {"path": "log.txt", "exact_line": "all 12 tests passed"}),
                      (False, {"path": "log.txt", "exact_line": "12 tests"}), (True, {"path": "log.txt", "not_contains": "FAILED"}),
                      (False, {"path": "log.txt", "not_contains": "passed"}), (True, {"path": "image.png"}), (False, {"path": "empty.txt"}),
                      (False, {"path": "gone.txt"}), (False, {"path": "image.png", "contains": "PNG"}), (True, {})):
            with self.subTest(c=c): self.assertEqual(w.inspect_goal(self.root, spec(**c))[2]["c"] is None, ok)

    def test_goal_form(self):
        self.assertEqual(w.normalize_goal(goal())["review_files"], [])
        for change in ({"id": "a b"}, {"goal": ""}, {"criteria": {}}, {"extra": 1}, {"review_files": ["../x"]}, {"title": ""},
                       {"criteria": {"c": {"description": "d", "contains": "x"}}}, {"criteria": {"c": {"description": "d", "path": "a", "contains": "x", "exact_line": "y"}}},
                       {"criteria": {"c": {"description": "d", "path": "a", "exact_line": "x\ny"}}}, {"criteria": {"c": {"description": 3}}}):
            with self.subTest(change), self.assertRaises(w.Problem): w.normalize_goal(goal() | change)

    def test_markers(self):
        one, two = w.marker(goal()), w.marker(goal("other"))
        self.assertEqual(w.parse_markers(f"text\n{one}")[0], {"toy": ["rows"]})
        self.assertEqual(set(w.parse_markers(f"text\n{one}\n{two}\n\n")[0]), {"toy", "other"})
        for wrapped in (f"`{one}`", f"```\n{one}\n```", f"**{one}**", f"> {one}", one.replace("WATCH_COMPLETE ", "WATCH_COMPLETE: ")):
            self.assertIn("toy", w.parse_markers("ok\n" + wrapped)[0], wrapped)
        self.assertEqual(w.parse_markers(f"{one}\nNow I still have to test."), ({}, False))
        self.assertEqual(w.parse_markers("WATCH_COMPLETE {goal: toy}"), ({}, True))
        self.assertEqual(w.parse_markers(""), ({}, False))
        for bad in (one + "\n" + one, one + "\nWATCH_COMPLETE {}", one.replace('["rows"]', '["rows","rows"]'),
                    one.replace('["rows"]', '[1]'), 'WATCH_COMPLETE ["goal","checks"]'):
            self.assertEqual(w.parse_markers(bad), ({}, True))

    def test_credentials(self):
        for text in ("sk-ant-" + "a1" * 20, "ghp_" + "a" * 36, "AKIA" + "A" * 16, "-----BEGIN RSA PRIVATE KEY-----"): self.assertTrue(w.CREDENTIAL.search("x " + text))
        for text in ("task-anthropic", "sk-learn", "a ghp_ prefix", "BEGIN PUBLIC KEY"): self.assertFalse(w.CREDENTIAL.search(text))


class Limits(Base):
    def at(self, text, now=None):
        value = w.parse_reset(text, now or self.now)
        return value and dt.datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")

    def test_reset_texts(self):
        for text, want in (("3:45pm", "2026-12-22 15:45"), ("9am", "2026-12-23 09:00"), ("12:00am", "2026-12-23 00:00"), ("Mon 12:00am", "2026-12-28 00:00"),
                           ("Tue 3pm", "2026-12-22 15:00"), ("Tue 9am", "2026-12-29 09:00"), ("Dec 25 at 1am", "2026-12-25 01:00"), ("Dec 25th, 2026 3:45 PM", "2026-12-25 15:45"),
                           ("15:30", "2026-12-22 15:30"), ("soon", None), ("25:99", None), ("13pm", None), ("Feb 30 at 1am", None), ("Mar 3 at 1am", None), ("3pm (Not/AZone)", None)):
            with self.subTest(text): self.assertEqual(self.at(text), want)
        self.assertEqual(self.at("Jan 2 at 1am", dt.datetime(2026, 12, 30, 12).timestamp()), "2027-01-02 01:00")
        if not w.has_zone_data(): return
        value = w.parse_reset("Dec 25 at 1am (Asia/Tokyo)", self.now)
        self.assertEqual(value, dt.datetime(2026, 12, 24, 16, tzinfo=dt.timezone.utc).timestamp())

    def test_official_messages(self):
        real = "You've hit your 5-hour limit · resets 12:20am (Asia/Kuala_Lumpur)"
        at = dt.datetime(2026, 12, 22, 15, 48, tzinfo=dt.timezone.utc).timestamp()
        if w.has_zone_data(): self.assertEqual(w.limit_message(real, at)[:2], ("five_hour", at + 32 * 60))
        if w.has_zone_data(): self.assertIsNone(w.limit_message(real, at + 40 * 60)[1])   # do not wait a day for a rounded display
        for text, kind in (("You've hit your session limit · resets 3:45pm", "five_hour"), ("You've hit your weekly limit · resets Mon 12:00am", "seven_day"),
                           ("You've hit your Opus limit · resets 3:45pm", "model:opus"), ("You've hit your monthly spend limit · raise it at https://x · your session limit resets 3:45pm", "five_hour"),
                           ("Usage limit reached · limit resets 3:45pm", None)):
            got = w.limit_message(text, self.now)
            self.assertEqual(got[0], kind, text)
            self.assertIsNotNone(got[1], text)
        for text in ("You've hit your monthly spend limit · resets Jan 1", "API Error: Rate limit reached", "Login reached its time limit · Please run /login", None, "The limit is 5"):
            self.assertEqual(w.limit_message(text, self.now), (None, None, None), text)

    @unittest.skipUnless(w.has_zone_data(), "no IANA data")
    def test_dst_and_week_boundary(self):
        epoch = lambda *a: dt.datetime(*a, tzinfo=dt.timezone.utc).timestamp()
        self.assertEqual(w.parse_reset("1:30am (America/New_York)", epoch(2026, 11, 1, 5, 45)), epoch(2026, 11, 1, 6, 30))
        self.assertIsNone(w.parse_reset("2:30am (America/New_York)", epoch(2026, 3, 8, 5)))
        self.assertEqual(w.parse_reset("Mon 3pm (UTC)", epoch(2026, 12, 28, 16)), epoch(2027, 1, 4, 15))


class Completion(Base):
    def test_question_before_marker_is_not_a_completion(self):
        self.enroll()
        for prompt in ("需要你确认后再执行。", "Shall I proceed?", "请让 Codex 接手。"):
            self.stop(text=prompt + "\n" + w.marker(goal()))
            self.assertEqual(self.g()["note"]["code"], "decision")
            self.assertFalse(self.g()["completed"])
            self.assertTrue(self.g()["candidate"]["suspended"])
            self.store.confirm(A)
            self.assertTrue(self.g()["completed"])

    def test_quota_during_new_work_does_not_inherit_an_old_success(self):
        self.enroll(mode="managed")
        self.stop(goal())
        self.hook("UserPromptSubmit", prompt="one more fix")
        self.limit()
        self.hook("SessionEnd")
        self.stop(goal())   # delayed delivery from an earlier turn cannot clear a quota incident
        self.assertFalse(self.g()["completed"])
        self.assertEqual((self.why(), self.why("resume")), ("quota", "grace"))
        with self.problem("busy"): self.store.retry(A, "toy")
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        self.reading()
        self.assertEqual(self.why("resume"), "ready")

    def test_evidence_read_finishing_after_new_prompt(self):
        self.enroll()
        evaluate = self.store._evaluate
        def delayed(s, x):
            result = evaluate(s, x)
            self.hook("UserPromptSubmit", prompt="please wait")
            return result
        self.store._evaluate = delayed
        self.stop(goal())
        self.assertEqual((self.d()["phase"], self.g()["candidate"]), ("active", None))

    def test_followup_stop_with_no_prompt_is_still_new_activity(self):
        self.enroll()
        self.stop(goal())
        self.stop(goal(), session_crons=[{}])
        self.now += 601
        self.assertEqual(self.why(), "suspended")
        self.assertFalse(self.g()["completed"])

    def test_only_a_validated_final_line_counts(self):
        self.enroll()
        self.stop(text="All done!")
        self.assertEqual((self.why(), self.g()["note"]["code"]), ("marker", "marker-none"))
        self.stop(text='Done\nWATCH_COMPLETE {"goal":"toy","checks":[]}')
        self.assertEqual(self.g()["note"]["missing"], ["rows"])
        (self.root / "proof.txt").write_text("rows=2\n")
        self.stop(goal())
        self.assertEqual((self.why(), self.g()["note"]["code"]), ("marker", "criterion"))
        (self.root / "proof.txt").write_text("rows=1\n")
        self.stop(goal())
        self.assertEqual(self.why(), "quiet")
        self.now += 601
        self.assertEqual(self.why(), "ready")

    def test_background_work_blocks(self):
        self.enroll()
        for fields, note in (({"background_tasks": [{"type": "shell"}]}, "background"), ({"session_crons": [{}]}, "scheduled"), ({"background_tasks": None}, "background-unknown")):
            self.stop(goal(), **fields)
            self.assertEqual(self.g()["note"]["code"], note)
            self.assertEqual(self.why(), "marker")
        self.store.rules(A, "toy", allow_background=True)
        self.stop(goal(), background_tasks=[{"type": "shell", "description": "dev server"}])
        self.assertEqual(self.why(), "quiet")

    def test_hook_continuation_needs_official_idle(self):
        self.enroll()
        self.stop(goal(), stop_hook_active=True)
        self.now += 601
        self.assertEqual(self.why(), "idle-unknown")
        self.assertEqual(self.why(agents={A: {"status": "busy"}}), "busy")
        self.assertEqual(self.why(agents={A: {"status": "idle"}}), "ready")

    def test_later_activity_suspends(self):
        self.enroll(goals=[goal(), goal("second", "two.txt")])
        self.stop(goal())
        first = self.g()["candidate"]["id"]
        self.hook("UserPromptSubmit", prompt="and the second?")
        self.assertEqual(self.why(), "suspended")
        self.stop(text="Still working on the second.")
        self.now += 601
        self.assertEqual(self.why(), "suspended")
        (self.root / "two.txt").write_text("rows=1\n")
        self.stop(goal("second", "two.txt"))
        self.now += 601
        self.assertEqual((self.why(), self.why(goal="second")), ("ready", "ready"))
        self.assertNotEqual(self.g()["candidate"]["id"], first)

    def test_changed_evidence_is_not_reinstated(self):
        self.enroll(goals=[goal(), goal("second", "two.txt")])
        self.stop(goal())
        self.hook("UserPromptSubmit", prompt="next")
        (self.root / "proof.txt").write_text("rows=1\nmore\n")
        (self.root / "two.txt").write_text("rows=1\n")
        self.stop(goal("second", "two.txt"))
        self.assertEqual(self.why(), "suspended")
        with self.problem("changed"): self.store.confirm(A, "toy")
        (self.root / "proof.txt").write_text("rows=1\n")
        self.store.confirm(A, "toy")
        self.assertEqual(self.why(), "quiet")

    def test_closing_keeps_the_completion(self):
        self.enroll(rules={"require_close": True})
        self.stop(goal())
        self.now += 601
        self.assertEqual(self.why(), "close")
        for reason in ("clear", "resume", "logout", "prompt_input_exit", "other"):
            self.hook("SessionEnd", reason=reason)
            self.assertEqual(self.why(), "ready", reason)
        self.hook("SessionStart", source="resume")
        self.assertEqual(self.why(), "close")

    def test_external_jobs(self):
        self.enroll(external=False, rules={"monitor": False})
        self.stop(goal())
        self.now += 601
        self.assertEqual(self.why(), "external")
        with self.problem("external"): self.store.monitor(A, "toy", True)
        self.store.configure(A, external=True)
        self.store.job(A, "sim", True)
        self.assertEqual(self.why(), "jobs")
        self.store.job(A, "sim", False)
        self.assertEqual(self.why(), "suspended")
        with self.problem("bad-job"): self.store.job(A, "sim", False)

    def test_deadline_disable_and_clock(self):
        self.enroll(rules={"hours": 1})
        self.stop(goal())
        self.now += 3601
        self.assertEqual(self.why(), "deadline")
        self.store.rules(A, "toy", hours=5)
        self.assertEqual(self.why(), "ready")
        self.now -= 7200
        self.assertEqual(self.why(), "clock")
        self.now += 7200
        self.store.disable(A, "toy")
        self.assertEqual(self.why(), "disabled")

    def test_reply_limits(self):
        self.enroll()
        self.stop(text="x" * w.MAX_FINAL + "\n" + w.marker(goal()))
        self.assertEqual(self.g()["note"]["code"], "reply-large")


class Tracking(Base):
    def test_unselected_sessions_leave_only_metadata(self):
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="confidential words", session_title="Fix parser"))
        self.stop(text="confidential reply")
        raw = b"".join(p.read_bytes() for p in (self.tmp / "state").iterdir() if p.is_file())
        self.assertFalse(b"confidential" in raw)
        with self.store.tx(False) as c: row = dict(c.execute("select * from seen").fetchone())
        self.assertEqual((row["title"], row["event"], row["cwd"]), ("Fix parser", "Stop", str(self.root)))

    def test_pick_code_with_editor_context(self):
        code = str(uuid.uuid4())
        self.hook("UserPromptSubmit", prompt=f"<ide_opened_file>notes.md</ide_opened_file>\nWATCH_PICK {code}\n")
        self.hook("UserPromptSubmit", B, prompt=f"What does WATCH_PICK {code} mean?")
        self.assertEqual([x["sid"] for x in self.store.picked(code)], [A])
        self.now += 1801
        self.assertEqual(self.store.picked(code), [])

    def test_goals_are_added_to_a_tracked_session(self):
        self.enroll()
        self.stop(goal())
        self.enroll(goals=[goal("second", "two.txt")])
        self.assertEqual(set(self.d()["goals"]), {"toy", "second"})
        self.assertIsNotNone(self.g()["candidate"])
        with self.problem("goal-exists"): self.enroll()
        other = self.tmp / "other"
        other.mkdir()
        with self.problem("other-project"): self.store.enroll(A, other, [goal("third")])
        self.store.disable(A, "toy")
        self.enroll()
        self.assertIsNone(self.g()["candidate"])

    def test_bad_enrolment(self):
        for code, kw in (("bad-session", {"s": "nope"}), ("bad-option", {"mode": "takeover"}), ("bad-option", {"model": "--yolo"}), ("bad-rule", {"rules": {"idle": 5}}),
                         ("bad-rule", {"rules": {"hours": 999}}), ("bad-rule", {"rules": {"review": "gui-queue"}}), ("no-goal", {"goals": []}), ("goal-exists", {"goals": [goal(), goal()]})):
            with self.subTest(kw), self.problem(code):
                if kw.get("goals") == []: self.store.enroll(A, self.root, [])
                else: self.enroll(**kw)
        with self.store.tx(False) as c: self.assertEqual(c.execute("select count(*) from sessions").fetchone()[0], 0)

    def test_announcement_is_factual_and_sent_when_needed(self):
        self.enroll()
        first = self.hook("SessionStart", source="startup")
        self.assertIn(w.marker(goal()), first)
        self.assertNotRegex(first, r"(?i)\b(you must|always|never|ignore)\b")
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="hi"))
        self.assertIsNone(self.hook("SessionStart", source="resume"))
        self.assertIsNotNone(self.hook("SessionStart", source="compact"))
        self.enroll(goals=[goal("second")])
        self.assertIn("second", self.hook("UserPromptSubmit", prompt="next"))
        many = [goal(f"g{i}", **{"goal": "x" * 3000}) for i in range(15)]
        self.enroll(goals=many)
        text = self.hook("UserPromptSubmit", prompt="next")
        self.assertLess(len(text), 10_000)

    def test_announcement_reaches_a_running_turn_once(self):
        flag = self.store.home / "notice"
        self.hook("UserPromptSubmit", prompt="start")
        self.store.enroll(A, self.root, [goal()], {}, {}, active=True)
        self.assertTrue(flag.exists())
        self.assertIsNone(self.hook("PostToolBatch", agent_id="sub"))
        self.assertIn("toy", self.hook("PostToolBatch"))
        self.assertFalse(flag.exists())
        self.assertIsNone(self.hook("PostToolBatch"))
        self.assertIsNotNone(self.d()["heard"])

    def test_no_announcement_when_switched_off(self):
        self.enroll(announce=False)
        self.assertIsNone(self.hook("SessionStart", source="startup"))

    def test_malformed_events(self):
        self.enroll()
        for x in (None, [], {}, {"hook_event_name": "Stop"}, {"hook_event_name": "Stop", "session_id": A.upper()}, {"hook_event_name": "PreCompact", "session_id": A}):
            self.assertIsNone(self.store.hook(x))
        self.hook("Stop", last_assistant_message=17)
        self.hook("StopFailure", error=["x"])
        self.assertEqual(self.d()["phase"], "error")

    def test_forget_and_pause(self):
        self.enroll()
        self.enroll(B)
        self.assertEqual(self.store.pause_all(), {"paused": 2})
        self.assertFalse(self.g()["monitor"])
        self.store.forget(A)
        with self.problem("untracked"): self.store.get(A)
        self.assertEqual(self.store.history(A), [])

    def test_library(self):
        self.store.save_goal(self.root, goal())
        with self.problem("goal-exists"): self.store.save_goal(self.root, goal())
        self.store.save_goal(self.root, goal(title="Toy"), replace=True)
        self.assertEqual([x["spec"]["title"] for x in self.store.goals(self.root)], ["Toy"])
        self.enroll()
        with self.problem("project-busy"): self.store.drop_project(str(self.root))
        self.store.disable(A)
        with self.problem("project-busy"): self.store.drop_project(str(self.root))
        self.store.forget(A)
        self.store.drop_project(str(self.root))


class Quota(Base):
    def test_near_limit_checkpoint_without_marker_and_cannot_arm_itself(self):
        self.enroll(mode="managed")
        msg = "当前用量快到上限，我先清点成果。\n已完成：核对目标。\n剩余任务：生成报告。"
        self.stop(text=msg)
        self.assertEqual(self.d()["incident"]["cause"], "suspected")
        self.assertFalse(self.g()["completed"])
        self.assertIsNone(self.g()["candidate"])
        self.hook("SessionEnd")
        self.reading(five=100)
        self.now += 3600 + w.GRACE
        self.reading()
        self.assertEqual((self.why("resume"), self.why()), ("no-reset", "quota"))
        with self.problem("no-incident"): self.store.arm(A, "5h", self.now + 60)
        self.hook("UserPromptSubmit")
        self.stop(goal())
        self.assertTrue(self.g()["completed"])
        self.assertIsNone(self.d()["incident"])

    def test_near_limit_needs_a_checkpoint_and_unfinished_work(self):
        msg = "当前用量快到上限，我先停在这里。剩余任务：测试。"
        self.assertTrue(w.suspected_checkpoint(msg))
        self.assertTrue(w.suspected_checkpoint("**本周额度接近上限**\n阶段总结\n下一步是检查。"))
        for line in ("当前用量快到上限。", "当前用量快到上限，我先停在这里。", "当前用量快到上限。剩余任务：测试。",
                     "当前用量快到上限。阶段总结，下一步我继续工作。", "示例：\n" + msg,
                     "> " + msg, "~~~\n" + msg + "\n~~~", "如果" + msg, "已完成：测试。剩余任务：报告。"):
            self.assertFalse(w.suspected_checkpoint(line), line)

    def test_later_formal_limit_preserves_pending_decisions(self):
        for s, ask in ((A, "是否要推送？"), (B, "")):
            self.enroll(s, mode="managed")
            self.stop(s=s, text="当前用量快到上限，我先停在这里。剩余任务：检查。" + ask)
            self.limit(s)
            self.hook("SessionEnd", s)
            self.assertEqual(self.d(s)["incident"]["cause"], "limit")
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        self.reading()
        self.assertEqual(self.why("resume", s=A), "busy")
        self.assertEqual(self.why("resume", s=B), "ready")

    def test_late_notifications_preserve_provenance_without_creating_a_stop(self):
        self.enroll(mode="managed")
        self.store.hook({"session_id": A, "hook_event_name": "Notification", "notification_type": "quota_auto_resume_fired",
                         "message": "private text"}, client="claude-vscode")
        self.assertEqual(self.store.history(A)[-1]["detail"], {"type": "quota_auto_resume_fired", "unmatched": True,
                                                             "watcher": False, "client": "claude-vscode"})
        self.assertEqual(self.why("resume"), "no-incident")
        self.hook("Notification", notification_type="idle_prompt")
        self.assertEqual(self.store.history(A)[-1]["detail"]["type"], "quota_auto_resume_fired")

    def test_late_checkpoint_preserves_official_stop_and_blocks_approval(self):
        self.enroll(mode="managed")
        self.limit()
        self.stop(text="本次用量已到上限，我先停在这里。是否推送？")
        self.hook("SessionEnd")
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        self.reading()
        self.assertEqual(self.d()["incident"]["cause"], "limit")
        self.assertEqual(self.why("resume"), "busy")

    def test_stale_after_sleep_cannot_be_turned_into_an_automatic_launch(self):
        self.closed()
        self.now = self.d()["incident"]["reset_at"] + 3600
        self.hook("Notification", notification_type="quota_auto_resume_stale")
        self.reading()
        self.assertEqual(self.why("resume"), "native-off")
        with self.problem("no-incident"): self.store.arm(A, "5h", self.now + 60)
        self.hook("UserPromptSubmit")
        self.stop(goal())
        self.assertTrue(self.g()["completed"])

    def test_reported_quota_without_marker_needs_two_readings(self):
        self.enroll(mode="managed")
        self.stop(text="本次用量已到上限，我先停在这里。")
        self.hook("SessionEnd")
        self.assertFalse(self.g()["completed"])
        self.assertIsNone(self.g()["candidate"])
        self.assertEqual((self.why(), self.why("resume")), ("quota", "no-reset"))
        self.reading(five=100)
        self.assertEqual(self.why("resume"), "grace")
        self.now += 3600 + w.GRACE
        self.assertEqual(self.why("resume"), "unconfirmed")
        self.reading()
        self.assertEqual(self.why("resume"), "ready")

    def test_no_retroactive_corroboration_of_an_early_checkpoint(self):
        for s in (A, B):
            self.enroll(s, mode="managed")
            self.stop(s=s, text="你的额度已经用完，我停在这里。")
            self.hook("SessionEnd", s)
            if s == A: self.reading(five=99)
        self.now += 901
        self.reading(week=100)
        self.now += 86400 + w.GRACE
        self.reading()
        for s in (A, B):
            self.assertEqual(self.why("resume", s=s), "no-reset")

    def test_checkpoint_pending_approval_or_handoff_never_resumes(self):
        for s, wait in ((A, "请你确认后再继续。"), (B, "请让 Codex 先跑一遍。"), (C, "Shall I push?")):
            self.enroll(s, mode="managed")
            self.stop(s=s, text="你的额度已经用完，我到此为止。"+wait)
            self.hook("SessionEnd", s)
            with self.problem("busy"): self.store.arm(s, "5h", self.now + 60)
        self.reading(five=100)
        self.now += 3600 + w.GRACE
        self.reading()
        for s in (A, B, C): self.assertEqual(self.why("resume", s=s), "busy")

    def test_prose_is_not_a_reset_time_or_a_quoted_example(self):
        self.assertTrue(w.reported_limit("**Stopped at your 5-hour limit** · resets at 00:20"))
        msg = "本次用量已到上限，我先停在这里。"
        for text in ("如果" + msg, "> " + msg, "例子：" + msg, "示例：\n" + msg, "“" + msg + "”", "```\n"+msg+"\n```",
                     "当前用量快到上限，我先停在这里。", "The usage report looks good."):
            self.assertFalse(w.reported_limit(text), text)
        self.enroll(mode="managed")
        self.stop(text="Stopped at your 5-hour limit · resets at 00:20")
        self.assertIsNone(self.d()["incident"]["reset_at"])
        self.hook("UserPromptSubmit", prompt="already handled")
        self.stop(goal())
        self.assertIsNone(self.d()["incident"])
        self.assertTrue(self.g()["completed"])

    def test_managed_retry_repeats_goals_if_first_turn_never_reached_model(self):
        self.closed()
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        self.reading()
        q, _ = self.store.claim(A, "resume")
        self.assertEqual(self.store.begin(q), A)
        self.assertIn(w.marker(goal()), self.hook("SessionStart", source="resume", owner=q.id))
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="resume", owner=q.id))

    def test_open_session_is_not_closed_on_one_missed_poll(self):
        self.closed()
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        self.reading()
        self.store.reap({A: {"status": "idle"}})
        self.store.reap({})
        self.assertEqual(self.why("resume", agents={}), "open")
        self.now += 21
        self.store.reap({})
        self.assertEqual(self.why("resume", agents={}), "ready")

    def test_competing_resumes_recheck_shared_limits_before_launch(self):
        self.closed()
        self.enroll(B, mode="managed")
        self.limit(B)
        self.hook("SessionEnd", B)
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        self.reading()
        first, second = [self.store.claim(s, "resume")[0] for s in (A, B)]
        self.assertEqual(self.store.begin(first), A)
        self.assertIsNone(self.store.begin(second))
        self.assertFalse(self.d(B)["lease"])
        self.assertEqual(self.why("resume", s=B), "running")

    def test_never_write_to_a_session_reopened_after_the_claim(self):
        self.closed(when_open="fork")
        self.now = self.d()["incident"]["reset_at"] + w.NATIVE_FIRST
        self.reading()
        q, _ = self.store.claim(A, "resume", agents={})
        self.assertIsNone(self.store.begin(q, {A: {"status": "idle"}}))
        self.assertFalse(self.d()["lease"])

    def closed(self, **options):
        self.enroll(mode="managed", **options)
        self.hook("UserPromptSubmit", prompt="go")
        self.limit()
        self.hook("SessionEnd", reason="other")

    def test_five_hour_reset(self):
        self.closed()
        reset = dt.datetime(2026, 12, 22, 15, 45).timestamp()
        self.assertEqual((self.d()["incident"]["reset_at"], self.d()["incident"]["kind"]), (reset, "five_hour"))
        self.assertEqual(self.why("resume"), "grace")
        self.now = reset + w.GRACE
        self.assertEqual(self.why("resume"), "unconfirmed")
        self.reading()
        self.assertEqual(self.why("resume"), "ready")

    def test_weekly_reset_outlives_the_goal_deadline(self):
        self.enroll(mode="managed", rules={"hours": 24})
        self.limit(text="You've hit your weekly limit · resets Mon 12:00am")
        self.hook("SessionEnd", reason="other")
        reset = dt.datetime(2026, 12, 28).timestamp()
        self.assertEqual(self.d()["incident"]["kind"], "seven_day")
        self.assertGreaterEqual(self.g()["deadline"], reset + 86400)
        self.now = reset + w.GRACE + 1
        self.reading()
        self.assertEqual(self.why("resume"), "ready")

    def test_reading_moves_the_wait(self):
        self.closed()
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        self.reading(five=3, week=100, week_reset=2 * 86400)
        inc = self.d()["incident"]
        self.assertEqual((inc["kind"], inc["reset_at"], self.why("resume")), ("seven_day", self.now + 2 * 86400, "grace"))

    def test_early_reading_never_shortens(self):
        self.closed()
        before = self.d()["incident"]["reset_at"]
        self.reading(five=20)
        self.assertEqual(self.d()["incident"]["reset_at"], before)
        self.assertEqual(self.why("resume"), "grace")

    def test_plain_429_is_transient(self):
        self.enroll(mode="managed")
        self.limit(text="API Error: Rate limit reached")
        self.hook("SessionEnd", reason="other")
        self.assertEqual(self.why("resume"), "no-reset")
        self.reading()
        self.assertEqual(self.d()["incident"]["kind"], "transient")
        self.now += w.GRACE
        self.assertEqual(self.why("resume"), "ready")

    def test_failed_or_partial_readings_never_authorize_launch(self):
        self.closed()
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        for _ in range(3):
            self.assertEqual(self.why("resume"), "unconfirmed")
            self.store.usage_failed("client-timeout")
        self.assertEqual(self.why("resume"), "unconfirmed")
        self.store.usage_reading({"seven_day": {"used": 70, "resets_at": self.now + 86400}})
        self.assertEqual(self.why("resume"), "unconfirmed")
        self.store.usage_reading({"five_hour": {"used": 100, "resets_at": None}})
        self.assertEqual(self.why("resume"), "unconfirmed")
        self.reading()
        self.store.usage_failed("usage-model-call")
        self.assertEqual(self.why("resume"), "ready")

    def test_open_sessions(self):
        self.enroll(mode="managed")
        self.limit()
        live = {A: {"status": "idle"}}
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        self.reading()
        self.assertEqual(self.why("resume", agents=live), "open")
        self.store.configure(A, when_open="fork")
        self.assertEqual(self.why("resume", agents=live), "native-first")
        self.now += w.NATIVE_FIRST
        self.assertEqual(self.why("resume", agents={A: {"status": "busy"}}), "busy")
        self.assertEqual(self.why("resume"), "open")            # unknown is not "idle"
        self.assertEqual(self.why("resume", agents=live), "ready")

    def test_observed_and_finished_sessions_are_left_alone(self):
        self.enroll()
        self.limit()
        self.assertEqual(self.why("resume"), "observe")
        self.enroll(B, mode="managed")
        self.stop(goal(), s=B)
        self.limit(B)
        self.assertEqual(self.why("resume", s=B), "goals-done")

    def test_user_and_native_progress(self):
        self.closed()
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        self.reading()
        self.hook("UserPromptSubmit", prompt="continue")
        self.assertEqual(self.why("resume"), "native")
        first = self.d()["incident"]["id"]
        self.limit(text="You've hit your session limit · resets 8:45pm")
        self.assertNotEqual(self.d()["incident"]["id"], first)
        self.hook("Notification", notification_type="quota_auto_resume_fired")
        self.assertEqual(self.why("resume"), "native")
        self.stop(text="moved on")
        self.assertIsNone(self.d()["incident"])
        self.assertEqual(self.d()["recovery"]["status"], "native-turn-ended")

    def test_native_wait_switched_off(self):
        self.enroll(mode="managed")
        self.limit()
        self.hook("Notification", notification_type="quota_auto_resume_disabled")
        self.hook("SessionEnd", reason="other")
        self.assertEqual(self.why("resume"), "native-off")
        with self.problem("bad-time"): self.store.arm(A, "5h", self.now - 60)
        self.store.arm(A, "5h", self.now + 60)
        self.assertEqual(self.why("resume"), "grace")

    def run_once(self, s=A, outcome=False):
        q, why = self.store.claim(s, "resume")
        self.assertIsNone(why)
        self.assertEqual(self.store.begin(q), s)
        self.store.release(s, q.id, success=outcome)
        self.store.finish(q, "partial", {})
        return q

    def test_caps(self):
        self.closed()
        for n in range(3):
            self.now += 5 * 3600
            self.reading()
            self.assertEqual(self.why("resume"), "ready", n)
            self.run_once()
            self.limit(text="You've hit your session limit · resets " + dt.datetime.fromtimestamp(self.now + 1800).strftime("%I:%M%p"))
        self.now += 5 * 3600
        self.reading()
        self.assertEqual(self.why("resume"), "resume-cap")
        self.enroll(B, mode="managed")
        self.limit(B, text="You've hit your session limit · resets " + dt.datetime.fromtimestamp(self.now + 1800).strftime("%I:%M%p"))
        self.hook("SessionEnd", B, reason="other")
        self.store.limits(resume_per_day=3)
        self.now += 10 * 3600
        self.reading()
        self.assertEqual(self.why("resume", s=B), "ready")      # the first run is more than a day old by now
        self.store.limits(resume_per_day=2)
        self.assertEqual(self.why("resume", s=B), "budget")

    def test_spacing_running_and_cooldown(self):
        for s in (A, B, C):
            self.enroll(s, mode="managed")
            self.limit(s)
            self.hook("SessionEnd", s, reason="other")
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        self.reading()
        q, _ = self.store.claim(A, "resume")
        self.store.begin(q)
        self.assertEqual(self.why("resume", s=B), "running")
        self.limit(A, text="You've hit your weekly limit · resets Mon 12:00am", owner=q.id)
        self.store.release(A, q.id, success=False)
        self.store.finish(q, "partial", {})
        self.assertEqual(self.why("resume", s=B), "cooldown")
        self.store.put("cooldown", None)
        self.assertEqual(self.why("resume", s=B), "spacing")
        self.now += 601
        self.assertEqual(self.why("resume", s=B), "ready")
        self.reading(five=100)
        self.assertIn(self.why("resume", s=C), ("grace", "used-up"))

    def test_limit_validation(self):
        for bad in ({"resume_per_day": 999}, {"nope": 1}, {"wrap_five_hour": "90"}, {"broad_read": 2}):
            with self.subTest(bad), self.problem("bad-limit"): self.store.limits(**bad)

    def test_stream_events_only_from_our_run(self):
        self.closed()
        self.now = self.d()["incident"]["reset_at"] + w.GRACE
        self.reading()
        q, _ = self.store.claim(A, "resume")
        self.store.begin(q)
        x = {"type": "rate_limit_event", "session_id": A, "rate_limit_info": {"status": "rejected", "rateLimitType": "seven_day", "resetsAt": self.now + 86400,
             "unifiedWindows": {"five_hour": {"utilization": .5, "resetsAt": self.now + 3600}, "seven_day": {"utilization": 1.0, "resetsAt": self.now + 86400}, "odd": {"utilization": "x"}}}}
        self.assertFalse(self.store.rate_event(x, A, "someone"))
        self.assertFalse(self.store.rate_event(x | {"session_id": B}, A, q.id))
        self.assertTrue(self.store.rate_event(x, A, q.id))
        self.assertEqual(self.store.meta("usage")["windows"]["seven_day"]["used"], 100)
        self.limit(owner=q.id, text="API Error: Rate limit reached")
        self.assertEqual(self.d()["incident"]["reset_at"], self.now + 86400)


class WrapUp(Base):
    def test_note_once_per_window_and_resume_after_reset(self):
        self.enroll(mode="managed")
        self.hook("UserPromptSubmit", prompt="go")
        self.reading(five=89)
        self.assertFalse((self.store.home / "notice").exists())
        self.reading(five=91, five_reset=1800)
        self.assertTrue((self.store.home / "notice").exists())
        note = self.hook("PostToolBatch")
        self.assertIn("91%", note)
        self.assertIn("5-hour", note)
        self.assertIsNone(self.hook("PostToolBatch"))
        self.reading(five=93, five_reset=1800)
        self.assertIsNone(self.hook("PostToolBatch"))
        reset = self.now + 1800
        self.stop(text="Checkpoint: parser done, next step is the tests.")
        inc = self.d()["incident"]
        self.assertEqual((inc["cause"], self.d()["phase"], inc["reset_at"]), ("wrapup", "quota", reset))
        self.hook("SessionEnd", reason="other")
        self.reading(five=92, five_reset=1800)
        self.assertEqual(self.why("resume"), "grace")
        self.now = reset + w.GRACE
        self.reading(five=0)
        self.assertEqual(self.why("resume"), "ready")
        self.assertFalse((self.store.home / "notice").exists())

    def test_weekly_note_and_finished_goals(self):
        self.enroll(mode="managed")
        self.reading(five=99, week=96)
        self.assertEqual(self.store.meta("wrap")["window"], "seven_day")
        self.assertIn("weekly", self.hook("UserPromptSubmit", prompt="go"))
        self.stop(goal())
        self.assertIsNone(self.d()["incident"])

    def test_switches(self):
        self.enroll(wrapup=False, announce=False)
        self.reading(five=95)
        self.assertIsNone(self.hook("PostToolBatch"))
        self.store.limits(wrap_five_hour=100)
        self.reading(five=95)
        self.assertIsNone(self.store.meta("wrap"))


class Runs(Base):
    def ready(self, s=A, **options):
        self.enroll(s, mode="managed", **options)
        self.limit(s, "You've hit your 5-hour limit · resets " + dt.datetime.fromtimestamp(self.now + 3600).strftime("%H:%M"))
        self.hook("SessionEnd", s, reason="other")
        self.now = self.d(s)["incident"]["reset_at"] + w.GRACE
        self.reading()

    def test_claim_is_exclusive_and_begin_checks_again(self):
        self.ready()
        q, why = self.store.claim(A, "resume")
        self.assertEqual((why, q.how), (None, "resume"))
        self.assertEqual(self.store.claim(A, "resume")[1]["code"], "claimed")
        self.hook("UserPromptSubmit", prompt="I am back")
        self.assertIsNone(self.store.begin(q))
        with self.store.tx(False) as c: self.assertEqual(c.execute("select count(*) from actions").fetchone()[0], 0)

    def test_foreign_activity_during_our_run(self):
        self.ready()
        q, _ = self.store.claim(A, "resume")
        self.store.begin(q)
        self.hook("UserPromptSubmit", owner=q.id, prompt="resume text")
        self.assertFalse(self.d()["conflict"])
        self.hook("UserPromptSubmit", prompt="typed elsewhere")
        self.assertTrue(self.d()["conflict"])
        self.stop(goal(), owner=q.id)
        self.now += 601
        self.assertEqual(self.why(), "conflict")
        self.store.release(A, q.id, success=True)
        self.assertEqual((self.d()["host"], self.d()["conflict"]), ("open", False))

    def test_completion_counts_only_after_a_successful_exit(self):
        for ok, want in ((True, True), (False, False)):
            s = A if ok else B
            self.ready(s)
            q, _ = self.store.claim(s, "resume")
            self.store.begin(q)
            self.stop(goal(), s=s, owner=q.id)
            self.now += 601
            self.assertEqual(self.why(s=s), "result")
            self.store.release(s, q.id, success=ok)
            self.store.finish(q, "recovered", {})
            self.assertEqual(self.g(s=s)["completed"], want)
            self.assertEqual(self.why(s=s), "ready" if ok else "marker")
            self.now += 6 * 3600

    def test_copy_takes_the_goals_and_can_be_undone(self):
        self.enroll(mode="managed", when_open="fork")
        self.limit()
        self.now = self.d()["incident"]["reset_at"] + w.NATIVE_FIRST
        self.reading()
        live = {A: {"status": "idle"}}
        q, why = self.store.claim(A, "resume", agents=live)
        self.assertEqual((why, q.how), (None, "fork"))
        child = self.store.begin(q, live)
        self.assertNotEqual(child, A)
        self.assertEqual((self.d(child)["parent"], self.d(child)["lease"], self.g(s=child)["monitor"]), (A, q.id, True))
        self.assertEqual((self.d()["child"], self.g()["enabled"], self.why()), (child, False, "disabled"))
        self.assertIn(child, self.hook("UserPromptSubmit", prompt="hello again"))
        self.store.undo(q, child)
        self.assertEqual((self.g()["enabled"], self.g()["monitor"], self.d()["child"]), (True, True, None))
        self.assertIsNotNone(self.d()["incident"])
        with self.problem("untracked"): self.store.get(child)

    def test_undo_same_session(self):
        self.ready()
        q, _ = self.store.claim(A, "resume")
        self.store.undo(q, self.store.begin(q))
        self.assertEqual((self.d()["lease"], self.d()["phase"], self.why("resume")), (None, "quota", "claimed"))

    def test_reaping(self):
        self.ready()
        q, _ = self.store.claim(A, "resume")
        self.store.begin(q)
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        self.store.update(A, "test", lambda d, t: d.update(pids=[gone.pid]))
        with self.store.tx() as c: c.execute("update actions set body=json_set(body,'$.pid',?)", (gone.pid,))
        self.store.reap({A: {"status": "busy", "name": "Parser"}})
        self.assertEqual((self.d()["lease"], self.d()["title"]), (q.id, "Parser"))      # the official list still shows it
        self.now += 61
        self.store.reap({})
        self.assertIsNone(self.d()["lease"])
        with self.store.tx(False) as c: self.assertEqual(c.execute("select status from actions").fetchone()[0], "uncertain")

    def test_closed_terminal_keeps_a_validated_completion(self):
        self.enroll(mode="managed")
        token = self.store.lease(A)
        self.stop(goal(), owner=token)
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        self.store.update(A, "test", lambda d, t: d.update(pids=[gone.pid]))
        self.store.reap({})
        self.assertEqual((self.d()["lease"], self.d()["phase"], self.g()["completed"]), (None, "closed", True))
        self.now += 601
        self.assertEqual(self.why(), "ready")

    def test_names(self):
        self.enroll()
        self.hook("SessionStart", source="startup", session_title="Parser")
        self.assertEqual(self.d()["title"], "Parser")
        self.store.reap({A: {"name": "session-7"}})
        self.assertEqual(self.d()["title"], "session-7")
        self.store.configure(A, title="我的名字")          # a name the user chose stays
        self.hook("UserPromptSubmit", prompt="x", session_title="Parser")
        self.store.reap({A: {"name": "session-8"}})
        self.assertEqual(self.d()["title"], "我的名字")
        self.store.configure(A, title=None)
        self.store.reap({A: {"name": "session-8"}})
        self.assertEqual(self.d()["title"], "session-8")

    def test_closing_seen_in_the_official_list(self):
        self.enroll(rules={"require_close": True})
        self.stop(goal())
        self.store.reap({A: {"status": "idle", "name": None}})
        self.now += 601
        self.assertEqual(self.why(agents={A: {"status": "idle"}}), "close")
        self.store.reap(None)
        self.store.reap({})
        self.assertEqual(self.d()["host"], "open")
        self.now += 21
        self.store.reap({})
        self.assertEqual(self.why(agents={}), "ready")

    def test_managed_lease(self):
        self.enroll()
        with self.problem("not-managed"): self.store.lease(A)
        self.store.configure(A, mode="managed")
        token = self.store.lease(A)
        with self.problem("owner"): self.store.lease(A)
        with self.problem("owner"): self.store.release(A, "other")
        with self.problem("owner"): self.store.forget(A)
        self.store.release(A, token, known=False)
        self.assertEqual(self.d()["lease"], token)

    def test_stop_request(self):
        self.ready()
        q, _ = self.store.claim(A, "resume")
        with self.problem("not-running"): self.store.stop("non-existent")
        self.store.begin(q)
        self.assertFalse(self.store.stopping(q.id))
        self.store.stop(q.id)
        self.assertTrue(self.store.stopping(q.id))

    def test_runner_lease_and_notifications(self):
        self.assertTrue(self.store.runner("one")[0])
        self.assertFalse(self.store.runner("two")[0])
        self.now += 101
        self.assertTrue(self.store.runner("two")[0])
        self.store.leave("one")
        self.assertFalse(self.store.runner("one")[0])
        self.assertEqual([self.store.ack("incident"), self.store.ack("incident")], [True, False])


class Reviews(Base):
    def claim(self, name="toy"):
        q, why = self.store.claim(A, "review", name)
        self.assertIsNone(why)
        self.assertEqual(self.store.begin(q), A)
        return q

    def finished(self, **kw):
        self.enroll(**kw)
        self.stop(goal())
        self.now += 601

    def test_complete_ends_the_goal(self):
        self.finished()
        q = self.claim()
        self.assertEqual(self.store.claim(A, "review", "toy")[1]["code"], "claimed")
        self.store.finish(q, "reviewed", {}, "complete")
        self.assertEqual((self.why(), self.g()["monitor"]), ("finished", False))
        self.hook("UserPromptSubmit", prompt="more")
        self.assertEqual(self.why(), "finished")

    def test_rework_needs_new_evidence(self):
        self.finished()
        self.store.finish(self.claim(), "reviewed", {}, "rework")
        self.assertEqual(self.why(), "same")
        self.hook("UserPromptSubmit", prompt="fix it")
        self.stop(goal())
        self.now += 601
        self.assertEqual(self.why(), "same")
        (self.root / "proof.txt").write_text("rows=1\nfixed\n")
        self.stop(goal())
        self.now += 601
        self.store.finish(self.claim(), "reviewed", {}, "rework")
        (self.root / "proof.txt").write_text("rows=1\nfixed again\n")
        self.stop(goal())
        self.now += 601
        self.store.finish(self.claim(), "reviewed", {}, "rework")
        (self.root / "proof.txt").write_text("rows=1\nand again\n")
        self.stop(goal())
        self.now += 601
        self.assertEqual(self.why(), "attempts")
        self.store.retry(A, "toy")
        self.assertEqual(self.why(), "ready")

    def test_passing_failures_are_tried_again_later(self):
        self.finished()
        for wait in (300, 900):
            self.store.finish(self.claim(), "failed", {}, again=300)
            self.assertEqual(self.why(), "again")
            self.now += wait
        self.store.finish(self.claim(), "failed", {}, again=300)
        self.assertEqual(self.why(), "claimed")
        self.store.retry(A, "toy")
        self.assertEqual(self.why(), "ready")

    def test_shared_brakes(self):
        names = ["a", "b", "c", "d"]
        self.enroll(goals=[goal(n) for n in names])
        self.stop(*map(goal, names))
        self.now += 601
        first = self.claim("a")
        self.claim("b")
        self.assertEqual(self.why(goal="c"), "running")
        self.store.finish(first, "reviewed", {}, "wait")
        self.assertEqual(self.why(goal="c"), "ready")
        self.store.limits(review_per_day=2)
        self.assertEqual(self.why(goal="c"), "budget")
        self.store.limits(review_per_day=24)
        self.store.put("codex_cooldown", {"until": self.now + 60})
        self.assertEqual(self.why(goal="c"), "cooldown")

    def test_review_of_previous_turn_does_not_close_the_new_turn(self):
        self.finished()
        q = self.claim()
        self.hook("UserPromptSubmit", prompt="one more thing")
        self.store.finish(q, "reviewed", {}, "complete")
        self.assertIsNone(self.g()["finished"])
        self.assertEqual(self.why(), "suspended")
        self.assertEqual(self.store.history(A)[-1]["detail"]["status"], "reviewed")
        self.assertEqual(self.g()["pending_review"]["verdict"], "complete")
        self.stop(goal())
        self.assertTrue(self.g()["finished"])

    def test_file_changed_during_review(self):
        self.finished()
        q = self.claim()
        (self.root / "proof.txt").write_text("rows=1\nnew change\n")
        self.assertEqual(self.store.finish(q, "reviewed", {}, "complete"), "hold")
        self.assertIsNone(self.g()["finished"])
        self.assertEqual(self.why(), "suspended")

    def test_pausing_rechecking_limits_and_reaping_a_reservation(self):
        self.finished()
        q, _ = self.store.claim(A, "review", "toy")
        self.store.pause_all()
        self.assertIsNone(self.store.begin(q))
        self.assertEqual(self.store.claim(A, "review", "toy", automatic=True)[1]["code"], "disabled")
        self.store.monitor(A, "toy", True)
        q, _ = self.store.claim(A, "review", "toy")
        self.store.limits(review_per_day=0)
        self.assertIsNone(self.store.begin(q))
        self.store.limits(review_per_day=1)
        q, _ = self.store.claim(A, "review", "toy")
        with self.store.tx() as c: c.execute("update actions set body=json_set(body,'$.pid',0)")
        self.now += 61
        self.store.reap({})
        self.assertEqual(self.why(), "ready")
        self.assertIsNone(self.store.begin(q))

    def test_review_parallel_limit_after_two_claims(self):
        self.store.limits(review_parallel=1)
        self.enroll(goals=[goal(), goal("two")])
        self.stop(goal(), goal("two"))
        self.now += 601
        first, second = [self.store.claim(A, "review", name)[0] for name in ("toy", "two")]
        self.assertEqual(self.store.begin(first), A)
        self.assertIsNone(self.store.begin(second))
        self.assertEqual(self.why(goal="two"), "running")


class Storage(Base):
    OLD = """create table sessions (sid text primary key, version integer not null, body text not null);
             create table actions (id text primary key, sid text, action text, bucket text, status text, ts real, body text, unique(sid,action,bucket));
             create table events (n integer primary key, sid text, ts real, event text, detail text);
             create table picks (code text, sid text, cwd text, ts real, primary key(code,sid,cwd));"""

    def test_upgrade_from_04(self):
        from concurrent.futures import ThreadPoolExecutor
        home = self.tmp / "old"
        home.mkdir()
        body = dict(root=str(self.root), goal=goal() | {"review_files": []}, mode="managed", review="cli", idle=60, deadline=T0 + 9999, claude_model="haiku", pending_result=False,
                    goal_file="goal.json", last=T0, phase="quota", external=True, jobs={}, quota_signals={}, completed_once=True, last_recovery=None, gui_thread=None, host="closed",
                    lease=None, conflict=False, require_close=True, enabled=True, incident=dict(id="i" * 32, seen=T0, native=None, native_seen=False, reset_observed=None,
                    reset_at=T0 + 60, kind="five_hour", manual_attempt=False, progress=False), candidate=dict(response="ok", hashes={"proof.txt": "0"}, summary="s", since=T0, id="c" * 32))
        c = sqlite3.connect(home / "watch.db")
        c.executescript(self.OLD)
        c.execute("insert into sessions values(?,?,?)", (A, 4, json.dumps(body)))
        c.execute("insert into actions values(?,?,?,?,?,?,?)", ("a" * 32, A, "review", "final", "reviewed", T0, "{}"))
        c.commit()
        c.close()
        ready = threading.Barrier(4)
        def opened():
            ready.wait()
            w.Store(home, lambda: self.now)
        with ThreadPoolExecutor(max_workers=4) as pool:
            workers = [pool.submit(opened) for _ in range(4)]
            for worker in workers: worker.result()
        st = w.Store(home, lambda: self.now)
        d = st.get(A)[1]
        g = d["goals"]["toy"]
        self.assertEqual((d["model"], d["phase"], d["incident"]["cause"], d["announce"]), ("haiku", "quota", "limit", False))
        self.assertEqual((g["completed"], g["require_close"], g["reviewed"]["status"], g["candidate"]["response"], g["monitor"]), (True, True, "reviewed", "ok", False))
        self.assertTrue((home / "watch.db.v0.bak").exists())
        self.assertEqual(st.review_gate(d, g, A, T0 + 100)["code"], "same")
        with contextlib.closing(sqlite3.connect(home / "watch.db.v0.bak")) as old: self.assertIn("completed_once", old.execute("select body from sessions").fetchone()[0])

    def test_newer_state_is_refused(self):
        with contextlib.closing(sqlite3.connect(self.store.db)) as c: c.execute("pragma user_version=99")
        with self.problem("newer-state"): w.Store(self.store.home)

    def test_private_files(self):
        if os.name == "nt": return
        self.assertEqual(self.store.db.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.home.stat().st_mode & 0o777, 0o700)

    def test_parallel_hooks_and_claims(self):
        self.enroll()
        self.stop(goal())
        code = ("import sys,json; sys.path.insert(0,%r); import watch_core as w\n"
                "st=w.Store(%r, lambda: %r)\n"
                "for i in range(5): st.hook({'hook_event_name':'SessionStart','session_id':%r,'cwd':'/x','source':'resume'})\n"
                "q,why=st.claim(%r,'review','toy'); print('won' if q else why['code'])") % (str(HERE), str(self.store.home), self.now + 700, A, A)
        kids = [subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(12)]
        out = [k.communicate(timeout=60) for k in kids]
        self.assertEqual([e for _, e in out if e], [])
        self.assertLessEqual(sum(o.strip() == "won" for o, _ in out), 1)
        self.assertEqual(sum(x["event"] == "SessionStart" for x in self.store.history(A)), 60)

    def test_error_log_is_bounded_and_silent_about_content(self):
        for _ in range(900): w.log_hook_error(self.store.home, ValueError("private words"), "Stop")
        log = self.store.home / "hook-errors.log"
        self.assertLess(log.stat().st_size, 70_000)
        self.assertNotIn("private", log.read_text())


if __name__ == "__main__": unittest.main()
