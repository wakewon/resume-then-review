'use strict';
// Exercise page messages at the host boundary. Invalid requests must not reach the CLI.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const core = require('../core');
const {make, load} = require('./fake-vscode');

async function page(t) {
  const home = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'rtr-page-')));
  const [root, other, known] = ['project', 'other', 'known'].map(name => path.join(home, name));
  for (const dir of [root, other, known]) fs.mkdirSync(dir);
  const extensionPath = path.join(__dirname, '..');
  const f = make({extensionPath, folders: [root]});
  t.after(() => {
    for (const sub of f.context.subscriptions) sub.dispose();
    fs.rmSync(home, {recursive: true, force: true});
  });
  const requests = [], settings = {expect: 'same digest', after: '{}'};
  const view = {projects: [{root: known}], sessions: [], attention: [], usage: {}, ready: []};
  t.mock.method(core, 'installation', async () => ({version: require('../package.json').version, tool: 'unused', home}));
  t.mock.method(core, 'call', async (at, op, args) => {
    if (op === 'poll') return view;
    requests.push({op, args});
    if (op === 'hooks-plan') return {file: path.join(args.root, '.claude/settings.local.json'), ...settings};
    return {};
  });
  const host = await load(f.api, path.join(extensionPath, 'extension.js')).activate(f.context);
  await host.look();
  let seq = 0;
  async function send(call, args = {}) {
    if (!f.seen.panel) await f.api.commands.executeCommand('sessionWatch.open');
    const id = ++seq;
    await f.seen.panel.receive({seq: id, call, args});
    return f.seen.panel.out.find(m => m.reply === id);
  }
  return {...f, root, other, known, requests, settings, send, view, host};
}

test('only workspaces, tracked projects and native selections are accepted as project roots', async t => {
  const {root, other, known, requests, send, answers, api, seen} = await page(t);
  for (const op of ['project-add', 'project-drop', 'enroll', 'sessions', 'goals', 'goal-save', 'goal-delete', 'goal-check',
    'hooks-plan', 'hooks-apply', 'goal-import', 'pick-files', 'open-file', 'open-folder']) {
    assert.equal((await send(op, {root: other})).ok, false, op);
  }
  assert.equal((await send('sessions')).ok, false);
  assert.equal((await send('claude', {session: '00000000-0000-4000-8000-000000000001'})).ok, false);
  assert.deepEqual([requests, seen.messages, seen.ran, seen.opened], [[], [], [], []]);
  for (const dir of [root, known]) assert.ok((await send('sessions', {root: dir})).ok);
  answers.push([{scheme: 'vscode-remote', fsPath: other}], [api.Uri.file(other)]);
  assert.equal((await send('pick-folder')).ok, false);
  assert.equal((await send('pick-folder')).value, other);
  assert.ok((await send('goals', {root: other})).ok);
  seen.panel.dispose();
  assert.equal((await send('goals', {root: other})).ok, false);
});

test('a selected root cannot be redirected to a different folder', async t => {
  const {other, known, requests, send, answers, api} = await page(t);
  answers.push([api.Uri.file(other)]);
  await send('pick-folder');
  fs.rmdirSync(other);
  fs.symlinkSync(known, other, 'junction');
  assert.equal((await send('hooks-plan', {root: other})).ok, false);
  assert.equal((await send('enroll', {root: other})).ok, false);
  assert.deepEqual(requests, []);
});

test('batch enrollment cannot add arbitrary roots, perform a settings write or bypass consent', async t => {
  const {root, other, send, requests} = await page(t);
  const failed = await send('batch', {items: [
    {op: 'enroll', args: {root: other}},
    {op: 'hooks-apply', args: {root, expect: null}},
    {op: 'limits', args: {changes: {paid_usage: 1}}},
    {op: 'rules', args: {changes: {monitor: true}}},
  ]});
  assert.deepEqual(failed.value.map(r => r.i), [0, 1, 2, 3]);
  assert.equal((await send('batch', {items: [{op: 'enroll', args: {root, rules: {monitor: true}}}]})).code, 'cancelled');
  assert.equal((await send('rules', {changes: {monitor: true}})).ok, false);
  assert.deepEqual(requests, []);
});

