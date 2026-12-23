"""Opt-in live test of in-process submission. Uses an empty directory, never an existing session."""
import argparse
import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import watch_run as run
import watch_core as core
import watch_setup
import watch_mod

# A fixed reply test only. Don't register this fixture as a user or project plugin.
MOD = """
let started = 0
let armed = false

export function register(on) {
  on('turn.start', ($, e, next) => {
    if (e.agentId === undefined) started++
    return next(e)
  })
  on('turn.complete', ($, e, next) => {
    if (e.agentId === undefined && !e.isAborted && started === 1 && !armed) {
      armed = true
      $.clock.after(5000, async () => {
        if (started === 1) await $.prompt.submit({ text: 'Reply exactly SECOND_OK without other text.' })
      })
    }
    return next(e)
  })
}
"""


def fixture(plugin):
    (plugin / '.claude-plugin').mkdir(parents=True)
    (plugin / 'hooks').mkdir()
    (plugin / '.claude-plugin/plugin.json').write_text(json.dumps({
        'name': 'rtr-local-probe', 'version': '0.0.1', 'author': {'name': 'Local test'},
        'description': 'Temporary two-turn timing test'
    }))
    (plugin / 'hooks/hooks.json').write_text(json.dumps({'modules': ['./register.js']}))
    (plugin / 'hooks/register.js').write_text(MOD)


def simulated_stop(store, sid, pid):
    """Only the private fixture has a simulated clock and usage. Never write the user's state."""
    live = run.agents() or {}
    client = live.get(sid, {})
    if client.get("pid") != pid or not store.idle_client(store.get(sid)[1], client):
        raise RuntimeError("The test process was not uniquely idle")
    store.hook({"hook_event_name": "StopFailure", "session_id": sid, "error": "rate_limit"})
    def reset(d, now):
        d["incident"].update(reset_at=now-710, seen=now-725, kind="five_hour")
        d["last"] = now-725
    store.update(sid, "simulated-reset", reset)
    now = store.clock()
    store.usage_reading({"five_hour": {"used": 8, "resets_at": now+7200},
                         "seven_day": {"used": 36, "resets_at": now+14400}})
    store.reap(live)
    store.update(sid, "simulated-idle", lambda d, t: d["agent"]["idle"].update(since=t-90))
    claim, why = store.claim(sid, "resume", agents=live, automatic=True)
    if why or not watch_mod.offer(store, claim):
        raise RuntimeError("No Mod accepted the isolated offer")


def probe(cli, folder, intervene, monitor=False):
    sid = str(uuid.uuid4())
    work = folder / 'empty'
    work.mkdir()
    plugin = folder / 'fixture'
    if monitor:
        if watch_setup.settings_root(work) != work: raise RuntimeError("Need an isolated temporary directory")
        store = core.Store(folder / "state")
        watch_setup.hooks_apply(work, store.home)
        watch_mod.install(store, plugin)
        store.enroll(sid, work, [core.LIMIT_GOAL], {"monitor": True, "review": "none"},
                     {"mode": "managed", "external": True, "announce": False, "wrapup": False,
                      "permissions": "project", "when_open": "idle"})
    else:
        fixture(plugin)
    args = [cli, '-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose',
            '--session-id', sid, '--no-session-persistence', '--plugin-dir', str(plugin),
            '--tools', '', '--strict-mcp-config', '--model', 'haiku', '--permission-mode', 'default',
            '--permission-prompts', 'none', '--max-turns', '3', '--settings', '{"remoteControlAtStartup":false}']
    if monitor:
        args += ['--append-system-prompt', 'Two-step test, no tools. On the first message reply exactly FIRST_OK. '
                 'When prompted to continue after a limit, reply exactly SECOND_OK with no other text.']
    p = subprocess.Popen(args, cwd=work, env=run.env_for_client(), text=True, encoding='utf-8',
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    results = queue.Queue()

    def collect():
        try:
            for line in p.stdout:
                data = json.loads(line)
                if data.get('type') == 'result':
                    results.put((time.monotonic(), data))
        finally:
            results.put(None)

    def send(code):
        user = {'role': 'user', 'content': f'Isolated test. Reply exactly {code} without other text.'}
        if monitor:
            user["content"] += " If asked to continue after a usage limit, reply exactly SECOND_OK. No tools."
        p.stdin.write(json.dumps({'type': 'user', 'message': user, 'session_id': sid, 'parent_tool_use_id': None}) + '\n')
        p.stdin.flush()

    def expect(code, exact=True):
        try:
            reply = results.get(timeout=40)
        except queue.Empty:
            raise RuntimeError(f'Timed out waiting for {code}') from None
        if reply is None:
            raise RuntimeError('Client exited before the expected result')
        at, data = reply
        if data.get('is_error') and core.limit_message(data.get('result') or '', time.time())[2]:
            raise RuntimeError(f'Official quota limit while waiting for {code}; check /usage before retrying')
        if not run.valid_result(data, sid) or (exact and data['result'].strip() != code) or data.get('permission_denials'):
            raise RuntimeError(f'Expected a successful same-session {code} result '
                               f'(valid={run.valid_result(data, sid)}, denied={bool(data.get("permission_denials"))})')
        return at

    reader = threading.Thread(target=collect, daemon=True)
    reader.start()
    try:
        send('FIRST_OK')
        start = expect('FIRST_OK')
        if monitor:
            time.sleep(1)
            simulated_stop(store, sid, p.pid)
        if intervene:
            send('USER_OK')
        # The production prompt asks to continue unfinished work, so a model may answer it in its own words. The history below decides.
        elapsed = expect('USER_OK' if intervene else 'SECOND_OK', exact=not monitor) - start
        if not monitor and not intervene and elapsed < 4:
            raise RuntimeError('The second turn came before the timer')
        # Leave another full timer interval for an accidental third turn.
        time.sleep(7)
        if p.poll() is not None:
            raise RuntimeError('The original process closed unexpectedly')
        if monitor:
            history = store.history(sid)
            names = [x["event"] for x in history]
            if (names.count("dispatch-resume") != 1 or names.count("mod-started") != 1 or names.count("Stop") != 2
                    or sum(bool(x["detail"].get("mod")) for x in history) != 1
                    or history[-1]["detail"].get("status") != "submitted" or store.get(sid)[1]["child"]):
                raise RuntimeError("The monitor did not verify exactly one in-process continuation")
    finally:
        p.stdin.close()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        reader.join(timeout=5)
        p.stdout.close()
    if p.returncode or reader.is_alive() or results.get_nowait() is not None:
        raise RuntimeError('Unexpected extra result or shutdown error')
    print(json.dumps({'result': 'pass', 'mode': 'monitor' if monitor else 'intervene' if intervene else 'idle',
                      'processes': 1, 'pid': p.pid, 'same_session': True, 'external_prompts': 1 + int(intervene),
                      'results': 2, 'gap_seconds': round(elapsed, 2)}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', required=True, help='Spend real model quota on a temporary two-turn test.')
    kind = parser.add_mutually_exclusive_group()
    kind.add_argument('--intervene', action='store_true', help='Send a second test input before the timer fires.')
    kind.add_argument('--monitor', action='store_true', help='Use the production Mod and isolated, simulated quota and idle timers.')
    parser.add_argument('--claude', type=Path, help='Path to the official Claude executable to test.')
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='rtr-mod-') as tmp:
        probe(str(options.claude.resolve()) if options.claude else run.locate('claude'), Path(tmp).resolve(), options.intervene, options.monitor)
