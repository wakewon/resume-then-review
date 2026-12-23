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
        (window.calls ||= []).push([call, args?.root]);
        if (call === 'page-error') return window.errors.push(args.message);
        const value = {sessions: {listed: true, sessions: [{title, session: 'abc', status: 'idle'}]},
          goals: [{spec: {id: 'toy', title, goal: title, criteria: {one: {description: title}}, review_files: []}}],
          'hooks-plan': {changed: true, before: '', after: '{}', file: args?.root + '/.claude/settings.local.json', replaces: []}, doctor: [], ready: null}[call];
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
    assert.match(await row.innerText(), /\/a\/tree · Hook 还没安装/);
    await row.getByRole('button', {name: '查看并安装'}).click();
    await page.locator('dialog').getByRole('button', {name: '安装', exact: true}).click();
    await page.locator('dialog').waitFor({state: 'hidden'});
    const calls = await page.evaluate(() => window.calls.filter(([name]) => /^(hooks|project)-/.test(name)));
    assert.deepEqual(calls, [['hooks-plan', '/a/tree'], ['hooks-apply', '/a/tree']]);
    assert.ok(await page.getByLabel(/不能只限定在审阅包内读取时/).isDisabled());
    assert.deepEqual([...errors, ...await page.evaluate(() => window.errors)], []);
    console.log('page test passed: deferred navigation, editing, details, options, plain text, opt-in, queued saves, drafts, retry, dialogs and folders with their own hooks');
  } finally { await browser.close(); }
}
run().catch(e => { console.error(e); process.exitCode = 1; });
