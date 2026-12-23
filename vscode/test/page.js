'use strict';
// Optional headless DOM regression check. Uses a standalone page, no VS Code profile or real sessions.
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('playwright-core');

async function run() {
  const browser = await chromium.launch({channel: process.env.BROWSER_CHANNEL || 'chrome', headless: true});
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.setDefaultTimeout(4000);
    await page.setContent('<main id="app"></main><div id="notice" popover="manual"></div><dialog id="dialog"></dialog>');
    await page.evaluate(() => {
      const title = '<img src=x onerror=alert(1)>';
      window.errors = [];
      window.edits = [];
      window.appFrames = 0;
      const frame = window.requestAnimationFrame.bind(window);
      window.requestAnimationFrame = cb => { window.appFrames++; return frame(cb); };
      window.acquireVsCodeApi = () => ({postMessage({call, args, seq}) {
        if (call === 'configure') window.edits.push(args.options);
        if (call === 'terminal') window.terminal = args;
        (window.calls ||= []).push([call, args?.root]);
        if (call === 'page-error') return window.errors.push(args.message);
        if (call === 'batch') window.batch = args.items;
        const value = {batch: [], sessions: {listed: true, sessions: [{title, session: 'abc', status: 'idle', cwd: '/a'}]},
          goals: [{spec: {id: 'toy', title, goal: title, criteria: {one: {description: title}}, review_files: []}}],
          'hooks-plan': {changed: !window.hooksReady || args.root !== '/a', before: '', after: '{}', file: args?.root + '/.claude/settings.local.json', replaces: []}, doctor: [], ready: null}[call];
        window.postMessage({reply: seq, ok: true, value}, '*');
      }});
      window.refresh = () => window.postMessage({push: 'state', value: {state: 'ready', folders: [{root: '/a', name: 'A'}], gateway: {saved: false},
        view: {projects: [], sessions: [], now: Date.now() / 1000, usage: {}, attention: [], limits: {}}}}, '*');
    });
    for (const file of ['text.js', 'app.js']) await page.addScriptTag({path: path.join(__dirname, '../media', file)});
    await page.evaluate(() => {
      window.postMessage({push: 'state', value: {state: 'missing', view: null, folders: [{root: '/a', name: 'A'}], prefix: '/tmp', stateHome: '/tmp'}}, '*');
      window.postMessage({push: 'show', value: {tab: 'add'}}, '*');
      window.refresh();
    });
    await page.getByText('更多选项').click();
    const model = page.getByPlaceholder('沿用会话原来的模型');
    await model.fill('haik');
    await model.evaluate(el => el.setSelectionRange(2, 2));
    await page.evaluate(() => window.refresh());
    await page.waitForTimeout(160);
    assert.deepEqual(await model.evaluate(el => [el.value, el.selectionStart, el === document.activeElement, el.closest('details').open]), ['haik', 2, true, true]);
    assert.equal(await page.locator('img').count(), 0);
    assert.ok(await page.getByText('<img src=x onerror=alert(1)>', {exact: false}).count() >= 2);
    assert.equal(await page.getByLabel('添加后立即开启监控').isChecked(), false);
    const count = await page.evaluate(() => window.appFrames);
    await page.waitForTimeout(180);
    assert.equal(await page.evaluate(() => window.appFrames), count, 'opening details must not redraw forever');
    assert.deepEqual(await page.evaluate(() => {
      const select = choose('a', {a: 'A'}, () => {});
      document.body.append(select);
      morph(select, choose('b', {a: 'A', b: 'B'}, () => {}));
      return [select.value, select.options.length];
    }), ['b', 2]);
    assert.deepEqual(await page.evaluate(async () => {
      await Promise.all(['mode', 'model'].map(name => op('setabc', 'configure', {options: {[name]: name}})));
      return window.edits;
    }), [{mode: 'mode'}, {model: 'model'}]);
    // The absence of a selection is different from a disabled goal or an incomplete assignment.
    const start = page.getByRole('button', {name: '开始跟踪'});
    const canStart = async () => {
      await page.evaluate(() => new Promise(requestAnimationFrame));
      return start.isEnabled();
    };
    const selected = page.locator('.picks input').first(), goal = page.locator('.picks input').last();
    assert.ok(!await canStart());
    await selected.check();
    assert.ok(!await canStart(), 'hooks are required even without goals');
    await page.evaluate(() => { window.hooksReady = true; S.add.hooks = {state: 'ok'}; draw(); });
    await page.getByText('1 个会话 · 仅监控额度 · 自动续跑').waitFor();
    assert.ok(await canStart());
    await page.evaluate(() => { view().sessions.push({session: 'abc', enabled: true}); draw(); });
    await page.getByRole('button', {name: '查看会话设置'}).waitFor();
    assert.ok(!await canStart(), 'do not overwrite a tracked session');
    await page.evaluate(() => { view().sessions.pop(); draw(); });
    assert.equal(await page.getByText('审阅方式').count(), 0);
    assert.equal(await page.getByText('向 Claude 发送目标说明').count(), 0);
    await goal.check();
    await page.getByLabel(/审阅方式/).selectOption('gui-queue');
    assert.ok(!await canStart());
    await page.getByLabel(/审阅方式/).selectOption('cli');
    assert.ok(await canStart());
    await page.evaluate(() => { S.add.skip.add('abc|toy'); draw(); });
    assert.ok(!await canStart());
    await page.evaluate(() => { S.add.skip.clear(); draw(); });
    await page.getByLabel(/审阅方式/).selectOption('gui-queue');
    await goal.uncheck();
    assert.ok(await canStart(), 'a hidden queue must not require a thread ID');
    await page.getByRole('button', {name: '新建目标'}).click();
    assert.ok(!await canStart());
    await page.getByRole('button', {name: '取消', exact: true}).click();
    await page.getByLabel('添加后立即开启监控').check();
    assert.ok(!await canStart(), 'managed sessions require the external job confirmation');
    await page.getByLabel(/^额度恢复后/).selectOption('observe');
    assert.ok(await canStart());
    await page.getByLabel(/^额度恢复后/).selectOption('managed');
    await page.getByLabel(/会话未关闭时/).selectOption('idle');
    await page.getByLabel(/确认无外部作业/).check();
    await page.getByLabel(/^有效期/).selectOption('72');
    await start.click();
    await page.getByText('暂无监控记录').waitFor();
    const [item] = await page.evaluate(() => window.batch);
    assert.deepEqual([item.op, item.args.session, item.args.expected_cwd, item.args.goals], ['enroll', 'abc', '/a', []]);
    assert.deepEqual(item.args.rules, {review: 'none', monitor: true, hours: 72});
    assert.deepEqual([item.args.options.mode, item.args.options.when_open, item.args.options.announce, item.args.options.wrapup], ['managed', 'idle', false, false]);
    await page.getByRole('tab', {name: '添加监控'}).click();
    await page.evaluate(() => { S.add.rules.review = 'cli'; draw(); });
    await selected.check();
    await goal.check();
    await start.click();
    await page.getByText('暂无监控记录').waitFor();
    const [normal] = await page.evaluate(() => window.batch);
    await page.evaluate(() => {
      const g = {review: 'none', enabled: true, monitor: false, id: 'limits', gate: {code: 'tracking'}};
      sessionCard({session: 'new', enabled: true, phase: 'enrolled', goals: [g], runs: []}).querySelector('button[data-key], button:not(.title)').click();
    });
    assert.deepEqual(await page.evaluate(() => window.terminal), {session: 'new', prompt: ''});
    await page.getByRole('tab', {name: '添加监控'}).click();
    assert.deepEqual([normal.args.goals[0].id, normal.args.rules.review, normal.args.options.announce], ['toy', 'cli', true]);
    assert.equal(await page.evaluate(() => {
      loadGoals('/a');
      editGoal();
      S.lib.draft.title = 'unsaved';
      loadGoals('/b');
      if (S.lib.draft) throw Error('draft crossed projects');
      loadGoals('/a');
      return S.lib.draft.title;
    }), 'unsaved');
    await page.evaluate(() => {
      S.add.sessionsError = 'temporary failure';
      draw();
    });
    await page.getByRole('button', {name: '刷新列表'}).click();
    await page.getByText('temporary failure').waitFor({state: 'hidden'});
    await page.evaluate(() => {
      dialog = () => [h('h2', null, 'example')];
      say('retry', true);
    });
    await page.locator('dialog').getByRole('button', {name: '关闭提示'}).click();
    await page.getByRole('alert').waitFor({state: 'hidden'});
    assert.ok(await page.locator('dialog').isVisible());
    // A worktree with settings of its own: named in the list, set up there, and never turned into a project.
    await page.evaluate(() => {
      dialog = null;
      window.postMessage({push: 'state', value: {state: 'ready', windows: true, installed: {version: '1', home: '/h'}, folders: [], gateway: {saved: false, config: {provider: 'anthropic', auth: 'bearer', base: '', model: 'm', max_tokens: 64}},
        view: {projects: [{root: '/a', name: 'A', hooks: {state: 'ok'}, folders: [{root: '/a/tree', needed: true, hooks: {state: 'none'}}]}], sessions: [], now: Date.now() / 1000, usage: {}, limits: {},
          attention: [{code: 'hooks', session: null, root: '/a/tree', project: '/a', state: 'none'}]}}}, '*');
      window.postMessage({push: 'show', value: {tab: 'home'}}, '*');
    });
    await page.evaluate(() => { window.calls = []; show('settings'); });
    const row = page.locator('li', {hasText: '会话目录'});
    assert.match(await row.innerText(), /\/a\/tree · Hook 未安装/);
    await row.getByRole('button', {name: '查看并安装'}).click();
    await page.locator('dialog').getByRole('button', {name: '安装', exact: true}).click();
    await page.locator('dialog').waitFor({state: 'hidden'});
    const calls = await page.evaluate(() => window.calls.filter(([name]) => /^(hooks|project)-/.test(name)));
    assert.deepEqual(calls, [['hooks-plan', '/a/tree'], ['hooks-apply', '/a/tree']]);
    assert.ok(await page.getByLabel(/不能只限定在审阅包内读取时/).isDisabled());
    assert.deepEqual([...errors, ...await page.evaluate(() => window.errors)], []);
    console.log('page test passed: quota-only and goal enrollment, deferred navigation, editing, details, options, plain text, opt-in, queued saves, drafts, retry, dialogs and folders with their own hooks');
  } finally { await browser.close(); }
}
run().catch(e => { console.error(e); process.exitCode = 1; });
