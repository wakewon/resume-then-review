"""Real polling loops and loopback gateway; clients, state and clock are isolated."""
import datetime
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import judge_gateway as gateway
import test_gateway
import test_run
import watch_core as core
import watch_run as run
import watch_setup
from test_watch import A
from test_checkpoint import NEAR


class AutomaticCheckpoint(test_run.Clients):
    def usage_text(self, five, week):
        return f"Current session: {five}% used · resets {datetime.datetime.fromtimestamp(self.now+600):%I:%M%p}\nCurrent week (all models): {week}% used"

    def setUp(self):
        git = shutil.which("git")
        super().setUp()
        # No accidental fallback to a real client, including on Windows where the
        # fixture scripts have no native .exe. The child hooks use the test --home.
        popen = subprocess.Popen
        def stub(args, *a, **kw):
            if args[0] == "fixture-claude":
                args = [sys.executable, "-X", "utf8", str(self.bin / "claude"), *args[1:]]
            elif args[0] == "/bin/ps" or os.path.basename(args[0]).lower() in ("git.exe", "taskkill.exe"): pass
            elif args[0] == "git" and git:
                args = [git, *args[1:]]
            else:
                raise AssertionError("unexpected client")
            return popen(args, *a, **kw)
        for p in (patch.object(run, "locate", lambda name: "fixture-" + name),
                  patch.object(subprocess, "Popen", stub)):
            p.start()
            self.addCleanup(p.stop)

    def test_two_automatic_windows_one_original(self):
        answer = {"stop_reason":"end_turn", "content":[{"type":"text","text":"STOP 89"}]}
        with test_gateway.local(self) as (base, requests), patch.object(test_gateway, "AN", answer):
            config = dict(model="fixture", base=base, auth="none", allow_loopback_http=True)
            self.store.put("judge", config)
            self.now = time.time() - 1500
            self.enroll(mode="managed", when_open="idle", checkpoint_score=75,
                        permissions="readonly", goals=[core.LIMIT_GOAL], rules={"review":"none"},
                        announce=False, wrapup=False)
            watch_setup.hooks_apply(self.root, self.store.home)
            client = dict(sessionId=A, pid=101, status="idle", kind="interactive",
                          cwd=str(self.root), startedAt=42)
            self.claude(agents=[client], usage={"result":self.usage_text(100,45)}, steps=[test_run.OK])
            self.stop(text=NEAR)
            done = threading.Event()
            def tell(x):
                if "result" in x:
                    done.set()
            with ThreadPoolExecutor(2) as pool:
                tasks = [pool.submit(run.watch, core.Store(self.store.home, self.store.clock),
                                     live=True, interval=5, judge=gateway.configure(**config),
                                     tell=tell) for _ in range(2)]
                try:
                    for _ in range(100):
                        i = self.d()["incident"]
                        if i and i["checkpoint"]["state"] == "accepted" and i["reset_at"]: break
                        time.sleep(.05)
                    self.assertEqual(i["checkpoint"]["state"], "accepted")
                    self.assertTrue(i["checkpoint"]["full"])
                    self.assertFalse(done.is_set())
                    self.assertEqual(self.d()["resumes"], 0)
                    # Simulate ongoing monitoring, not a 25-minute sleep.
                    self.store.put("last_poll", time.time() - 10)
                    self.now = time.time()
                    self.claude(agents=[client], usage={"result":self.usage_text(8,45)}, steps=[test_run.OK])
                    self.assertTrue(done.wait(15))
                finally:
                    run.STOP.set()
                    for task in tasks: task.result(timeout=20)
            self.assertEqual(len(requests),1)
            calls = self.calls()
            self.assertEqual(sum(c["text"].strip()=="/usage" for c in calls),2)
            launches = [c["argv"] for c in calls if "--resume" in c["argv"]]
            self.assertEqual(len(launches),1)
            args = launches[0]
            self.assertEqual(args[args.index("--resume")+1],A)
            self.assertNotIn("--fork-session",args)
            self.assertEqual(args[args.index("--permission-mode")+1],"default")
            self.assertEqual(self.record("resume")[0],"recovered")
            self.assertEqual((self.d()["child"],self.d()["resumes"]),(None,1))
