'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const core = require('../core');
const gateway = core.settings({...core.defaults, base: 'https://example.invalid/v1/'});

test('gateway addresses are normalised and the endpoint follows the protocol', () => {
  assert.equal(core.endpoint(gateway), 'https://example.invalid/v1/messages');
  assert.equal(core.endpoint(core.settings({...gateway, provider: 'openai', base: 'https://example.invalid/proxy'})), 'https://example.invalid/proxy/v1/chat/completions');
  assert.deepEqual(core.upgraded({provider: 'openai', base: 'https://old.invalid', auth: 'bearer', model: 'm', limit: 512}), {provider: 'openai', base: 'https://old.invalid', auth: 'bearer', model: 'm', max_tokens: 512});
});

test('a stored key is bound to address, protocol and kind of authentication', () => {
  for (const other of [{base: 'https://elsewhere.invalid/v1'}, {provider: 'openai'}, {auth: 'x-api-key'}]) assert.notEqual(core.scope(gateway), core.scope({...gateway, ...other}));
  assert.equal(core.scope(gateway), core.scope({...gateway, model: 'haiku'}));
  assert.equal(core.scope(gateway), '["anthropic","https://example.invalid/v1/messages","bearer"]');      // the form 0.4 stored
  assert.equal('key' in core.settings({...gateway, key: 'do-not-store'}), false);
});

test('unsafe gateway values are refused', () => {
  for (const base of ['http://example.invalid', 'https://user:password@host.invalid', 'https://example.invalid/v1/messages', '[https://g.invalid](https://g.invalid)', 'https://example.invalid?q=1',
    'https://example.invalid#id', 'https://example.invalid\\another', '', 'https:example.invalid']) assert.throws(() => core.settings({...gateway, base}), undefined, base);
  for (const bad of [{auth: 'query-key'}, {provider: 'bad'}, {model: '--live'}, {max_tokens: 0}, {max_tokens: 4097}, {max_tokens: 1.5}]) assert.throws(() => core.settings({...gateway, ...bad}));
});

test('child processes get no credentials or overrides from the environment', () => {
  const parent = {WATCH_OWNER: 'x', WATCH_GATEWAY_API_KEY: 'old', ANTHROPIC_API_KEY: 'k', ANTHROPIC_BASE_URL: 'u', OPENAI_API_KEY: 'k', CLAUDE_CODE_OAUTH_TOKEN: 't', CLAUDE_CODE_USE_BEDROCK: '1', PYTHONPATH: '/x', ELECTRON_RUN_AS_NODE: '1', PATH: '/bin', HOME: '/h', CODEX_HOME: '/c'};
  const env = core.environment(parent);
  assert.deepEqual(Object.keys(env).sort(), ['CODEX_HOME', 'HOME', 'PATH']);
  assert.ok(env.PATH.startsWith('/bin'));
  assert.equal(core.environment(parent, 'new').WATCH_GATEWAY_API_KEY, 'new');
  assert.equal(parent.WATCH_GATEWAY_API_KEY, 'old');
});

test('session ids must be exact lowercase UUIDs', () => {
  assert.ok(core.validId('f1890d55-241d-429a-a066-186b3eaace42'));
  for (const bad of ['--live', 'F1890D55-241D-429A-A066-186B3EAACE42', '', null]) assert.ok(!core.validId(bad));
});

test('versions compare by number', () => {
  assert.ok(core.newer('0.10.0', '0.9.9') && core.newer('0.5.0', '0.4') && core.newer('1.0.0', '0.99.0'));
  assert.ok(!core.newer('0.5.0', '0.5.0') && !core.newer('0.4.9', '0.5.0'));
});

test('folder checks do not accept look-alike neighbours', () => {
  assert.ok(core.inside('/a/b/c.txt', '/a/b') && core.inside('/a/b', '/a/b') && core.inside('/a', '/'));
  if (process.platform === 'win32') {
    assert.ok(core.inside('c:/Work/test.txt', 'C:\\Work'));
    assert.ok(!core.inside('c:/Work/../other.txt', 'C:\\Work'));
    assert.ok(!core.inside('C:\\work\\test.txt', 'C:\\Work'));
  }
  assert.ok(!core.inside('/a/bc', '/a/b') && !core.inside('/a', '/a/b'));
});

test('what is installed is recognised', async t => {
  const prefix = await fs.mkdtemp(path.join(os.tmpdir(), 'rtr-'));
  t.after(() => fs.rm(prefix, {recursive: true}));
  assert.equal(await core.installation(prefix), null);
  await fs.mkdir(path.join(prefix, 'bin'));
  await fs.writeFile(path.join(prefix, 'bin/session-watch'), '#!/bin/sh\n');
  assert.deepEqual(await core.installation(prefix), {version: '0.4'});
  await fs.mkdir(path.join(prefix, 'share/session-watch'), {recursive: true});
  const file = path.join(prefix, 'share/session-watch/install.json');
  await fs.writeFile(file, '{"version":"0.5.0"}');
  assert.deepEqual(await core.installation(prefix), {version: '0.4'});
  await fs.writeFile(file, JSON.stringify({version: '0.5.0', python: 'p', tool: 't', home: 'h', starter: 's'}));
  assert.equal((await core.installation(prefix)).python, 'p');
});

