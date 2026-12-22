"""Executable tests: clocks and clients are fakes unless explicitly noted."""
import concurrent.futures as cf
import json, os, pathlib, subprocess, sys, tempfile, time, unittest, uuid
import watch as w
from unittest.mock import patch

class Fake:
    def __init__(self,s):
        self.s=s; self.calls=[]; self.agents=[]; self.claude="ok"; self.codex="ok"; self.race=None
        self.thread=str(uuid.uuid4())
    def __call__(self,argv,**kw):
        self.calls.append((argv,kw))
        if "agents" in argv:
            if self.race: self.race()
            return subprocess.CompletedProcess(argv,0,json.dumps(self.agents),"")
        if argv[0]=="claude":
            if self.claude=="timeout": raise subprocess.TimeoutExpired("claude",1)
            ret={"type":"result","subtype":"success","session_id":self.s if self.claude!="wrong-id" else str(uuid.uuid4()),
                 "is_error":self.claude=="rate-limit","result":"  " if self.claude=="empty" else "work was resumed"}
            return subprocess.CompletedProcess(argv,0,json.dumps(ret),"")
        if "queue" in argv: return subprocess.CompletedProcess(argv,0,"queued","warning: no daemon")
        if self.codex=="timeout": raise subprocess.TimeoutExpired("codex",1)
        if self.codex!="no-verdict": pathlib.Path(argv[argv.index("--output-last-message")+1]).write_text("complete\n")
        seq=["thread.started","turn.completed"] if self.codex!="no-turn" else ["thread.started"]
        stdout="\n".join(json.dumps({"type":e,"thread_id":self.thread}) for e in seq)
        return subprocess.CompletedProcess(argv,0,stdout,"")

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp=pathlib.Path(self.tmp.name)
        self.root=self.tmp/"workspace"; self.root.mkdir()
        self.home=self.tmp/"runtime"
        self.t=2_000_000_000.0
        self.st=w.Store(self.home,lambda:self.t)
        self.s=str(uuid.uuid4())
        self.fake=Fake(self.s)
        self.goal=self.root/"goal.json"
        self.goal.write_text(w.j({"id":"toy","goal":"Verify all sample rows",
            "criteria":{"verified":{"description":"Evidence proves row count","path":"proof.md","contains":"ROWS: 3"}},
            "review_files":["notes.md"]}),encoding="utf-8")
        (self.root/"proof.md").write_text("ROWS: 3\n",encoding="utf-8")
        (self.root/"notes.md").write_text("three sample rows\n",encoding="utf-8")

    def enroll(self,mode="observe",review="cli",external=True,close=False,hours=48):
        self.st.enroll(self.s,self.root,self.goal,mode,review,600,hours,external,close)
        return self.st.owned(self.s) if mode=="managed" else None
    def event(self,e,owner=None,**kw):
        x={"session_id":self.s,"cwd":str(self.root),"hook_event_name":e}|kw
        return self.st.hook(x,owner)
    def final(self,owner=None,**kw):
        fields={"last_assistant_message":'All requirements done.\nWATCH_COMPLETE {"goal":"toy","checks":["verified"]}',
                "background_tasks":[],"session_crons":[],"stop_hook_active":False}|kw
        return self.event("Stop",owner,**fields)
    def advance(self,x): self.t+=x
    def tick(self,live=True,**kw): return w.tick(self.st,self.s,live=live,run=self.fake,locate=lambda n:n,**kw)
    def row(self): return self.st.status(self.s)[0]
    def quota(self,mode="managed",known=True,close=True):
        token=self.enroll(mode)
        self.event("SessionStart",token)
        self.event("StopFailure",token,error="rate_limit",last_assistant_message="Partial wrap-up")
        if known: self.st.arm(self.s,"5h",self.t+1200)
        if token and close: self.st.release(self.s,token)
        return token
    def stdout_rate(self,token,kind="five_hour",seconds=1200,status="rejected",session=None):
        return self.st.rate_event({"type":"rate_limit_event","session_id":session or self.s,
                   "rate_limit_info":{"status":status,"rateLimitType":kind,"resetsAt":self.t+seconds}},self.s,token)
    def calls(self,name): return [argv for argv,_ in self.fake.calls if argv[0]==name and "agents" not in argv]

    def test_live_review_only_after_600s(self):
        self.enroll(); self.final(); self.advance(599)
        self.assertEqual(self.tick()["review"],"quiet period incomplete")
        self.advance(1)
        self.assertEqual(self.tick(live=False)["review"],"ready (dry-run)")
        self.assertEqual(self.fake.calls,[])
        self.assertEqual(self.tick()["review"],"reviewed")
        self.assertEqual(self.tick()["review"],"already claimed; not retried")
        body=self.row()["actions"][0]["body"]
        self.assertEqual(body["thread_id"],self.fake.thread)
        self.assertTrue(pathlib.Path(body["verdict"]).is_file())
        self.assertTrue(pathlib.Path(body["packet"],"READY").is_file())
        self.assertNotEqual(self.fake.calls[-1][1]["cwd"],str(self.root))
        self.assertIn("read-only",self.calls("codex")[0])

    def test_managed_candidate_waits_for_valid_result_and_exit(self):
        self.st.enroll(self.s,self.root,self.goal,"managed","cli",600,48,True,False,claude_model="haiku")
        def stream(st,s,token,deadline,args,root):
            self.assertEqual(args[args.index("--model")+1],"haiku")
            self.final(token)
            self.advance(601)
            self.assertIn("waiting for successful",self.tick()["review"])
            return 1
        with patch.object(w,"bin_path",return_value="claude"),patch.object(w,"real_run",self.fake),patch.object(w,"run_stream",side_effect=stream):
            self.assertEqual(w.run_owned(self.st,self.s,True,"fixture",headless=True),1)
        self.assertIn("no validated",self.tick()["review"])
        self.assertFalse(self.st.get(self.s)[1]["completed_once"])
        token=self.st.owned(self.s,headless=True)
        self.final(token)
        self.st.release(self.s,token,success=True)
        self.advance(600)
        self.assertEqual(self.tick()["review"],"reviewed")

    def test_non_successful_or_ambiguous_results_are_rejected(self):
        ok={"type":"result","subtype":"success","session_id":self.s,"is_error":False,"result":"done"}
        self.assertTrue(w.valid_result(ok,self.s))
        for change in ({"session_id":"foreign"},{"result":""},{"result":None},{"subtype":"error_max_turns"},
                       {"result":"   "},{"type":"assistant"},{"is_error":True}):
            self.assertFalse(w.valid_result(ok|change,self.s))
        self.quota(); self.advance(1500); self.fake.claude="empty"
        self.assertEqual(self.tick()["resume"],"hold")
        self.assertEqual(self.row()["host"],"closed")

    def test_new_prompt_from_same_interactive_owner_blocks_recovery(self):
        token=self.quota(close=False)
        self.event("UserPromptSubmit",token)
        self.event("StopFailure",token,error="rate_limit")
        self.st.release(self.s,token); self.advance(1500)
        self.assertTrue(self.row()["incident"]["manual_attempt"])
        self.assertIn("manual start",self.tick()["resume"])
        self.assertFalse(self.fake.calls)

    def test_managed_recovery_is_pinned_and_failed_result_revokes_stop(self):
        self.st.enroll(self.s,self.root,self.goal,"managed","cli",600,48,True,False,claude_model="haiku")
        tok=self.st.owned(self.s)
        self.event("StopFailure",tok,error="rate_limit")
        self.st.arm(self.s,"5h",self.t+60)
        self.st.release(self.s,tok)
        self.advance(240)
        def recover(argv,**kw):
            if "agents" not in argv:
                self.assertEqual(argv[argv.index("--model")+1],"haiku")
                self.final(kw["env"]["WATCH_OWNER"])
                self.advance(601)
                self.assertIn("waiting for successful",self.row()["review_gate"])
                self.fake.claude="empty"
            return self.fake(argv,**kw)
        result=w.tick(self.st,self.s,True,run=recover,locate=lambda n:n)
        self.assertEqual(result["resume"],"hold")
        self.assertIn("no validated",result["review"])
        self.assertFalse(self.calls("codex"))

    def test_manual_tool_progress_does_not_rearm_failed_attempt(self):
        token=self.quota(close=False)
        self.event("UserPromptSubmit",token)
        self.event("PostToolUse",token)
        self.event("StopFailure",token,error="rate_limit")
        self.st.release(self.s,token); self.advance(1500)
        self.assertIn("manual start",self.tick()["resume"])
        self.assertFalse(self.fake.calls)

    def test_disabled_native_wait_requires_new_confirmation(self):
        token=self.quota(close=False)
        self.event("Notification",token,notification_type="quota_auto_resume_disabled")
        self.stdout_rate(token)
        self.st.release(self.s,token); self.advance(1500)
        self.assertIn("confirm a new reset",self.tick()["resume"])
        self.st.arm(self.s,"weekly",self.t+100)
        self.advance(280)
        self.assertEqual(self.tick()["resume"],"recovered")

    def test_example_proof_requires_exact_line(self):
        goal=pathlib.Path(w.__file__).parent/"examples"/"goal.json"
        self.st.enroll(self.s,self.root,goal,"observe","cli",600,48,True,False)
        for proof,ok in (("ROWS: 30",False),("OLD ROWS: 3",False),("# proof\r\nROWS: 3\r\n",True)):
            (self.root/"proof.md").write_text(proof,encoding="utf-8")
            self.final(last_assistant_message='WATCH_COMPLETE {"goal":"toy","checks":["row_count"]}')
            self.advance(600)
            self.assertEqual(self.tick(live=False)["review"]=="ready (dry-run)",ok)

    def test_phase_summary_without_marker(self):
        self.enroll(); self.final(last_assistant_message="Phase 1 done, TODO next")
        self.advance(3600)
        self.assertIn("no validated",self.tick()["review"])

    def test_quota_message_not_a_stop_even_with_exact_marker(self):
        self.enroll(); self.event("StopFailure",error="rate_limit",
            last_assistant_message='WATCH_COMPLETE {"goal":"toy","checks":["verified"]}')
        self.advance(3600)
        self.assertIn("no validated",self.tick()["review"])

    def test_defers_running_background_unknown_cron_and_stop_block(self):
        self.enroll()
        for opts in ({"background_tasks":[{"status":"running"}]}, {"background_tasks":None},
                     {"session_crons":[{"recurring":True}]}, {"stop_hook_active":True}):
            self.final(**opts); self.advance(600)
            self.assertIn("no validated",self.tick()["review"])

    def test_evidence_changes_before_review(self):
        self.enroll(); self.final()
        (self.root/"notes.md").write_text("Changed after final",encoding="utf-8")
        self.advance(600)
        self.assertEqual(self.tick()["review"],"hold")
        self.assertEqual(self.fake.calls,[])

    def test_missing_or_wrong_completion_criterion(self):
        self.enroll()
        (self.root/"proof.md").write_text("ROWS: 2\n",encoding="utf-8")
        self.final(); self.advance(600)
        self.assertIn("no validated",self.tick()["review"])

    def test_job_ledger_requires_fresh_final(self):
        self.enroll(); self.st.job(self.s,"solver",True)
        self.final(); self.advance(600)
        self.assertIn("external jobs",self.tick()["review"])
        self.st.job(self.s,"solver",False)
        self.assertIn("no validated",self.tick()["review"])
        self.final(); self.advance(600)
        self.assertEqual(self.tick()["review"],"reviewed")

    def test_external_unknown_holds(self):
        self.enroll(external=False); self.final(); self.advance(900)
        self.assertIn("external jobs",self.tick()["review"])

    def test_resumed_activity_invalidates_candidate(self):
        self.enroll(); self.final(); self.advance(599)
        self.event("UserPromptSubmit"); self.advance(1000)
        self.assertIn("no validated",self.tick()["review"])
        self.final(); self.advance(600)
        self.assertEqual(self.tick()["review"],"reviewed")

    def test_review_option_requires_exit(self):
        self.enroll(close=True); self.event("SessionStart"); self.final(); self.advance(600)
        self.assertIn("session close",self.tick()["review"])
        self.event("SessionEnd",reason="prompt_input_exit")
        self.assertEqual(self.tick()["review"],"reviewed")

    def test_deadline_disables_new_actions(self):
        self.enroll(hours=1); self.final(); self.advance(3600)
        self.assertEqual(self.tick(),{"review":"deadline reached","resume":"deadline reached"})
        self.assertEqual(self.fake.calls,[])

    def test_once_after_reset_and_grace(self):
        self.quota(); self.advance(1379)
        self.assertIn("not reached",self.tick()["resume"])
        self.advance(1)
        self.assertEqual(self.tick()["resume"],"recovered")
        self.assertEqual(self.tick()["resume"],"one recovery attempt already used for this enrollment")
        [call]=self.calls("claude")
        self.assertIn(self.s,call); self.assertIn("default",call)
        self.assertNotIn("bypassPermissions",call)
        self.assertIn("--strict-mcp-config",call)
        self.assertIn("no validated",self.tick()["review"])

    def test_unknown_reset_and_429_are_not_permission(self):
        self.quota(known=False); self.advance(10_000)
        self.assertIn("no trusted reset",self.tick()["resume"])
        self.assertEqual(self.fake.calls,[])

    def test_native_fired_latches_no_duplicate(self):
        token=self.quota(close=False)
        self.event("Notification",token,notification_type="quota_auto_resume_fired")
        self.st.release(self.s,token); self.advance(2000)
        self.assertNotEqual(self.tick()["resume"],"recovered")
        self.assertEqual(self.fake.calls,[])

    def test_native_stale_waits_open_then_closed_can_recover(self):
        token=self.quota(known=False,close=False)
        self.advance(2000)
        self.event("Notification",token,notification_type="quota_auto_resume_stale")
        self.advance(180)
        self.assertIn("owner to exit",self.tick()["resume"])
        self.st.release(self.s,token)
        self.assertEqual(self.tick()["resume"],"recovered")

    def test_observe_mode_never_reopens_ide(self):
        self.quota(mode="observe"); self.event("SessionEnd",reason="prompt_input_exit"); self.advance(2000)
        self.assertIn("observe-only",self.tick()["resume"])
        self.assertEqual(self.fake.calls,[])

    def test_two_structured_windows_use_later_one(self):
        token=self.enroll("managed")
        self.event("SessionStart",token)
        self.assertTrue(self.stdout_rate(token,seconds=600))
        self.event("StopFailure",token,error="rate_limit")
        self.assertTrue(self.stdout_rate(token,kind="seven_day",seconds=1800))
        self.assertFalse(self.stdout_rate(token,session=str(uuid.uuid4())))
        self.assertFalse(self.stdout_rate("foreign-owner"))
        self.st.release(self.s,token); self.advance(780)
        self.assertIn("not reached",self.tick()["resume"])
        self.advance(1200)
        self.assertEqual(self.tick()["resume"],"recovered")

    def test_wrong_rate_types_not_armed(self):
        token=self.quota(known=False,close=False)
        self.assertFalse(self.stdout_rate(token,kind="overage"))
        self.assertFalse(self.stdout_rate(token,seconds=86400*9))
        self.assertTrue(self.stdout_rate(token,status="allowed_warning"))
        self.st.release(self.s,token); self.advance(2000)
        self.assertIn("no trusted reset",self.tick()["resume"])

    def test_agent_view_existing_worker_blocks(self):
        self.quota(); self.advance(2000)
        self.fake.agents=[{"sessionId":self.s,"state":"done","status":"idle","pid":123}]
        self.assertEqual(self.tick()["resume"],"hold")
        self.assertEqual(self.calls("claude"),[])

    def test_concurrent_recovery_and_review_dedup(self):
        self.quota(); self.advance(2000)
        with cf.ThreadPoolExecutor(6) as pool: vals=list(pool.map(lambda _:self.tick(),range(12)))
        self.assertEqual(sum(x["resume"]=="recovered" for x in vals),1)
        self.assertEqual(len(self.calls("claude")),1)
        # Same enrollment can review a final stop only once after recovery.
        self.final(); self.advance(600)
        with cf.ThreadPoolExecutor(6) as pool: vals=list(pool.map(lambda _:self.tick(),range(12)))
        # The no-owner event in this test correctly flags unmanaged occurrence; separate observe case below.
        self.assertEqual(sum(x["review"]=="reviewed" for x in vals),0)

    def test_concurrent_review_dedup(self):
        self.enroll(); self.final(); self.advance(600)
        with cf.ThreadPoolExecutor(6) as pool: vals=list(pool.map(lambda _:self.tick(),range(12)))
        self.assertEqual(sum(x["review"]=="reviewed" for x in vals),1)

    def test_native_race_after_preflight(self):
        self.quota(); self.advance(2000)
        self.fake.race=lambda:self.event("Notification",notification_type="quota_auto_resume_fired")
        self.assertEqual(self.tick()["resume"],"invalidated")
        self.assertEqual(self.calls("claude"),[])

    def test_recovery_failure_no_retries(self):
        self.quota(); self.advance(2000); self.fake.claude="rate-limit"
        self.assertEqual(self.tick()["resume"],"hold")
        self.assertNotEqual(self.tick()["resume"],"recovered")
        self.assertEqual(len(self.calls("claude")),1)

    def test_recovery_timeout_preserves_owner(self):
        self.quota(); self.advance(2000); self.fake.claude="timeout"
        self.assertEqual(self.tick()["resume"],"uncertain")
        self.assertEqual(self.row()["host"],"open")
        self.assertEqual(len(self.calls("claude")),1)

    def test_failed_codex_not_reviewed_no_ready_flag(self):
        self.enroll(); self.final(); self.advance(600); self.fake.codex="no-turn"
        self.assertEqual(self.tick()["review"],"hold")
        self.assertEqual(self.tick()["review"],"already claimed; not retried")
        self.assertFalse(list(self.home.glob("review-inbox/*/READY")))

    def test_classifier_can_veto_and_cannot_promote(self):
        self.enroll(); self.final(); self.advance(600)
        self.assertEqual(self.tick(model="mock",judge=lambda *_:"UNKNOWN")["review"],"hold")
        self.assertEqual(self.fake.calls,[])
        self.assertFalse(list(self.home.glob("review-inbox/*/READY")))

    def test_dot_handoff_not_mislabeled(self):
        self.enroll(review="dot"); self.final(); self.advance(600)
        self.assertEqual(self.tick()["review"],"handoff_ready")
        self.assertEqual(self.fake.calls,[])
        self.assertTrue(list(self.home.glob("review-inbox/*/READY")))

    def test_gui_handoff_not_mislabeled(self):
        self.enroll(review="gui"); self.final(); self.advance(600)
        self.assertEqual(self.tick()["review"],"handoff_ready")
        [link]=self.home.glob("review-inbox/*/OPEN-CODEX.txt")
        self.assertIn("codex://threads/new?",link.read_text())
        self.assertEqual(self.fake.calls,[])

    def test_ignores_foreign_cwd_session_and_clock_rewind(self):
        self.enroll()
        self.assertEqual(self.event("SessionStart",cwd="/"),{"ignored":"cwd mismatch"})
        self.assertEqual(self.event("SessionStart",session_id=str(uuid.uuid4())),{"ignored":"session not selected"})
        self.final(); self.advance(-1)
        self.assertEqual(self.tick()["review"],"clock moved backward")

    def test_completion_latch_protects_goal_from_later_quota(self):
        token=self.enroll("managed")
        self.final(token)
        self.event("UserPromptSubmit",token)
        self.event("StopFailure",token,error="rate_limit")
        self.st.arm(self.s,"5h",self.t+120)
        self.st.release(self.s,token); self.advance(1000)
        self.assertIn("already reached",self.tick()["resume"])
        self.assertEqual(self.fake.calls,[])

    def test_real_hook_process_and_generated_config(self):
        self.t=time.time()-10
        self.enroll()
        prefix=[sys.executable,str(w.TOOL),"--home",str(self.home)]
        cfg=json.loads(subprocess.check_output(prefix+["hooks"]))
        self.assertEqual(set(cfg["hooks"]),set(w.EVENTS))
        event={"hook_event_name":"StopFailure","session_id":self.s,"cwd":str(self.root),"error":"rate_limit"}
        out=subprocess.run(prefix+["hook"],input=w.j(event),text=True,check=True,capture_output=True)
        self.assertEqual(out.stdout,"")
        raw=json.loads(subprocess.check_output(prefix+["status",self.s]))[0]
        self.assertEqual(raw["phase"],"quota")

    def test_actual_subprocess_stream_parse_fixture(self):
        token=self.enroll("managed")
        self.event("StopFailure",token,error="rate_limit")
        stub=self.root/"fixture.py"
        stub.write_text("import json,sys\ns,y=sys.argv[1:]\nprint(json.dumps({'type':'rate_limit_event',"
                        "'session_id':s,'rate_limit_info':{'status':'rejected','resetsAt':int(y),'rateLimitType':'five_hour'}}))\n"
                        "print(json.dumps({'type':'result','session_id':s,'is_error':True}))\nraise SystemExit(1)\n",encoding="utf-8")
        rc=w.run_stream(self.st,self.s,token,self.t+100,[sys.executable,str(stub),self.s,str(int(self.t+80))],str(self.root))
        self.assertEqual(rc,1)
        self.assertEqual(self.row()["incident"]["reset_at"],self.t+80)

    def test_gui_queue_is_not_delivery_proof(self):
        self.st.enroll(self.s,self.root,self.goal,"observe","gui-queue",600,48,True,False,self.fake.thread)
        self.final(); self.advance(600)
        self.assertEqual(self.tick()["review"],"queued_unverified")
        self.assertIn("queue",self.calls("codex")[0])
        self.assertIn(self.fake.thread,self.calls("codex")[0])
        self.assertEqual(self.tick()["review"],"already claimed; not retried")

    def test_native_attempt_and_observed_progress_distinct(self):
        tok=self.quota(known=False,close=False)
        self.event("Notification",tok,notification_type="quota_auto_resume_fired")
        self.assertEqual(self.row()["last_native_recovery"]["status"],"native_attempt_signaled")
        self.final(tok,last_assistant_message="Some progress but not final")
        self.assertEqual(self.row()["last_native_recovery"]["status"],"native_progress_observed")
        self.assertIsNone(self.row()["incident"])

    def test_vscode_pick_scoped_never_stores_unrelated_prompt(self):
        code=str(uuid.uuid4())
        x={"hook_event_name":"UserPromptSubmit","session_id":self.s,"cwd":str(self.root)}
        self.st.pick_event(x|{"prompt":"An unrelated thesis note"},self.root)
        self.st.pick_event(x|{"prompt":"WATCH_PICK "+code},"/")
        self.assertEqual(self.st.picked(code),[])
        self.st.pick_event(x|{"prompt":"WATCH_PICK "+code},self.root)
        self.assertEqual(self.st.picked(code)[0]["sid"],self.s)
        self.advance(1801)
        self.assertEqual(self.st.picked(code),[])

    def test_traversal_and_sensitive_paths(self):
        for name in ("../x","/etc/passwd","C:/x",".env","nested/secret.txt","nested/token.md","foo\\bar"):
            with self.assertRaises(ValueError,msg=name): w.relative(self.root,name)
        link=self.root/"proof-link.md"
        try: link.symlink_to(self.root/"proof.md")
        except OSError: self.skipTest("no symlink permission")
        with self.assertRaises(ValueError): w.relative(self.root,"proof-link.md")

if __name__=="__main__": unittest.main(verbosity=2)
