'use strict';
// The hooks module that runs inside the user's own Claude process, driven by the events a real client raises for each kind of tool outcome.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const SESSION = '00000000-0000-4000-8000-000000000001', ID = 'a'.repeat(32), MARK = `[rtr-${ID}]`;

async function client(t, {root = '/work', windows = false} = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../../resume_mod.js'), 'utf8')
    .replace('__RTR_WINDOWS__', String(windows)).replace('__RTR_COMMAND__', '["tracker"]').replace('__RTR_INBOX__', '"/inbox/"');
  assert.doesNotMatch(source, /__RTR_/);
  const module = await import('data:text/javascript;base64,' + Buffer.from(source + `\n// ${t.name}`).toString('base64'));
  const hooks = {}, sent = [], files = new Map([['/inbox/' + SESSION, ID]]), state = {status: 'idle'};
  module.register((name, hook) => { assert.equal(hooks[name], undefined, name); hooks[name] = hook; return {catch() {}}; });
  let tick;
  const w = {hooks, sent, files, state, aborted: [], grantRoot: root, submit: async () => ({})};
  const $ = {
    clock: {every: (ms, fn) => { tick = fn; return {cancel() {}}; }, now: async () => Date.now()},
    session: {id: async () => SESSION, info: async () => ({state}), root: async () => root},
    fs: {exists: async f => files.has(f), read: async f => files.get(f)},
    process: {run: async ([, method]) => {
      sent.push(method);
      return {exitCode: 0, stdout: JSON.stringify(method === 'take' ? {text: 'go on ' + MARK, marker: MARK, limit: 3, root: w.grantRoot, until: Date.now() + 3000} : {ok: true})};
    }},
    prompt: {submit: x => w.submit(x)}, turn: {abort: async x => { w.aborted.push(x.turnId); }},
  };
  w.raise = (name, e = {}, answer = {}) => hooks[name]($, e, async () => answer);
  w.tick = () => tick();
  await w.raise('session.start');
  w.begin = async () => { await w.tick(); await w.raise('turn.start', {turnId: 't', text: 'go on ' + MARK}); };
  w.verdict = (id, decision) => w.raise('tool.check', {tool: 'Bash', tool_use_id: id}, {decision});
  w.end = async (e = {}) => { await w.raise('turn.complete', {turnId: 't', isAborted: false, ...e}); return sent.at(-1); };
  return w;
}

test('a call that was refused, for whatever reason, is reported with the turn', async t => {
  const cases = {
    'a deny rule or a hook': [async w => { await w.verdict('1', 'deny'); }, 'denied'],
    'nobody could be asked, or the person said no': [async w => { await w.verdict('1', 'ask'); }, 'denied'],
    'the classifier of auto mode': [async w => { await w.verdict('1', 'ask'); await w.raise('classic.PermissionDenied', {tool_use_id: '1'}); }, 'denied'],
    'one approved, one refused': [async w => { await w.verdict('1', 'ask'); await w.verdict('2', 'ask'); await w.raise('classic.PostToolUse', {tool_use_id: '1'}); }, 'denied'],
    'approved by the person': [async w => { await w.verdict('1', 'ask'); await w.raise('classic.PostToolUse', {tool_use_id: '1'}); }, 'ended'],
    'approved, but the command failed': [async w => { await w.verdict('1', 'ask'); await w.raise('classic.PostToolUseFailure', {tool_use_id: '1'}); }, 'ended'],
    'allowed without asking': [async w => { await w.verdict('1', 'allow'); }, 'ended'],
    'no tools at all': [async () => {}, 'ended'],
  };
  for (const [name, [play, outcome]] of Object.entries(cases)) await t.test(name, async t => {
    const w = await client(t);
    await w.verdict('0', 'deny');                          // before our turn: none of our business
    await w.begin();
    await play(w);
    assert.equal(await w.end(), outcome);
    assert.deepEqual(w.sent, ['take', 'started', outcome]);
    await w.tick();
    assert.equal(w.sent.length, 3, 'the same offer is never taken twice');
  });
});

test('verdicts pass through unchanged, also outside of a continued turn', async t => {
  const w = await client(t), verdict = {decision: 'ask', reason: 'x'};
  assert.equal(await w.raise('tool.check', {tool_use_id: '1'}, verdict), verdict);
  await w.begin();
  assert.equal(await w.raise('tool.check', {tool_use_id: '2'}, verdict), verdict);
});

test('a stop while an approval is pending counts as stopped', async t => {
  const w = await client(t);
  await w.begin();
  await w.verdict('1', 'ask');
  w.files.set('/inbox/stop-' + ID, 'stop');
  await w.tick();
  assert.deepEqual(w.aborted, ['t']);
  assert.equal(await w.end({isAborted: true}), 'cancelled');
});

test('the person comes first: a busy client, new input or another folder prevents the submission', async t => {
  await t.test('waiting for approval', async t => {
    const w = await client(t);
    w.state.waitingFor = 'permission prompt';
    await w.tick();
    assert.deepEqual(w.sent, ['decline']);
  });
  await t.test('input while the offer is taken', async t => {
    const w = await client(t);
    let asked = 0;
    w.submit = async () => { asked++; return {}; };
    const taking = w.tick();
    await w.raise('prompt.submit', {text: 'my own'});
    await taking;
    assert.equal(asked, 0);
    assert.ok(!w.sent.includes('started') && ['decline', 'cancelled'].includes(w.sent.at(-1)), w.sent.join());
  });
  await t.test('another folder', async t => {
    const w = await client(t);
    w.grantRoot = '/elsewhere';
    await w.tick();
    assert.deepEqual(w.sent, ['take', 'cancelled']);
  });
  await t.test('only the drive letter differs on Windows', async t => {
    const w = await client(t, {root: 'c:\\Work\\项目', windows: true});
    w.grantRoot = 'C:\\Work\\项目';
    await w.begin();
    assert.equal(await w.end(), 'ended');
  });
});
