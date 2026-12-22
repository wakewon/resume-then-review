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


def probe(cli, folder, intervene):
    sid = str(uuid.uuid4())
    work = folder / 'empty'
    work.mkdir()
    plugin = folder / 'fixture'
    fixture(plugin)
    args = [cli, '-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose',
            '--session-id', sid, '--no-session-persistence', '--plugin-dir', str(plugin),
            '--tools', '', '--strict-mcp-config', '--model', 'haiku', '--permission-mode', 'default',
            '--permission-prompts', 'none', '--max-turns', '3', '--settings', '{"remoteControlAtStartup":false}']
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
        p.stdin.write(json.dumps({'type': 'user', 'message': user, 'session_id': sid, 'parent_tool_use_id': None}) + '\n')
        p.stdin.flush()

    def expect(code):
        try:
            reply = results.get(timeout=40)
        except queue.Empty:
            raise RuntimeError(f'Timed out waiting for {code}') from None
        if reply is None:
            raise RuntimeError('Client exited before the expected result')
        at, data = reply
        if not run.valid_result(data, sid) or data['result'].strip() != code or data.get('permission_denials'):
            raise RuntimeError(f'Expected a successful same-session {code} result')
        return at

    reader = threading.Thread(target=collect, daemon=True)
    reader.start()
    try:
        send('FIRST_OK')
        start = expect('FIRST_OK')
        if intervene:
            send('USER_OK')
        elapsed = expect('USER_OK' if intervene else 'SECOND_OK') - start
        if not intervene and elapsed < 4:
            raise RuntimeError('The second turn came before the timer')
        # Leave another full timer interval for an accidental third turn.
        time.sleep(7)
        if p.poll() is not None:
            raise RuntimeError('The original process closed unexpectedly')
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
    print(json.dumps({'result': 'pass', 'mode': 'intervene' if intervene else 'idle',
                      'processes': 1, 'same_session': True, 'external_prompts': 1 + int(intervene),
                      'results': 2, 'gap_seconds': round(elapsed, 2)}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', required=True, help='Spend real model quota on a temporary two-turn test.')
    parser.add_argument('--intervene', action='store_true', help='Send a second test input before the timer fires.')
    parser.add_argument('--claude', type=Path, help='Path to the official Claude executable to test.')
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='rtr-mod-') as tmp:
        probe(str(options.claude.resolve()) if options.claude else run.locate('claude'), Path(tmp).resolve(), options.intervene)