test('an idle in-place resume needs explicit consent for both setup and edits', async t => {
  const {root, send, requests} = await page(t);
  for (const op of ['enroll', 'configure']) {
    assert.equal((await send(op, {root, options: {when_open: 'idle'}})).code, 'cancelled');
  }
  assert.deepEqual(requests, []);
});

test('a hook preview must match the settings destination, mode and contents', async t => {
  const {root, known, requests, settings, send} = await page(t);
  const {expect} = (await send('hooks-plan', {root})).value;
  for (const args of [{root, expect: null}, {root, expect: settings.expect}, {root: known, expect}, {root, expect, remove: true}]) {
    assert.equal((await send('hooks-apply', args)).code, 'settings-changed');
  }
  settings.after = '{"new":"settings"}';
  assert.equal((await send('hooks-apply', {root, expect})).code, 'settings-changed');
  assert.ok(requests.every(r => r.op === 'hooks-plan'));
  const preview = await send('hooks-plan', {root});
  assert.ok((await send('hooks-apply', {root, expect: preview.value.expect})).ok);
  assert.deepEqual(requests.at(-1), {op: 'hooks-apply', args: {root, expect: settings.expect, remove: false}});
});

test('preview preserves old and new tracker commands without exposing unrelated settings', async t => {
  const {root, other, settings, send, seen, requests} = await page(t);
  const makeSettings = command => JSON.stringify({env: {PRIVATE: 'unrelated-env'}, hooks: {
    Stop: [{hooks: [{command: 'python unrelated-watch.py --home other hook'}, {command, env: {TOKEN: 'unrelated-token'}}]}],
    SessionStart: [{hooks: [{command: 'unrelated-hook'}]}],
  }});
  settings.before = makeSettings('python /old/watch.py --home old hook');
  settings.after = makeSettings("& 'python' 'watch.py' '--home' 'new' 'hook'");
  settings.file = path.join(other, '.claude/settings.local.json');
  const {before, after, expect} = (await send('hooks-plan', {root})).value;
  assert.match(before, /old\/watch\.py/);
  assert.match(after, /'new'/);
  assert.doesNotMatch(JSON.stringify(seen.panel.out), /unrelated/);
  assert.equal((await send('hooks-apply', {root, expect})).code, 'cancelled');
  assert.ok(requests.every(r => r.op === 'hooks-plan'));
});

test('a closed page cannot route its pending picker response to a replacement page', async t => {
  const {send, api, other, seen} = await page(t);
  await send('ready');
  const previous = seen.panel;
  let resolve;
  api.window.showOpenDialog = () => new Promise(r => { resolve = r; });
  const pending = previous.receive({call: 'pick-folder', seq: 99});
  previous.dispose();
  await send('ready');
  resolve([api.Uri.file(other)]);
  await pending;
  assert.equal(seen.panel.out.some(m => m.reply === 99), false);
  assert.equal((await send('sessions', {root: other})).ok, false);
});

test('retry needs first-use consent and flagged material still needs separate approval', async t => {
  const {send, answers, requests} = await page(t);
  assert.equal((await send('retry')).code, 'cancelled');
  answers.push('明白，开启');
  assert.ok((await send('retry')).ok);
  assert.equal((await send('retry', {allow_flagged: true})).code, 'cancelled');
  assert.equal((await send('limits', {changes: {paid_usage: 1}})).code, 'cancelled');
  const wide = await send('limits', {changes: {broad_read: 1}});
  if (process.platform === 'win32') assert.match(wide.message, /仍然能删除文件/);       // not on offer there, so nothing to agree to
  else assert.equal(wide.code, 'cancelled');
  assert.deepEqual(requests, [{op: 'retry', args: {}}]);
  answers.push('仍然送审');
  assert.ok((await send('retry', {allow_flagged: true})).ok);
});

test('automatic review binds the key to its configuration and drops inherited bindings', () => {
  const config = {...core.defaults, base: 'https://example.invalid'};
  const env = core.environment({WATCH_GATEWAY_CONFIG: 'old', watch_gateway_api_key: 'other'}, 'new', config);
  assert.deepEqual(JSON.parse(env.WATCH_GATEWAY_CONFIG), config);
  assert.equal(env.WATCH_GATEWAY_API_KEY, 'new');
  assert.equal(env.watch_gateway_api_key, undefined);
  assert.equal(core.environment(env).WATCH_GATEWAY_CONFIG, undefined);
  assert.throws(() => core.dispatch({}, {}, 'key'), /网关配置/);
});

