'use strict';
// Every stable code the command line part can send must have a sentence, so nothing reaches the user as "marker-checks".
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const T = require('../media/text');
const source = ['watch_core.py', 'watch_run.py', 'watch_setup.py', 'watch_cli.py'].map(f => fs.readFileSync(path.join(__dirname, '../..', f), 'utf8')).join('\n');
const found = (pattern, group = 1) => [...new Set([...source.matchAll(pattern)].map(m => m[group]))].filter(x => !x.endsWith('-'));
const session = (more = {}) => ({session: 's', enabled: true, mode: 'managed', phase: 'idle', presence: 'idle', heard: 1, jobs: [], runs: [], goals: [], resume: {code: 'no-incident'}, ...more});
const goal = (code, more = {}) => ({id: 'g', title: '目标', enabled: true, monitor: true, note: null, reviewed: null, gate: {code, text: 'ENGLISH', until: 1e9}, ...more});
const chinese = (s, where) => { assert.ok(typeof s === 'string' && /[\u4e00-\u9fff]/.test(s), `${where}: ${s}`); assert.doesNotMatch(s, /ENGLISH|undefined|null|\[object/, where); };

test('refusals and reasons', () => {
  const codes = [...found(/Problem\("([a-z-]+)"/g), ...found(/"reason": "([a-z-]+)"/g), ...found(/else "([a-z]+-[a-z-]+)"/g).filter(c => c in T.PROBLEM)];
  assert.ok(codes.length > 50, String(codes.length));
  for (const code of codes) {
    assert.ok(code in T.PROBLEM, code);
    chinese(T.problem(code, {file: 'a.txt', field: 'goal', goal: 'g', check: 'c'}, 'Judge endpoint returned HTTP 500'), code);
  }
  chinese(T.problem('something-new'), 'unknown code');
});

test('gates: every goal and session state', () => {
  const codes = found(/gate\("([a-z-]+)"/g), incident = {kind: 'five_hour', cause: 'limit', reset_at: 1e9};
  const resume = ['checkpoint', 'grace', 'idle-check', 'native', 'native-first', 'native-off', 'no-incident', 'no-reset', 'observe', 'goals-done', 'owner', 'open', 'resume-cap', 'spacing', 'unconfirmed', 'used-up', 'login', 'changed'];
  assert.deepEqual(resume.filter(c => !codes.includes(c)), []);
  for (const code of codes) {
    assert.ok(['ok', 'run', 'wait', 'you', 'off'].includes(T.goalTone(goal(code), session())), code);
    if (!resume.includes(code)) for (const monitor of [true, false]) chinese(T.goalText(goal(code, {monitor, finished: code === 'finished' ? 1e9 : null}), session()), code);
    const text = T.limitText(session({incident, resume: {code, text: 'ENGLISH', until: 1e9}, goals: [goal('quota')]}));
    if (!['no-incident', 'finished', 'disabled', 'untracked', 'login', 'changed', 'clock', 'attempts', 'marker', 'same', 'suspended', 'close', 'quiet', 'idle-unknown', 'result', 'again', 'quota'].includes(code)) chinese(text, 'limit ' + code);
  }
});

test('quota-only status describes the selected recovery policy and client state', () => {
  const g = goal('tracking', {review: 'none'});
  assert.match(T.goalText(g, session({mode: 'observe'})), /仅提醒/);
  assert.match(T.goalText(g, session({external: true})), /正在监控额度/);
  assert.match(T.goalText(g, session({external: false})), /确认外部作业/);
  assert.match(T.goalText({...g, monitor: false}, session()), /监控已暂停/);
  assert.match(T.DUE.open, /会话未关闭.*原窗口/);
  assert.match(T.problem('open'), /已在其他客户端中打开/);
  assert.equal(T.stateText(session()), '空闲');
  assert.equal(T.stateText(session({presence: 'busy'})), '运行中');
});

test('a successful process with denied tools calls for a decision, not a completion', () => {
  const run = {action: 'resume', status: 'recovered', denied: ['Bash', 'Read'], how: 'idle'};
  assert.doesNotMatch(T.runText(run), /完成/);
  assert.match(T.runText(run), /核对权限/);
  const [message] = T.attention({code: 'waiting', needs: 'permission review'}, session({runs: [run]}));
  assert.match(message, /Bash、Read/);
  assert.match(message, /暂不自动重试/);
});

test('distinguish suspected checkpoints, approvals, native attempts and late GUI prompts', () => {
  assert.match(T.runText({action: 'resume', status: 'submitted', how: 'mod'}), /原进程.*待核实/);
  assert.match(T.runText({action: 'resume', status: 'uncertain', how: 'mod', reason: 'mod-unknown'}), /暂不补发/);
  assert.match(T.eventText({event: 'UserPromptSubmit', detail: {client: 'claude-vscode', mod: true}}), /原进程 Mod/);
  const show = incident => T.limitText(session({incident, goals: [goal('quota')]}));
  assert.match(show({cause: 'suspected'}), /疑似.*未完成.*不自动续跑/);
  assert.match(show({cause: 'suspected', needs_input: true}), /待确认/);
  assert.match(show({cause: 'limit', native: 'quota_auto_resume_stale'}), /按回车/);
  assert.match(show({cause: 'limit', attempted: true}), /暂不重复启动.*待核实/);
  assert.match(T.eventText({event: 'UserPromptSubmit', detail: {client: 'claude-vscode', watcher: false}}), /VS Code 客户端/);
  assert.match(T.eventText({event: 'UserPromptSubmit', detail: {watcher: true}}), /监控器启动的 CLI/);
  assert.match(T.eventText({event: 'Notification', detail: {type: 'quota_auto_resume_fired'}}), /官方尝试续跑/);
});

test('notes about completions', () => {
  for (const code of [...found(/"code": "([a-z-]+)"/g).filter(c => !['done', 'gateway', 'database', 'hooks', 'login'].includes(c)), 'marker-none', 'marker-broken', 'criterion', 'file-missing', 'bundle-large']) {
    chinese(T.noteText({code, check: 'c', file: 'f', missing: ['a'], extra: ['b']}), code);
    chinese(T.goalText(goal('marker', {note: {code, missing: ['a']}}), session()), code);
  }
});

test('attention: a sentence and buttons the page knows', () => {
  const actions = fs.readFileSync(path.join(__dirname, '../media/app.js'), 'utf8');
  const x = session({goals: [goal('same', {marker: 'WATCH_COMPLETE {}'})], runs: [{id: 'r', action: 'review', status: 'hold', reason: 'credential', file: 'a'}, {id: 'u', action: 'resume', status: 'partial', reason: 'max-turns'}]});
  const codes = [...new Set([...found(/\badd\("([a-z-]+)"/g).filter(c => !(c in T.CHECK)), 'hooks'])];
  assert.ok(codes.length > 14, String(codes));
  for (const code of codes) {
    const [say, buttons] = T.attention({code, session: 's', goal: 'g', state: 'none', why: 'open', step: 'resume', needs: 'permission prompt', how: 'gui', verdict: 'wait', action: code === 'unfinished' ? 'u' : 'r', note: {code: 'marker-checks', missing: ['a']}}, x);
    chinese(say, code);
    assert.doesNotMatch(say, /。。/, code);
    for (const [label, action] of buttons) {
      assert.ok(label, code);
      assert.ok(actions.includes(`case '${action}'`) || ['report', 'rework', 'codex', 'packet'].includes(action), `${code}: ${action}`);
    }
  }
});

test('events, runs, checks and limits', () => {
  for (const name of [...found(/_event\(c, [^,]+(?:\[[^\]]*\])?, "([A-Za-z-]+)"/g), ...found(/self\.update\(s, "([a-z-]+)"/g)]) assert.ok(name in T.EVENT, name);
  for (const action of ['resume', 'review']) for (const status of ['claimed', 'dispatching', 'recovered', 'partial', 'failed', 'uncertain', 'hold', 'stopped', 'reviewed', 'handoff_ready', 'queued_unverified']) {
    if ((action === 'resume') === ['hold', 'reviewed', 'handoff_ready', 'queued_unverified'].includes(status)) continue;
    if (action === 'review' && ['recovered', 'partial'].includes(status)) continue;
    chinese(T.runText({action, status, verdict: 'complete', reason: 'limited'}), action + ' ' + status);
  }
  const limits = /^LIMITS = \{([\s\S]*?)\}/m.exec(source)[1].match(/"([a-z_]+)"/g).map(x => x.slice(1, -1));
  assert.deepEqual(limits.filter(k => !(k in T.LIMIT)), ['broad_read', 'paid_usage']);           // shown as check boxes
  for (const id of ['python', 'tool', 'claude', 'claude-login', 'codex', 'codex-login', 'list', 'usage', 'isolation', 'hooks', 'hook-errors']) {
    assert.ok(id in T.CHECK);
    for (const ok of [true, false]) assert.doesNotMatch(T.checkText({id, ok, version: '1', state: ok ? 'ok' : 'none', count: 1, at: 1e9, last: ok || id !== 'hook-errors' ? 1e9 : {error: 'x'}}).join(''), /undefined|null/);
  }
});

test('times read naturally', () => {
  const now = new Date(2026, 11, 22, 23, 30).getTime() / 1000;
  assert.deepEqual([0, 3600, -86400, 3 * 86400, 20 * 86400].map(d => T.clock(now + d, now)), ['23:30', '明天 00:30', '昨天 23:30', '周五 23:30', '1 月 11 日 23:30']);
  assert.deepEqual([30, 600, 7200, 3 * 86400].map(T.span), ['1 分钟', '10 分钟', '2 小时', '3 天']);
  assert.deepEqual(['five_hour', 'seven_day', 'model:fable', 'seven_day_opus', null].map(T.windowName), ['5 小时额度', '本周额度', 'Fable 模型额度', 'Opus 模型额度', '额度']);
});