test('links to the official extension keep the whole text', () => {
  const id = 'f1890d55-241d-429a-a066-186b3eaace42', prompt = '修改 A&B #1，50% + "x"\nWATCH_COMPLETE {"goal":"g"}';
  const link = core.claudeLink('vscode', id, prompt);
  assert.ok(!link.includes('+') && !link.includes('#'));
  const url = new URL(link);
  assert.deepEqual([url.protocol, url.host, url.pathname, url.searchParams.get('session'), url.searchParams.get('prompt')], ['vscode:', 'anthropic.claude-code', '/open', id, prompt]);
  assert.equal(core.claudeLink('cursor', id), `cursor://anthropic.claude-code/open?session=${id}`);
});

test('findings are handed back as claims to check, never longer than a prompt should be', () => {
  const goal = {id: 'g', title: '目标', marker: 'WATCH_COMPLETE {"goal":"g","checks":["a"]}'};
  const verdict = {verdict: 'rework', summary: '还差一点。', findings: ['第 3 行有错'], uncertainties: [], next_step: '改第 3 行。'};
  const text = core.reworkPrompt(goal, {verdict, report: '/r/verdict.md'});
  assert.match(text, /核对这些意见是否成立/);
  assert.ok(text.includes('- 第 3 行有错') && !text.includes('无法确认：') && text.endsWith(goal.marker));
  const long = core.reworkPrompt(goal, {verdict: {...verdict, findings: ['长'.repeat(9000)]}, report: '/r/verdict.md'});
  assert.ok(long.length < 2700 && long.includes('/r/verdict.md') && long.endsWith(goal.marker));
});

test('a missing or broken command line part gives a clear message', async () => {
  await assert.rejects(core.call({python: '/nonexistent/python', tool: 'x', home: '/tmp'}, 'overview'), {code: 'no-python'});
  await assert.rejects(core.call({python: process.execPath, tool: 'x', home: '/tmp'}, 'overview'), {code: 'no-answer'});
});

test('programs are only looked up in full paths, never in the current folder', () => {
  const old = process.env.PATH, [a, b] = process.platform === 'win32' ? ['C:\\Tools', 'C:\\Program Files\\X'] : ['/tools', '/opt/x y'];
  process.env.PATH = ['', '.', 'relative', a, `"${b}"`].join(path.delimiter);
  try { assert.deepEqual(core.onPath('python.exe'), [path.join(a, 'python.exe'), path.join(b, 'python.exe')]); }
  finally { process.env.PATH = old; }
});

// Windows ends children that are not detached together with the extension host, while the client they started goes on unattended.
test('a step outlives the extension host that started it', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'rtr-')), step = path.join(dir, 'step.py'), note = path.join(dir, 'pid');
  await fs.writeFile(step, 'import os, sys, time\nnote = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pid")\n'
    + 'with open(note + ".tmp", "w") as f: f.write(str(os.getpid()) + " " + " ".join(sys.argv[3:]))\nos.replace(note + ".tmp", note)\ntime.sleep(30)\n');
  const host = `require(${JSON.stringify(path.join(__dirname, '../core'))}).dispatch({python: process.argv[1], tool: process.argv[2], home: 'h'}, {session: 's', action: 'review', goal: 'g'}, undefined, () => {});
    setInterval(() => { if (require('fs').existsSync(process.argv[3])) process.exit(); }, 50);`;
  execFileSync(process.execPath, ['-e', host, await core.findPython(), step, note], {timeout: 30000});
  const [pid, ...args] = (await fs.readFile(note, 'utf8')).split(' ');
  let ours = false;                                      // the id of a process that has ended may already belong to another program
  t.after(async () => {
    if (ours) process.kill(Number(pid), 'SIGKILL');
    await fs.rm(dir, {recursive: true, force: true, maxRetries: 20, retryDelay: 100});
  });
  await new Promise(r => setTimeout(r, 800));
  assert.doesNotThrow(() => process.kill(Number(pid), 0));
  ours = true;
  assert.deepEqual(args, ['dispatch', 's', '--action', 'review', '--goal', 'g']);
});

test('installer accepts a diagnostic line and rejects incomplete output', () => {
  const info = {version: '1', python: 'p', tool: 'tool', home: 'state', starter: 'start'};
  assert.deepEqual(core.installResult('diagnostic\r\n' + JSON.stringify(info) + '\nfinished'), info);
  assert.throws(() => core.installResult('{"version":"1"}\nwarning'), /安装/);
});
