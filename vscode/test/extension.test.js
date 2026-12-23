'use strict';
// The extension host with the real command line part; Claude Code and Codex are the stand-ins from test_run.py.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const core = require('../core');
const {make, load} = require('./fake-vscode');

const repo = path.join(__dirname, '../..'), extensionPath = path.join(__dirname, '..');
const A = '00000000-0000-4000-8000-000000000001', B = '00000000-0000-4000-8000-000000000002';
const GOAL = {id: 'toy', title: '小目标', goal: 'Finish it', criteria: {rows: {description: 'one row', path: 'proof.txt', exact_line: 'rows=1'}}, review_files: []};
const LINE = 'WATCH_COMPLETE {"goal":"toy","checks":["rows"]}';
const win = process.platform === 'win32';
const SETUP = `
import json, os, pathlib, sys
sys.path.insert(0, sys.argv[1]); import test_run as t
b = pathlib.Path(sys.argv[2]); b.mkdir()
prelude = t.fixtures(b)
if os.name == "nt": (b / "prelude.py").write_text(prelude, encoding="utf-8")
(b / "claude.json").write_text(json.dumps({"tool": sys.argv[3] + "/share/session-watch/watch.py", "home": sys.argv[4], "steps": [t.OK]}))
(b / "codex.json").write_text(json.dumps({"verdict": t.verdict("rework", "line 3 is wrong")}))
`;
const later = ms => new Promise(r => setTimeout(r, ms));
async function until(what, check, ms = 40000) {           // only an upper bound, for a busy computer
  for (const end = Date.now() + ms; Date.now() < end; await later(50)) { const v = await check(); if (v) return v; }
  assert.fail('timed out: ' + what);
}

async function world(t, {install = true} = {}) {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'rtr-')));
  const w = {dir, root: path.join(dir, 'project'), prefix: path.join(dir, 'local'), home: path.join(dir, 'state'), bin: path.join(dir, 'bin'), windows: []};
  fs.mkdirSync(w.root);
  fs.writeFileSync(path.join(w.root, 'proof.txt'), 'rows=1\n');
  w.python = await core.findPython();
  execFileSync(w.python, ['-B', '-c', SETUP, repo, w.bin, w.prefix, w.home]);
  const old = {...process.env};
  process.env.PATH = win ? [w.bin, path.dirname(w.python)].join(path.delimiter) : [w.bin, '/usr/bin', '/bin'].join(path.delimiter);
  process.env.XDG_STATE_HOME = path.join(dir, 'xdg');
  if (install) execFileSync(w.python, ['-B', path.join(repo, 'install.py'), '--prefix', w.prefix, '--home', w.home]);
  if (win && install) {
    // Windows cannot execute the shebang fixtures. Adapt only the disposable
    // copy, keeping client resolution independent of any real installation.
    fs.appendFileSync(path.join(w.prefix, 'share/session-watch/watch_run.py'), fs.readFileSync(path.join(w.bin, 'prelude.py')));
  }
  w.window = async (more = {}) => {
    const fake = make({extensionPath, folders: [w.root], settings: {prefix: w.prefix}, name: 'one', ...more});
    fake.module = load(fake.api, path.join(extensionPath, 'extension.js'));
    if (more.before) more.before(fake);
    fake.host = await fake.module.activate(fake.context);
    w.windows.push(fake);
    await fake.host.look();
    fake.page = async (call, args) => {
      if (!fake.seen.panel) await fake.api.commands.executeCommand('sessionWatch.open');
      const seq = ++w.seq;
      await fake.seen.panel.receive({call, args, seq});
      return fake.seen.panel.out.find(m => m.reply === seq);
    };
    fake.view = () => fake.host.state().view;
    return fake;
  };
  w.seq = 0;
  w.hook = (event, more = {}) => execFileSync(w.python, ['-E', path.join(w.prefix, 'share/session-watch/watch.py'), '--home', w.home, 'hook'], {input: JSON.stringify({session_id: A, cwd: w.root, hook_event_name: event, ...more})}).toString();
  w.change = code => execFileSync(w.python, ['-B', '-c', `import sys, time\nsys.path.insert(0, sys.argv[1])\nimport watch_core as w\nst = w.Store(sys.argv[2]); A = "${A}"; t = time.time()\n${code}`, repo, w.home]);
  t.after(async () => {
    for (const x of w.windows) { x.context.subscriptions.forEach(s => s.dispose()); }
    await later(100);
    Object.assign(process.env, old);
    if (!old.XDG_STATE_HOME) delete process.env.XDG_STATE_HOME;
    fs.rmSync(dir, {recursive: true, force: true, maxRetries: 40, retryDelay: 250});      // a finished step may need a moment to exit
  });
  return w;
}
async function hooks(one, root) {
  const plan = (await one.page('hooks-plan', {root})).value;
  assert.equal(plan.changed, true);
  assert.ok((await one.page('hooks-apply', {root, expect: plan.expect})).ok);
}
const enroll = (monitor = true) => ({root: null, session: A, goals: [GOAL], rules: {monitor, idle: 60}, options: {mode: 'managed', external: true}});

