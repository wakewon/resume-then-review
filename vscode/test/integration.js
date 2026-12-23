'use strict';
// Runs inside a real VS Code window that run.py starts with its own profile, the packaged extension and stand-ins for the official clients.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const vscode = require('vscode');

const A = '00000000-0000-4000-8000-000000000001', B = '00000000-0000-4000-8000-000000000002', NAME = 'Resume Then Review';
const GOAL = {id: 'toy', title: '小目标', goal: 'Finish it', criteria: {rows: {description: 'one row', path: 'proof.txt', exact_line: 'rows=1'}}, review_files: []};
const later = ms => new Promise(r => setTimeout(r, ms));
async function until(what, check, ms = 20000) {
  for (const end = Date.now() + ms; Date.now() < end; await later(100)) { const v = await check(); if (v) return v; }
  assert.fail('timed out: ' + what);
}
const tabs = () => vscode.window.tabGroups.all.flatMap(g => g.tabs).filter(t => t.label === NAME);

async function run() {
  const root = fs.realpathSync.native(vscode.workspace.workspaceFolders[0].uri.fsPath), {commands} = vscode;
  const ext = vscode.extensions.getExtension('session-watch-local.session-watch');
  assert.ok(ext, 'the extension is not loaded');
  const host = await ext.activate();
  const known = await commands.getCommands(true);
  for (const c of ext.packageJSON.contributes.commands) assert.ok(known.includes(c.command), c.command);

  // The page's own script must run under its content security policy and report back.
  let drawn = 0;
  const mistakes = [];
  host.calls['page-error'] = ({message}) => { mistakes.push(message); };
  const ready = host.calls.ready;
  host.calls.ready = (...args) => { drawn++; return ready(...args); };
  await commands.executeCommand('sessionWatch.open');
  await until('the page', () => drawn);
  for (const c of ['setup', 'gateway', 'open', 'refresh']) await commands.executeCommand('sessionWatch.' + c);
  assert.equal(tabs().length, 1);
  assert.equal(drawn, 1);

  await until('the first look', () => host.state().state !== 'loading');
  assert.equal(host.state().state, 'missing');
  await commands.executeCommand('sessionWatch.install');
  await until('the installation', () => host.state().state === 'ready');
  const at = host.state().at, view = () => host.state().view, session = () => view().sessions.find(x => x.session === A);

  const plan = await host.ask('hooks-plan', {root});
  await host.ask('hooks-apply', {root, expect: plan.expect});
  await host.ask('enroll', {root, session: A, goals: [GOAL], rules: {monitor: true, idle: 60}, options: {mode: 'managed', external: true}});
  const hook = (event, more = {}) => execFileSync(at.python, ['-E', at.tool, '--home', at.home, 'hook'], {input: JSON.stringify({session_id: A, cwd: root, hook_event_name: event, ...more})});
  hook('UserPromptSubmit', {prompt: 'go'});
  hook('Stop', {last_assistant_message: 'Done.\nWATCH_COMPLETE {"goal":"toy","checks":["rows"]}', stop_hook_active: false, background_tasks: [], session_crons: []});
  await until('the finished goal', () => session()?.goals[0].gate.code === 'quiet');
  execFileSync(at.python, ['-B', '-c', 'import sys,time;sys.path.insert(0,sys.argv[1]);import watch_core as w;t=time.time();w.Store(sys.argv[2]).update(sys.argv[3],"test",lambda d,n:(d.update(last=t-90),d["goals"]["toy"]["candidate"].update(since=t-90),None)[2])', path.dirname(at.tool), at.home, A]);
  await until('the review', () => session().goals[0].reviewed?.verdict === 'rework');
  const need = view().attention.find(a => a.code === 'verdict');
  await host.calls.report({action: need.action});
  await until('the report', () => vscode.window.tabGroups.all.flatMap(g => g.tabs).some(t => /verdict\.md/.test(t.label)));
  await commands.executeCommand('sessionWatch.pauseAll');
  assert.equal(session().goals[0].monitor, false);

  await vscode.window.tabGroups.close(tabs());
  await commands.executeCommand('sessionWatch.open');
  await until('the page again', () => drawn === 2);
  for (const c of ['setup', 'gateway', 'open']) { await commands.executeCommand('sessionWatch.' + c, c === 'open' ? A : undefined); await later(1200); }       // every tab, now with data
  assert.deepEqual(mistakes, []);

  // A step that is running when the window goes away must finish on its own. run.py looks at the record after VS Code has exited.
  fs.writeFileSync(path.join(process.env.RTR_CLIENTS, 'claude.json'), JSON.stringify({tool: at.tool, home: at.home,
    steps: [{sleep: 15}, {type: 'result', subtype: 'success', is_error: false, num_turns: 1, result: 'Next step done.'}]}));
  const quota = {root, session: B, expected_cwd: root, goals: [], rules: {review: 'none', monitor: true}, options: {mode: 'managed', external: true}};
  assert.deepEqual(await host.calls.batch({items: [{op: 'enroll', args: quota}]}), []);
  const tracked = view().sessions.find(x => x.session === B);
  assert.deepEqual([tracked.goals[0].review, tracked.announce, tracked.wrapup], ['none', false, false]);
  hook('StopFailure', {session_id: B, error: 'rate_limit', last_assistant_message: "You've hit your session limit · resets 3:45pm"});
  hook('SessionEnd', {session_id: B, reason: 'other'});
  execFileSync(at.python, ['-B', '-c', 'import sys,time;sys.path.insert(0,sys.argv[1]);import watch_core as w;t=time.time();s=w.Store(sys.argv[2]);s.update(sys.argv[3],"test",lambda d,n:(d["incident"].update(reset_at=t-400,seen=t-900),None)[1]);s.usage_reading({"five_hour":{"used":2,"resets_at":t+9000}})', path.dirname(at.tool), at.home, B]);
  await until('the running step', () => view().sessions.find(x => x.session === B)?.runs.some(r => r.status === 'dispatching'));
  console.log(`window test passed: VS Code ${vscode.version}, extension ${ext.packageJSON.version}`);
}
module.exports = {run};
