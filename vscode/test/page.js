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
        if (call === 'page-error') return window.errors.push(args.message);
        const value = {sessions: {listed: true, sessions: [{title, session: 'abc', status: 'idle'}]},
          goals: [{spec: {id: 'toy', title, goal: title, criteria: {one: {description: title}}, review_files: []}}],
          'hooks-plan': {changed: false}, ready: null}[call];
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
    assert.deepEqual([...errors, ...await page.evaluate(() => window.errors)], []);
    console.log('page test passed: deferred navigation, editing, details, options, plain text, opt-in, queued saves, drafts, retry and dialogs');
  } finally { await browser.close(); }
}
run().catch(e => { console.error(e); process.exitCode = 1; });