test('a VS Code observer can assess a checkpoint with its bound gateway while a terminal runs', async t => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'rtr-checkpoint-'));
  const extensionPath = path.join(__dirname, '..');
  const f = make({extensionPath, folders: []});
  t.after(() => {
    for (const sub of f.context.subscriptions) sub.dispose();
    fs.rmSync(home, {recursive: true, force: true});
  });
  const config = {...core.defaults, base: 'https://fixture.invalid'};
  const x = {session: '00000000-0000-4000-8000-000000000001', goals: [], runs: [],
    incident: {id: 'event'}, checkpoint: {pending: true}};
  const view = {projects: [], sessions: [x], attention: [], usage: {}, ready: [], mine: false, judge: config};
  const sent = [];
  t.mock.method(core, 'installation', async () => ({version: require('../package.json').version, tool: 'unused', home}));
  t.mock.method(core, 'call', async (at, op, args, key) => {
    if (op === 'poll') return view;
    if (op === 'assess-checkpoint') {
      sent.push({args,key});
      x.checkpoint.pending = false;
      return true;
    }
  });
  const host = await load(f.api, path.join(extensionPath, 'extension.js')).activate(f.context);
  await host.look();
  assert.equal(sent.length, 0);
  await f.context.secrets.store(core.secretName, JSON.stringify({scope:core.scope(config), key:'fixture'}));
  await host.look();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(sent, [{args:{session:x.session, incident:'event', config},key:'fixture'}]);
});

function tracked(view, root) {
  const session = '00000000-0000-4000-8000-000000000001';
  view.now = 10000;
  view.sessions.push({session, root, title: '[go](command:fixture)', goals: [], runs: [], presence: 'idle'});
  return session;
}

test('imported automatic steps wait for consent, and a refusal cannot spin', async t => {
  const {view, host, root, seen, send, answers} = await page(t);
  const session = tracked(view, root);
  view.ready.push({session, action: 'resume', goal: null});
  let starts = 0;
  t.mock.method(core, 'dispatch', (at, item, key, done) => { starts++; done(); });
  await host.look();
  await new Promise(resolve => setImmediate(resolve));
  await host.look();
  assert.equal(starts, 0);
  assert.equal(seen.messages.filter(m => m.modal).length, 1);
  answers.push('明白，开启');
  assert.ok((await send('monitor', {session, goal: 'toy', on: true})).ok);
  await host.look();
  await host.look();
  assert.equal(starts, 1);
});

test('retry failed notification claims, announce involuntary stops and escape title links', async t => {
  const {view, host, root, seen} = await page(t);
  const session = tracked(view, root);
  const original = core.call, claims = [];
  t.mock.method(core, 'call', async (at, op, args) => {
    if (op !== 'ack') return original(at, op, args);
    claims.push(args.key);
    if (claims.length === 1) throw Error('temporary');
    return true;
  });
  view.sessions[0].runs.push({id: 'one', action: 'resume', ts: view.now, status: 'stopped', reason: 'conflict'});
  await host.look();
  await new Promise(resolve => setTimeout(resolve, 25));
  view.attention.push({session, code: 'blocked', key: 'two', step: 'resume', why: 'login'});
  await host.look();
  await new Promise(resolve => setTimeout(resolve, 25));
  assert.deepEqual(claims, ['one', 'one', 'two']);
  const notices = seen.messages.filter(m => m.kind === 'warn');
  assert.equal(notices.length, 2);
  for (const {message} of notices) {
    assert.match(message, /go/);
    assert.doesNotMatch(message, /\]\s*\(/);
  }
});

test('gateway status survives JSON key reordering', async t => {
  const {view, host, state, send, seen} = await page(t);
  const config = {...core.defaults, base: 'https://fixture.invalid'};
  const sorted = Object.entries(config).sort(([a], [b]) => a.localeCompare(b));
  state.set('gatewayTested', JSON.stringify(Object.fromEntries(sorted)));
  view.judge = Object.fromEntries(sorted.reverse());
  await host.look();
  await send('ready');
  assert.equal(seen.panel.out.filter(m => m.push === 'state').at(-1).value.gateway.tested, true);
});