test('installing, updating and refusing to work with an old command line part', async t => {
  const w = await world(t, {install: false}), one = await w.window();
  assert.equal(one.host.state().state, 'missing');
  assert.match(one.seen.status.text, /待安装/);
  assert.match((await one.page('goals', {})).message, /先安装/);
  const made = await one.page('install', {});
  assert.ok(made.ok, made.message);
  assert.equal(one.host.state().state, 'ready');
  assert.equal(one.host.state().at.home, path.join(w.dir, 'xdg/session-watch'));        // the usual place, private
  if (!win) assert.equal(fs.statSync(one.host.state().at.home).mode & 0o777, 0o700);
  assert.equal(one.seen.status.visible, false);                                           // nothing tracked, nothing to show
  fs.writeFileSync(path.join(w.prefix, 'share/session-watch/install.json'), JSON.stringify({...one.host.state().at, version: '0.4.9'}));
  await one.host.look();
  assert.equal(one.host.state().state, 'old');
  assert.match((await one.page('enroll', enroll())).message, /先更新/);
});

test('the page can only do what is on the list, and only inside known projects', async t => {
  const w = await world(t), one = await w.window();
  for (const call of ['shell', 'dispatch', 'poll', 'judge-save', 'constructor', '__proto__', 'toString']) assert.equal((await one.page(call, {})).message, '不支持的操作。', call);
  await one.page('project-add', {root: w.root});
  fs.writeFileSync(path.join(w.dir, 'outside.txt'), 'x');
  if (win) fs.symlinkSync(w.dir, path.join(w.root, 'link'), 'junction');
  else fs.symlinkSync(path.join(w.dir, 'outside.txt'), path.join(w.root, 'link.txt'));
  for (const args of [{root: w.root, file: '../outside.txt'}, {root: w.root, file: win ? 'link/outside.txt' : 'link.txt'}, {root: w.dir, file: 'outside.txt'}]) assert.equal((await one.page('open-file', args)).ok, false);
  assert.ok((await one.page('open-file', {root: w.root, file: 'proof.txt'})).ok);
  assert.deepEqual(one.seen.documents, [path.join(w.root, 'proof.txt')]);
  one.answers.push([one.api.Uri.file(path.join(w.dir, 'outside.txt'))]);
  assert.match((await one.page('pick-files', {root: w.root})).message, /项目文件夹里/);
  one.answers.push([one.api.Uri.file(path.join(w.root, 'proof.txt'))]);
  assert.deepEqual((await one.page('pick-files', {root: w.root})).value, ['proof.txt']);
  await one.seen.panel.receive({call: 5});
  await one.seen.panel.receive(null);
  assert.match(one.seen.panel.webview.html, /default-src 'none'; style-src fake:; script-src 'nonce-[A-Za-z0-9+/=]{24}'/);
  assert.doesNotMatch(one.seen.panel.webview.html, /\{\{/);
});

test('automatic steps start only after one explanation, and destructive actions always ask', async t => {
  const w = await world(t), one = await w.window(), args = {...enroll(), root: w.root};
  one.answers.push(undefined);
  assert.equal((await one.page('enroll', args)).code, 'cancelled');
  assert.equal(one.view().sessions.length, 0);
  one.answers.push('明白，开启');
  assert.ok((await one.page('enroll', args)).ok);
  assert.ok((await one.page('monitor', {session: A, goal: 'toy', on: false})).ok);
  assert.ok((await one.page('monitor', {session: A, goal: 'toy', on: true})).ok);
  assert.equal(one.seen.messages.filter(m => m.modal).length, 2);                         // declined once, accepted once, then never again
  assert.match(one.seen.status.text, /监控 1/);
  for (const [call, extra] of [['forget', {}], ['disable', {}], ['purge', {days: 30}]]) {
    one.answers.push(undefined);
    assert.equal((await one.page(call, call === 'purge' ? extra : {session: A})).code, 'cancelled', call);
  }
  assert.equal(one.view().sessions[0].enabled, true);
  const failed = (await one.page('batch', {items: [{op: 'monitor', args: {session: A, goal: 'none', on: true}}, {op: 'dispatch', args: {}}, {op: 'configure', args: {session: A, options: {title: '新名字'}}}]})).value;
  assert.deepEqual(failed.map(f => f.i), [0, 1]);
  assert.equal(one.view().sessions[0].title, '新名字');
  await one.api.commands.executeCommand('sessionWatch.pauseAll');
  assert.match(one.seen.messages.at(-1).message, /已暂停 1 个目标/);
  one.answers.push('删除记录');
  assert.ok((await one.page('forget', {session: A})).ok);
  assert.equal(one.view().sessions.length, 0);
});

test('a session in a folder with settings of its own gets its own hooks', async t => {
  const w = await world(t), one = await w.window(), sub = path.join(w.root, '子 目录');
  fs.mkdirSync(sub);
  await hooks(one, w.root);
  await one.page('project-add', {root: w.root});
  assert.equal((await one.page('hooks-plan', {root: sub})).ok, false);                    // nothing to do with a session yet
  w.hook('SessionEnd', {cwd: sub, reason: 'other'});
  const {sessions} = (await one.page('sessions', {root: w.root})).value;
  assert.deepEqual([sessions[0].hooks.root, sessions[0].hooks.state], [sub, 'none']);
  one.context.globalState.update('consent', 1);
  assert.ok((await one.page('enroll', {...enroll(), root: w.root, expected_cwd: sub})).ok);
  const [need] = one.view().attention;
  assert.deepEqual([need.code, need.root, need.project, need.state], ['hooks', sub, w.root, 'none']);
  assert.match(one.seen.tree.provider.getTreeItem(one.seen.tree.provider.getChildren()[0]).description, /1 项待处理/);
  await hooks(one, sub);
  assert.ok(fs.existsSync(path.join(sub, '.claude/settings.local.json')));
  assert.deepEqual([one.view().attention, one.view().projects.map(p => p.root), one.view().projects[0].folders.map(f => [f.root, f.hooks.state])], [[], [w.root], [[sub, 'ok']]]);
  for (const call of ['project-add', 'goals', 'enroll']) assert.equal((await one.page(call, {root: sub})).ok, false, call);      // good for its hooks only
});

test('a finished goal is reviewed by one window and reported once', async t => {
  const w = await world(t);
  const one = await w.window({before: f => f.context.globalState.update('consent', 1)}), two = await w.window({name: 'two', folders: []});
  assert.ok((await one.page('enroll', {...enroll(), root: w.root})).ok);
  assert.deepEqual(one.view().attention.map(a => a.code), ['hooks']);                     // the first thing to do in a new project
  await hooks(one, w.root);
  assert.deepEqual(one.view().attention, []);
  w.hook('SessionStart', {source: 'startup', session_title: '解析器'});
  w.hook('UserPromptSubmit', {prompt: 'go'});
  w.hook('Stop', {last_assistant_message: 'Done.\n' + LINE, stop_hook_active: false, background_tasks: [], session_crons: []});
  await until('the hook event to be noticed', () => one.view().sessions[0]?.goals[0].gate.code === 'quiet');
  assert.equal(one.view().sessions[0].title, '解析器');
  w.change('st.update(A, "test", lambda d, now: (d.update(last=t - 90), d["goals"]["toy"]["candidate"].update(since=t - 90), None)[2])');
  await until('the verdict', () => one.view().sessions[0].goals[0].reviewed?.verdict === 'rework' && two.view().sessions[0]?.goals[0].reviewed);
  await until('the message', () => [one, two].some(x => x.seen.messages.some(m => /需要修改/.test(m.message))));
  await later(300);
  const told = [one, two].map(x => x.seen.messages.filter(m => /审阅结论/.test(m.message)));
  assert.deepEqual(told.map(x => x.length), [1, 0]);                                      // the window with the project open
  assert.deepEqual(told[0][0].buttons, ['查看意见', '带回 Claude 修改']);
  assert.equal(fs.readFileSync(path.join(w.bin, 'codex.log'), 'utf8').trim().split('\n').length, 1);
  const need = one.view().attention.find(a => a.code === 'verdict');
  assert.match(one.seen.status.text, /待处理 1/);
  assert.equal(one.seen.tree.badge.value, 1);

  await one.page('rework', {action: need.action});
  assert.equal(new URL(one.seen.opened[0]).searchParams.get('session'), A);
  assert.ok(one.seen.clipboard.includes('line 3 is wrong') && one.seen.clipboard.endsWith(LINE));
  await one.page('report', {action: need.action});
  assert.match(String(one.seen.ran.at(-1)), /markdown\.showPreview.*verdict\.md/);
  await one.page('codex', {action: need.action});
  assert.match(one.seen.opened.at(-1), /^codex:\/\/threads\//);
  assert.ok((await one.page('accept', {session: A, goal: 'toy'})).ok);
  assert.deepEqual([one.view().attention.length, one.view().sessions[0].goals[0].monitor], [0, false]);

  const tree = one.seen.tree.provider, [project] = tree.getChildren(), [x] = tree.getChildren(project), [g] = tree.getChildren(x);
  assert.deepEqual([project, x, g].map(n => tree.getTreeItem(n).label), ['project', '解析器', '小目标']);
  assert.match(tree.getTreeItem(g).description, /由你确认完成/);
});

test('a session is continued after its limit reset', async t => {
  const w = await world(t), one = await w.window({before: f => f.context.globalState.update('consent', 1)});
  await one.page('enroll', {...enroll(), root: w.root});
  await hooks(one, w.root);
  w.hook('UserPromptSubmit', {prompt: 'go'});
  w.hook('StopFailure', {error: 'rate_limit', last_assistant_message: "You've hit your session limit · resets 3:45pm"});
  w.hook('SessionEnd', {reason: 'other'});
  w.change('st.update(A, "test", lambda d, now: (d["incident"].update(reset_at=t - 400, seen=t - 900), None)[1]); st.usage_reading({"five_hour": {"used": 2, "resets_at": t + 9000}})');
  await until('the continuation', () => one.view().sessions[0].runs.some(r => r.status === 'recovered'));
  await until('the message', () => one.seen.messages.some(m => /本次自动续跑已结束，目标还没有完成/.test(m.message)));
  assert.deepEqual(one.view().attention.map(a => a.code), ['unfinished']);
  const call = fs.readFileSync(path.join(w.bin, 'claude.log'), 'utf8').trim().split('\n').map(JSON.parse).find(x => x.argv.includes('--resume'));
  assert.equal(call.cwd, w.root);
});

test('pause in a second window also stops work queued before the CLI starts', async t => {
  const w = await world(t);
  const one = await w.window({before: f => f.context.globalState.update('consent', 1)}), two = await w.window({name: 'two'});
  const items = [A, B].map(session => ({op: 'enroll', args: {...enroll(), session, root: w.root}}));
  assert.deepEqual((await one.page('batch', {items})).value, []);
  // Hold just the spawn. Once released, both real dispatch processes see the same paused database.
  const dispatch = core.dispatch, queued = [];
  t.mock.method(core, 'dispatch', (at, item, key, done, config) => {
    queued.push({item, release: () => new Promise(resolve => dispatch(at, item, key, () => { done(); resolve(); }, config))});
  });
  w.hook('Stop', {last_assistant_message: LINE, stop_hook_active: false, background_tasks: [], session_crons: []});
  w.hook('StopFailure', {session_id: B, error: 'rate_limit'});
  w.hook('SessionEnd', {session_id: B, reason: 'other'});
  w.change(`
st.update(A, "test", lambda d, now: (d.update(last=t - 90), d["goals"]["toy"]["candidate"].update(since=t - 90), None)[2])
st.update("${B}", "test", lambda d, now: d["incident"].update(reset_at=t - 400, seen=t - 900))
st.usage_reading({"five_hour": {"used": 2, "resets_at": t + 9000}, "seven_day": {"used": 5, "resets_at": t + 86400}})
`);
  await Promise.all([one.host.look(), two.host.look()]);
  await until('both steps queued', () => queued.length === 2);
  assert.deepEqual(queued.map(x => x.item.action).sort(), ['resume', 'review']);
  assert.equal(two.view().mine, false);
  await two.api.commands.executeCommand('sessionWatch.pauseAll');
  await Promise.all(queued.map(x => x.release()));
  await one.host.look();
  for (const session of one.view().sessions) {
    assert.equal(session.goals[0].monitor, false);
    assert.deepEqual(session.runs, []);
  }
  assert.equal(fs.existsSync(path.join(w.bin, 'codex.log')), false);
  const log = path.join(w.bin, 'claude.log');
  assert.ok(!fs.existsSync(log) || !fs.readFileSync(log, 'utf8').includes('--resume'));
});

test('opening a session respects where it lives', async t => {
  const w = await world(t), one = await w.window();
  const other = path.join(w.dir, 'other');
  fs.mkdirSync(other);
  one.answers.push([one.api.Uri.file(other)]);
  assert.equal((await one.page('pick-folder', {})).value, other);
  await one.page('enroll', {...enroll(false), root: w.root});
  await one.page('enroll', {...enroll(false), root: other, session: B});
  await one.page('claude', {session: A, prompt: '继续 A&B'});
  assert.equal(new URL(one.seen.opened[0]).searchParams.get('prompt'), '继续 A&B');
  one.answers.push('在新窗口打开项目');
  await one.page('claude', {session: B, prompt: 'x'});
  assert.deepEqual(one.seen.ran.at(-1).slice(0, 2), ['vscode.openFolder', 'file://' + other]);
  assert.equal(one.seen.opened.length, 1);
  fs.writeFileSync(path.join(w.bin, 'claude.json'), JSON.stringify({agents: [{kind: 'interactive', sessionId: A, cwd: w.root, status: 'idle', name: 'n'}]}));
  w.change('st.update(A, "test", lambda d, now: d.update(client="cli"))');
  await one.host.look();
  await one.page('claude', {session: A});
  assert.match(one.seen.messages.at(-1).message, /还在终端里开着/);
  assert.equal(one.seen.opened.length, 1);

  const id = (await one.page('enroll', {...enroll(false), root: w.root, session: undefined})).value.session;
  await one.page('terminal', {session: id, prompt: 'p; rm -rf x'});
  const {shellPath, shellArgs, cwd} = one.seen.terminals[0];
  assert.deepEqual([shellPath, cwd, shellArgs.slice(-5)], [one.host.state().at.python, w.root, ['run-owned', id, '--new', '--prompt', 'p; rm -rf x']]);       // separate arguments, no shell
  assert.equal((await one.page('terminal', {session: A})).ok, false);
});

test('gateway settings from 0.4 move once, and a key never leaves its address', async t => {
  const w = await world(t);
  fs.mkdirSync(w.home, {recursive: true});
  fs.writeFileSync(path.join(w.home, 'vscode-defaults.json'), JSON.stringify({provider: 'anthropic', base: 'https://gateway.invalid', auth: 'bearer', model: 'm', limit: 256}));
  const one = await w.window();
  assert.deepEqual(one.view().judge, {provider: 'anthropic', base: 'https://gateway.invalid', auth: 'bearer', model: 'm', max_tokens: 256});
  one.secrets.set(core.secretName, JSON.stringify({scope: core.scope(one.view().judge), key: 'secret-value'}));
  const gateway = async () => { await one.page('ready', {}); return one.seen.panel.out.filter(m => m.push === 'state').at(-1).value.gateway; };
  assert.deepEqual([(await gateway()).key, (await gateway()).tested], [true, false]);
  await one.page('gateway-save', {config: {...one.view().judge, base: 'https://elsewhere.invalid'}});
  assert.deepEqual([(await gateway()).key, (await gateway()).stored], [false, true]);
  assert.ok(!JSON.stringify(one.seen.panel.out).includes('secret-value'));
  assert.equal((await one.page('gateway-test', {config: one.view().judge})).code, 'cancelled');       // asks for a key instead of sending the old one
  assert.match(one.seen.messages.at(-1).prompt, /https:\/\/elsewhere\.invalid\/v1\/messages/);
  assert.equal((await one.page('gateway-save', {config: {...one.view().judge, base: 'http://plain.invalid'}})).ok, false);
});

test('closing a window frees the watch for the next one', async t => {
  const w = await world(t), one = await w.window(), two = await w.window({name: 'two'});
  assert.deepEqual([one.view().mine, two.view().mine], [true, false]);
  await one.module.deactivate();
  await two.host.look();
  assert.equal(two.view().mine, true);
});
