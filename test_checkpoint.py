"""Synthetic replies and fake gateway only. No installed client or real account."""
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import judge_gateway as gateway
import watch_core as core
import watch_run as run
from test_watch import Base, A, goal
from test_gateway import Wire, AN, OA

NEAR = "当前用量快到上限，我先停在这里。已完成排查，剩下两项待恢复后继续。"
CONFIG = {"provider": "openai", "base": "https://gateway.invalid", "model": "fixture"}


class Checkpoint(Base):
    def start(self, text=NEAR, minimum=75, **kwargs):
        self.store.put("judge", CONFIG)
        self.enroll(mode="managed", when_open="idle", checkpoint_score=minimum, **kwargs)
        self.stop(text=text)
        self.live = {A:dict(pid=45, startedAt=42, status="idle", cwd=str(self.root), kind="interactive")}
        self.store.reap(self.live)
        return self.d()["incident"]

    def assess(self, value=82):
        with patch.object(gateway, "checkpoint", return_value=value):
            return run.assess_checkpoint(self.store, A, self.d()["incident"]["id"], CONFIG)

    def recovered(self):
        self.reading(five=100)
        self.now += 4300
        self.reading()
        return self.why("resume", agents=self.live)

    def test_validated_marker_is_never_sent_to_checkpoint_gateway(self):
        self.assertIsNone(self.start(NEAR+"\n"+core.marker(goal())))
        self.assertTrue(self.g()["completed"])
        self.assertNotIn(NEAR, json.dumps(run.overview(self.store), ensure_ascii=False))

    def test_partial_without_marker(self):
        self.assertEqual(self.start()["cause"],"suspected")
        self.assertTrue(self.assess(75))
        self.assertEqual(self.recovered(), "ready")
        self.store.configure(A, when_open="fork")
        self.assertEqual(self.why("resume", agents=self.live), "open")

    def test_new_stop_bypasses_recent_cache_once(self):
        self.reading()
        self.now += 1
        self.start()
        def due():
            return run.usage_due(self.store.meta("usage"), core.LIMITS, [self.d()], self.now)
        self.assertEqual(due(), "checkpoint")
        self.assertTrue(self.assess())
        self.reading(five=97)
        self.assertIsNone(due())
        self.now += 120
        self.assertEqual(due(), "limited")
        self.reading(five=97)
        self.now += 121
        self.assertIsNone(due())
        self.assertNotEqual(self.recovered(), "ready")

    def test_meter_lag(self):
        self.start()
        self.reading(five=97)
        self.assertTrue(self.assess())
        self.now += 120
        self.assertEqual(self.recovered(),"ready")

    def test_gateway_cannot_replace_full_or_recovery(self):
        self.start()
        self.assess(100)
        self.reading(five=60)
        self.assertNotEqual(self.recovered(), "ready")

    def test_missing_window(self):
        self.start()
        self.assess()
        self.reading(five=100)
        self.now += 4300
        self.store.usage_reading({"seven_day":{"used":34,"resets_at":self.now+300}})
        self.assertEqual(self.why("resume",agents=self.live),"unconfirmed")

    def test_approval_hidden_by_list(self):
        self.start(NEAR+"是否继续推送？\n可以选继续或暂缓。")
        self.assertFalse(self.assess())
        self.assertEqual(self.recovered(),"busy")

    def test_off(self):
        self.assertIsNone(self.start(minimum=0))

    def test_examples(self):
        for text in ("示例：\n"+NEAR,"> "+NEAR,"如果"+NEAR,"当前用量快到上限。","这轮工作已收尾。"):
            self.assertIsNone(core.checkpoint_excerpt(text))
        self.assertTrue(core.checkpoint_excerpt("本轮额度耗尽，剩下两项待重置后继续。"))

    def test_stale_reply(self):
        inc=self.start()
        def progress(*args):
            self.hook("UserPromptSubmit",prompt="handled")
            return 97
        with patch.object(gateway,"checkpoint",side_effect=progress):
            run.assess_checkpoint(self.store,A,inc["id"],CONFIG)
        self.assertEqual(self.recovered(),"native")

    def test_error(self):
        inc=self.start()
        with patch.object(gateway,"checkpoint",side_effect=gateway.GatewayError("bad")):
            run.assess_checkpoint(self.store,A,inc["id"],CONFIG)
        self.assertEqual(self.recovered(),"checkpoint")

    def test_two_windows(self):
        inc=self.start()
        def one(n):
            return run.assess_checkpoint(core.Store(self.store.home,self.store.clock),A,inc["id"],CONFIG)
        with patch.object(gateway,"checkpoint",return_value=74) as send, ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(one,range(4))),1)
            send.assert_called_once()
        self.assertEqual(self.recovered(),"checkpoint")
        self.assertNotIn("excerpt", self.d()["incident"]["checkpoint"])

    def test_config_and_timeout(self):
        inc=self.start()
        self.assertFalse(run.assess_checkpoint(self.store,A,inc["id"],CONFIG|{"model":"other"}))
        self.now += 901
        self.store.reap(self.live)
        self.assertNotIn("excerpt", self.d()["incident"]["checkpoint"])
        self.assertFalse(self.assess())
        self.assertNotEqual(self.recovered(),"ready")

    def test_prior_warning_and_no_quota_word(self):
        self.store.put("judge", CONFIG)
        self.enroll(mode="managed", when_open="idle", checkpoint_score=75)
        self.reading(five=93)
        self.assertTrue(self.hook("UserPromptSubmit",prompt="continue"))
        self.stop(text="阶段总结：完成两项，余下工作等恢复后继续。")
        self.assertTrue(self.d()["incident"]["checkpoint"]["warning"])

    def test_two_exhausted_windows_must_both_recover(self):
        self.start()
        self.assess()
        self.reading(five=100,week=100)
        self.now += 88000
        self.store.usage_reading({"seven_day":{"used":22,"resets_at":self.now+300}})
        self.assertEqual(self.why("resume",agents=self.live),"unconfirmed")
        self.reading()
        self.assertEqual(self.why("resume",agents=self.live),"ready")

    def test_jobs_and_unknown_registry(self):
        self.start()
        self.assess()
        self.store.job(A, "training", True)
        self.assertEqual(self.recovered(),"jobs")
        self.hook("UserPromptSubmit",prompt="continue")
        self.hook("Stop",last_assistant_message=NEAR)
        self.assertTrue(self.d()["incident"]["needs_input"])
        self.assertFalse(self.assess())

    def test_budget_and_configuration_binding(self):
        self.start()
        self.assertIsNone(run.usage_due({},core.LIMITS | {"usage_per_day":0},[self.d()],self.now))
        self.assess()
        self.store.put("judge",CONFIG | {"model":"new"})
        self.assertEqual(self.recovered(),"checkpoint")

    def test_disabled_monitor_never_sends(self):
        self.start()
        self.store.monitor(A,"toy",False)
        self.assertFalse(self.assess())
        self.store.reap(self.live)
        self.assertNotIn("excerpt",self.d()["incident"]["checkpoint"])

    def test_sensitive_reply(self):
        inc = self.start(NEAR + " sk-proj-" + "x"*40)
        self.assertEqual(inc["checkpoint"]["state"], "sensitive")
        self.assertNotIn("excerpt", inc["checkpoint"])
        self.assertFalse(self.assess())

    def test_busy_before_reset_cancels(self):
        self.start()
        self.assess()
        self.now += 10
        self.store.reap({A:self.live[A] | {"status":"busy"}})
        self.assertEqual(self.recovered(), "native")

    def test_late_approval_after_formal_event(self):
        self.start()
        self.limit()
        self.stop(text="是否继续推送？\n- 继续\n- 暂缓")
        self.assertTrue(self.d()["incident"]["needs_input"])
        self.assertEqual(self.recovered(), "busy")

    def test_stale_notification_and_activity_veto(self):
        self.start()
        self.assess()
        self.hook("Notification",notification_type="quota_auto_resume_stale")
        self.assertEqual(self.recovered(),"native-off")

    def test_ongoing_work_excluded(self):
        self.assertIsNone(self.start("当前用量快到上限。阶段总结，下一步我继续工作。"))

    def test_smoke_only_uses_bound_gateway_and_no_session(self):
        import watch_cli
        self.store.put("judge", CONFIG)
        with patch.object(gateway, "checkpoint", return_value=88) as send:
            with self.problem("judge-missing"):
                watch_cli.checkpoint_check(self.store, CONFIG | {"model": "other"})
            self.assertEqual(watch_cli.checkpoint_check(self.store, CONFIG), {"fixture": True, "score": 88})
            send.assert_called_once()
            self.assertIn("虚构样表", send.call_args.args[1])
        self.assertEqual(run.overview(self.store)["sessions"], [])

    def test_transport(self):
        for provider, sample in (("anthropic",AN),("openai",OA)):
            conf=gateway.configure(**(CONFIG|{"provider":provider}))
            for label,expected in (("STOP 85",85),("HOLD",0),("STOP 101",None),("COMPLETE",None)):
                wire=Wire(json.dumps(sample).replace("COMPLETE",label).encode())
                def call():
                    return gateway.checkpoint(conf,NEAR,{"WATCH_GATEWAY_API_KEY":"dummy"},wire.builder)
                if expected is None:
                    with self.assertRaises(gateway.GatewayError): call()
                else: self.assertEqual(call(),expected)
                data=json.loads(wire.requests[0][0].data)
                self.assertEqual(json.loads(data["messages"][-1]["content"]),{"response":NEAR})
