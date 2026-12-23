'use strict';
// The setup page. Draws from the state the extension host sends; every change goes back through call().
const T = globalThis.texts;
const vs = acquireVsCodeApi();
const $ = id => document.getElementById(id);

// ------------------------------------------------ drawing

const HANDLERS = ['onclick', 'onchange', 'oninput', 'onkeydown', 'onsubmit', 'ontoggle', 'onclose'];
function h(tag, props, ...kids) {
  const [name, ...classes] = tag.split('.');
  const el = document.createElement(name || 'div');
  if (classes.length) el.className = classes.join(' ');
  const late = {};
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === 'value' || k === 'checked') late[k] = v;
    else if (HANDLERS.includes(k)) el[k] = v;
    else if (k === 'key') el.dataset.key = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...kids.flat(9).filter(x => x !== null && x !== undefined && x !== false && x !== '').map(x => x instanceof Node ? x : String(x)));
  Object.assign(el, late);
  return el;
}

// Make the old tree look like the new one in place, so focus, scrolling, half-typed text and open sections survive an update.
function morph(a, b) {
  if (a.nodeType === 3) { if (a.data !== b.data) a.data = b.data; return; }
  // Moving a new option out of the detached tree changes b.value.
  const value = a.tagName === 'SELECT' ? b.value : undefined;
  for (const {name} of [...a.attributes]) if (!b.hasAttribute(name) && !(name === 'open' && a.tagName === 'DETAILS')) a.removeAttribute(name);
  for (const {name, value} of b.attributes) if (a.getAttribute(name) !== value && !(name === 'open' && a.tagName === 'DETAILS')) a.setAttribute(name, value);
  for (const e of HANDLERS) if (a[e] !== b[e]) a[e] = b[e];
  const same = (x, y) => x.nodeName === y.nodeName && x.dataset?.key === y.dataset?.key;
  const keyed = new Map([...a.children].filter(x => x.dataset.key).map(x => [x.nodeName + x.dataset.key, x]));
  let at = a.firstChild;
  for (const want of [...b.childNodes]) {
    let have = want.dataset?.key ? keyed.get(want.nodeName + want.dataset.key) : at && same(at, want) ? at : null;
    if (!have) { a.insertBefore(want, at); continue; }
    if (have === at) at = at.nextSibling;
    else if (a.moveBefore && have.isConnected) a.moveBefore(have, at);
    else a.insertBefore(have, at);
    morph(have, want);
  }
  while (at) { const next = at.nextSibling; at.remove(); at = next; }
  if (a.tagName === 'SELECT' && a.value !== value) a.value = value;
  if (['INPUT', 'TEXTAREA'].includes(a.tagName) && a !== document.activeElement && a.value !== b.value) a.value = b.value;
  if (a.tagName === 'INPUT' && a.checked !== b.checked) a.checked = b.checked;
}

const icon = (path, box = 16) => {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', `0 0 ${box} ${box}`);
  svg.setAttribute('aria-hidden', 'true');
  const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  p.setAttribute('d', path);
  svg.append(p);
  return svg;
};
const ICON = {
  refresh: 'M13.5 7.5a5.5 5.5 0 1 0-1 4M13.5 3v4.5H9', plus: 'M8 3v10M3 8h10', more: 'M6 4l4 4-4 4', close: 'M4 4l8 8M12 4l-8 8', folder: 'M2 4.5h4.2l1.3 1.6H14v6.4H2z',
  bell: 'M4 11V7a4 4 0 0 1 8 0v4l1 1.5H3zM6.8 14h2.4',
};

// ------------------------------------------------ state and talking to the host

const S = {
  tab: 'home', host: null, busy: new Set(), open: new Set(), find: '', only: 'all', history: {}, forms: {}, confirm: null,
  add: null, lib: null, doctor: null, limits: null, gateway: null, pending: null,
};
const RULES = {review: 'cli', idle: 600, hours: 168, require_close: false, judge: false, allow_background: false, gui_thread: ''};
const OPTIONS = {checkpoint_score: 0, mode: 'managed', permissions: 'edit', when_open: 'notify', model: '', max_turns: 30, announce: true, wrapup: true, external: false};
const view = () => S.host?.view;
const sessionOf = id => view()?.sessions.find(x => x.session === id);
const nameOf = x => x.title || '会话 ' + x.session.slice(0, 8);
const short = p => { const home = S.host?.userHome; return home && p.startsWith(home) ? '~' + p.slice(home.length) : p; };

// A mistake in this page must not fail silently: it goes to the extension's log.
addEventListener('error', e => vs.postMessage({call: 'page-error', args: {message: `${e.message} (${e.lineno}:${e.colno})`}, seq: 0}));
addEventListener('unhandledrejection', e => vs.postMessage({call: 'page-error', args: {message: String(e.reason?.stack || e.reason)}, seq: 0}));

let seq = 0;
const waiting = new Map();
const call = (name, args = {}) => new Promise((resolve, reject) => {
  waiting.set(++seq, {resolve, reject});
  vs.postMessage({call: name, args, seq});
});
addEventListener('message', ({data: m}) => {
  if (m.reply) {
    const w = waiting.get(m.reply);
    waiting.delete(m.reply);
    if (m.ok) w?.resolve(m.value); else w?.reject(Object.assign(new Error(m.message), {code: m.code, detail: m.detail}));
  } else if (m.push === 'state') {
    S.host = m.value;
    if (view() && S.pending) show(...S.pending);
    draw();
  } else if (m.push === 'show') show(m.value.tab, m.value.session);
});

// Runs one user action: no double clicks, errors become a notice, a declined confirmation stays silent.
async function act(key, fn, done) {
  if (S.busy.has(key)) return undefined;
  S.busy.add(key);
  draw();
  try {
    const value = await fn();
    if (done) say(typeof done === 'function' ? done(value) : done);
    return value;
  } catch (e) {
    if (e.code !== 'cancelled') say(e.message, true);
    return undefined;
  } finally { S.busy.delete(key); draw(); }
}
// A second setting change is intentional even if the first save is pending.
const saves = new Map();
function op(key, name, args, done) {
  const send = () => act(key, () => call(name, args), done);
  if (!['configure', 'rules', 'limits'].includes(name)) return send();
  const next = (saves.get(key) || Promise.resolve()).then(send);
  saves.set(key, next);
  return next.finally(() => { if (saves.get(key) === next) saves.delete(key); });
}

let fading;
function say(message, bad = false) {
  if (dialog && bad) {
    S.dialogError = message;
    draw();
    return;
  }
  const box = $('notice');
  clearTimeout(fading);
  box.replaceChildren(h('span', null, message), h('button.icon', {type: 'button', onclick: () => box.hidePopover(), 'aria-label': '关闭提示'}, icon(ICON.close)));
  box.className = bad ? 'bad' : '';
  box.hidePopover();
  box.showPopover();                                 // the top layer, so an open dialog does not cover it
  if (!bad) fading = setTimeout(() => box.hidePopover(), 6000);
}

let planned = false;
function draw() {
  if (planned) return;
  planned = true;
  requestAnimationFrame(() => {
    planned = false;
    const next = h('main', {id: 'app'}, page());
    morph($('app'), next);
    drawDialog();
  });
}

function show(tab, target) {
  // A command can arrive before the first poll, even before the CLI is installed.
  if (!view()) { S.pending = [tab, target]; return; }
  S.pending = null;
  $('notice').hidePopover();
  S.tab = ['home', 'add', 'goals', 'settings'].includes(tab) ? tab : 'home';
  if (tab === 'home' && target) { S.open.add(target); S.find = ''; S.only = 'all'; }
  if (tab === 'add') openAdd(target);
  if (tab === 'goals') loadGoals(target);
  if (tab === 'settings') loadSettings();
  draw();
  if (tab === 'home' && target) requestAnimationFrame(() => requestAnimationFrame(() => document.querySelector(`[data-key="${CSS.escape(target)}"]`)?.scrollIntoView({block: 'center'})));
}

// ------------------------------------------------ small pieces

const btn = (label, onclick, {kind = '', key, disabled, title} = {}) => h('button' + (kind ? '.' + kind : ''), {type: 'button', onclick, disabled: disabled || (key && S.busy.has(key)), title}, label);
const field = (label, control, help) => h('label.field', null, h('span', null, label), control, help && h('small', null, help));
const check = (label, checked, onchange, help, disabled) => h('label.check', null, h('input', {type: 'checkbox', checked, disabled, onchange: e => onchange(e.target.checked)}), h('span', null, label, help && h('small', null, help)));
const choose = (value, options, onchange, extra) => h('select', {...extra, value: String(value), onchange: e => onchange(e.target.value)}, Object.entries(options).map(([v, label]) => h('option', {value: v}, label)));
const dot = tone => h('i.dot.' + tone, {'aria-hidden': 'true'});
const tag = (label, tone = '') => h('span.tag' + (tone ? '.' + tone : ''), null, label);
const more = (key, title, body) => h('details.more', {key, open: S.open.has(key), ontoggle: e => {
  if (!e.target.isConnected || e.target.open === S.open.has(key)) return;
  e.target.open ? S.open.add(key) : S.open.delete(key);
  draw();
}}, h('summary', null, title), S.open.has(key) ? body() : null);
const toggle = (on, onchange, label, disabled) => h('label.switch', {title: label}, h('input', {type: 'checkbox', role: 'switch', checked: on, disabled, 'aria-label': label, onchange: e => { const want = e.target.checked; e.target.checked = !want; onchange(want); }}), h('i', {'aria-hidden': 'true'}));

const IDLE = {60: '1 分钟', 300: '5 分钟', 600: '10 分钟', 1800: '30 分钟', 3600: '1 小时', 14400: '4 小时'};
const HOURS = {24: '1 天', 72: '3 天', 168: '7 天', 336: '14 天'};
const withOwn = (known, value, unit) => value in known ? known : {...known, [value]: unit(value)};
const REVIEW_HELP = {cli: '完成后由 Codex 只读审阅，给出「通过／需要修改／需人工确认」的结论。', gui: '生成审阅包后提醒你在 Codex 应用中打开，审阅结论由你确认。', 'gui-queue': '将审阅任务加入指定的 Codex 会话队列。请先将该会话设为只读。', dot: '仅生成审阅包，可手动交给其他审阅者。'};
const MODE_HELP = {observe: '确认额度恢复后发送提醒，由你手动继续。', managed: '确认额度恢复后，已关闭的会话将在后台自动继续。'};
const PERMISSION_HELP = {readonly: '仅允许搜索和读取文件。', edit: '允许修改项目文件。其他需要批准的操作会跳过并记录。', project: '沿用 Claude Code 的项目和用户权限设置，跳过未经授权的操作。'};
const OPEN_HELP = {notify: '优先等待 Claude Code 自动恢复。若 10 分钟后仍未恢复，仅发送提醒。', fork: '若 Claude Code 在重置后 10 分钟内未恢复，则在副本中继续，保留原会话。',
  idle: '重置 10 分钟后，仅当会话在唯一的客户端中持续空闲时才续写。沿用项目权限和原模型时优先使用 Mod，否则使用命令行。续写期间请勿手动发送消息，以免丢失消息。'};

// ------------------------------------------------ page frame

function page() {
  const host = S.host;
  if (!host) return h('p.quiet', null, '正在读取状态…');
  const n = view()?.attention.length || 0;
  const tabs = [['home', '总览', n], ['add', '添加监控'], ['goals', '目标库'], ['settings', '设置与诊断']];
  return [
    h('header.top', null,
      h('div.brand', null, icon('M25 13A11 11 0 1 0 17 24M14 7v7l4 2M21 5l2-2M17 21h2l2-4 2 8 2-4h2', 28), 'Resume Then Review'),
      h('div.row', null, usageBar(), h('button.icon', {type: 'button', title: '刷新', 'aria-label': '刷新', disabled: S.busy.has('look'), onclick: () => op('look', 'look')}, icon(ICON.refresh)))),
    host.state === 'ready' ? h('nav', {role: 'tablist', 'aria-label': '管理页'}, tabs.map(([id, label, count]) => h('button', {type: 'button', role: 'tab', 'aria-selected': String(S.tab === id), onclick: () => show(id)}, label, count ? h('b.count', null, count) : null))) : null,
    host.trouble && h('div.box.bad', null, h('p', null, host.trouble), h('div.row', null, btn('重试', () => op('look', 'look'), {key: 'look'}), host.installed && btn('重新安装命令行部分', reinstall, {kind: 'second', key: 'install'}), btn('查看日志', () => call('log'), {kind: 'plain'}))),
    host.state === 'loading' ? h('p.quiet', null, '正在读取状态…') : host.state !== 'ready' ? installCard() : !view() ? null : {home, add, goals, settings}[S.tab](),
    h('footer', null, '非官方工具，与 Anthropic、OpenAI 没有隶属或背书关系。只调用你已经安装并登录的官方程序，不读取登录凭据。'),
  ];
}

function installCard() {
  const old = S.host.state === 'old', at = S.host.installed, where = short(S.host.prefix);
  return h('section.box.hero', null,
    h('h1', null, old ? '更新命令行部分' : '先安装命令行部分'),
    h('p', null, old ? `已安装 ${at.version}，扩展需要 ${S.host.bundled}。旧文件会先备份，已有的会话记录会保留并转换。` : '它在本机记录会话状态，到时间后启动官方的 Claude Code 和 Codex。扩展只是它的界面。'),
    h('ul.plain', null, h('li', null, h('code', null, `${where}/share/session-watch`), ' 程序文件'), h('li', null, h('code', null, `${where}/bin/session-watch`), ' 启动脚本，也可以在终端里使用'),
      at && !at.home ? h('li', null, '状态记录和审阅包留在原来的位置') : h('li', null, h('code', null, short(at?.home || S.host.stateHome)), ' 状态记录和审阅包，只有你能读')),
    h('p', null, '不会改动 Claude Code 或 Codex 的设置，也不需要管理员权限。需要 Python 3.10 或更新。'),
    h('div.row', null, btn(S.busy.has('install') ? '正在安装…' : old ? '更新' : '安装', reinstall, {key: 'install'})));
}
const reinstall = () => op('install', 'install', {}, x => `命令行部分 ${x.version} 已就绪。`);

function usageBar() {
  const u = view()?.usage;
  if (!u) return null;
  const now = Date.now() / 1000;
  const rows = Object.entries(u.windows || {}).filter(([k, w]) => !k.startsWith('model:') || w.used >= 50);
  return h('button.usage', {type: 'button', disabled: S.busy.has('usage'), title: `${u.at ? T.clock(u.at) + ' 读取。' : ''}${u.error ? T.problem(u.error) : ''}点击通过 Claude Code 重新读取额度。`, onclick: () => op('usage', 'usage', {}, '额度已更新。')},
    rows.length ? rows.map(([k, w]) => {
      const past = w.resets_at && w.resets_at < now;
      return h('span', {key: k}, h('span', null, `${T.windowName(k)} ${past ? '已重置' : w.used + '%'}`), h('progress', {max: 100, value: past ? 0 : w.used, class: w.used >= 90 && !past ? 'hot' : ''}), h('small', null, w.resets_at && !past ? T.clock(w.resets_at) + ' 重置' : ''));
    }) : h('span', null, S.busy.has('usage') ? '正在读取额度…' : '读取额度'));
}

// ------------------------------------------------ 总览

function home() {
  const v = view();
  if (!v.sessions.length) return empty();
  const on = v.sessions.reduce((n, x) => n + x.goals.filter(g => g.monitor).length, 0);
  const needs = new Set(v.attention.map(a => a.session).filter(Boolean));
  const FILTER = {
    all: ['全部', () => true], on: ['监控中', x => x.goals.some(g => g.monitor)], you: ['需要处理', x => needs.has(x.session)],
    wait: ['等待额度恢复', x => !!x.incident], done: ['已完成', x => x.goals.length > 0 && x.goals.every(g => g.finished)],
  };
  const words = S.find.trim().toLowerCase();
  const hit = x => FILTER[S.only][1](x) && (!words || [nameOf(x), x.session, x.root, ...x.goals.flatMap(g => [g.title, g.id, g.goal])].some(t => String(t || '').toLowerCase().includes(words)));
  const groups = v.projects.map(p => ({p, all: v.sessions.filter(x => x.root === p.root)})).filter(x => x.all.length);
  const shown = groups.map(x => ({...x, rows: x.all.filter(hit)})).filter(x => x.rows.length);
  return [
    v.cooldown && h('div.box.warn', null, h('p', null, `已达到额度上限，预计 ${T.clock(v.cooldown.until)} 后恢复自动执行。`)),
    v.attention.length ? h('section', {'aria-label': '需要你处理'}, h('h2', null, icon(ICON.bell), '需要你处理'), h('div.cards', null, (S.open.has('needs') ? v.attention : v.attention.slice(0, 6)).map(needCard),
      v.attention.length > 6 && !S.open.has('needs') && btn(`再显示 ${v.attention.length - 6} 项`, () => { S.open.add('needs'); draw(); }, {kind: 'plain'}))) : null,
    h('div.row.spread.tools', null,
      h('div.row', null, h('input.search', {type: 'search', placeholder: '搜索会话、目标或项目', 'aria-label': '搜索', value: S.find, oninput: e => { S.find = e.target.value; draw(); }}),
        h('div.chips', {role: 'group', 'aria-label': '筛选'}, Object.entries(FILTER).map(([id, [label, test]]) => h('button', {type: 'button', 'aria-pressed': String(S.only === id), onclick: () => { S.only = id; draw(); }}, label, h('small', null, v.sessions.filter(test).length))))),
      h('div.row', null, h('span.quiet', {title: '最近 24 小时，所有会话合计'}, `近 24 小时续跑 ${v.today.resume}/${v.limits.resume_per_day} · 审阅 ${v.today.review}/${v.limits.review_per_day}`),
        btn('全部暂停', () => op('pause', 'pause-all', {}, r => r.paused ? `已暂停 ${r.paused} 项监控。` : '暂无已启用的监控。'), {kind: 'second', key: 'pause', disabled: !on}))),
    shown.length ? shown.map(projectGroup) : h('p.quiet.center', null, '没有符合条件的会话。'),
  ];
}

function empty() {
  return h('section.box.hero', null, h('h1', null, '暂无监控记录'),
    h('p', null, '添加监控后，可在此查看会话状态和下一步操作。'),
    h('ol.steps', null, h('li', null, h('b', null, '选择会话'), '选择正在运行或最近使用的会话，也可以新建会话。'), h('li', null, h('b', null, '设置目标（可选）'), '留空时仅监控额度。需要验收和审阅时再添加目标。'), h('li', null, h('b', null, '设置恢复方式'), '额度恢复后自动续跑或仅发送提醒。')),
    h('div.row', null, btn('添加监控', () => show('add')), btn('新建目标', () => show('goals'), {kind: 'second'})));
}

function needCard(a) {
  const x = a.session && sessionOf(a.session), project = view().projects.find(p => p.root === (x?.root || a.project || a.root));
  const [sentence, buttons] = T.attention(a, x, view().now);
  const id = [a.code, a.session, a.goal, a.action, a.root].join('|');
  return h('article.need', {key: id}, h('div', null, h('small', null, [project?.name, x && nameOf(x)].filter(Boolean).join(' › ')), h('p', null, sentence)),
    h('div.row', null, buttons.map(([label, what, extra], i) => btn(label, () => answer(id, a, what, extra || {}), {kind: i ? 'second' : '', key: id})),
      x && btn('详情', () => show('home', x.session), {kind: 'plain'})));
}

// What the buttons of an "attention" card do.
function answer(key, a, what, extra) {
  const session = a.session, goal = a.goal;
  switch (what) {
    case 'hooks': return openHooks(extra.root, false, extra.project);
    case 'arm': return openArm(session);
    case 'claude': return op(key, 'claude', {session, prompt: extra.prompt});
    case 'usage': return op(key, 'usage', {}, '额度已更新。');
    case 'fork': return op(key, 'configure', {session, options: {when_open: 'fork', mode: 'managed'}}, '已改为在副本中自动继续。');
    case 'external': return op(key, 'configure', {session, options: {external: true}}, '已确认。');
    case 'extend': return op(key, 'rules', {session, goal, changes: {hours: 72}}, '已延长 3 天。');
    case 'retry': return op(key, 'retry', {session, goal, ...extra}, '会重新送审。');
    case 'disable': return op(key, 'disable', goal ? {session, goal} : {session}, '已停止跟踪。');
    case 'confirm': case 'accept': return op(key, what, {session, goal}, what === 'confirm' ? '已确认，静默期结束后送审。' : '目标已结束。');
    case 'unblock': return op(key, 'unblock', {session}, '正在重试。');
    default: return op(key, what, extra);       // report, rework, codex, packet
  }
}

function projectGroup({p, all, rows}) {
  const goals = all.flatMap(x => x.goals.filter(g => g.enabled && !g.finished).map(g => ({x, g}))), on = goals.filter(y => y.g.monitor).length;
  const many = want => act('bulk' + p.root, async () => {
    const items = goals.filter(y => y.g.monitor !== want).map(({x, g}) => ({op: 'monitor', args: {session: x.session, goal: g.id, on: want}}));
    const failed = await call('batch', {items});
    if (failed.length) throw new Error(`${failed.length} 项监控更新失败：${[...new Set(failed.map(f => f.message))].join(' ')}`);
  }, want ? '这个项目的监控已全部开启。' : '这个项目的监控已全部暂停。');
  return h('section.project', {key: p.root},
    h('div.row.spread', null, h('h2', null, icon(ICON.folder), h('span', {title: p.name}, p.name), h('small', {title: p.root}, short(p.root))),
      h('div.row', null, p.hooks.state !== 'ok' && h('button.tag.warn', {type: 'button', onclick: () => openHooks(p.root)}, 'Hook ' + (T.HOOKS[p.hooks.state] || '异常')),
        goals.length > 1 && btn(on === goals.length ? '全部暂停' : '全部开启', () => many(on !== goals.length), {kind: 'plain', key: 'bulk' + p.root}), btn('添加', () => show('add', p.root), {kind: 'plain'}))),
    rows.map(sessionCard));
}

const hasGoals = x => x.goals.some(g => g.review !== 'none' && g.enabled && !g.finished);

function sessionCard(x) {
  const open = S.open.has(x.session), limit = T.limitText(x, view().now), live = x.runs.filter(r => ['claimed', 'dispatching'].includes(r.status));
  const flip = () => { open ? S.open.delete(x.session) : S.open.add(x.session); draw(); };
  return h('article.session' + (x.enabled ? '' : '.off'), {key: x.session},
    h('div.row.spread', null,
      h('button.title', {type: 'button', onclick: flip, 'aria-expanded': String(open)}, h('span.fold' + (open ? '.open' : ''), null, icon(ICON.more)), h('b', null, nameOf(x)), x.title && h('code', null, x.session.slice(0, 8))),
      h('div.row', null, x.needs ? tag('待处理', 'warn') : T.unstarted(x) ? tag('新会话') : tag(T.stateText(x), T.running(x) || x.presence === 'busy' ? 'run' : ''), x.enabled && tag(T.MODE[x.mode]), x.parent && tag('副本'),
        T.unstarted(x) ? btn('在终端中启动', () => op('go' + x.session, 'terminal', {session: x.session, prompt: hasGoals(x) ? '请按会话开始时给出的目标开始工作。' : ''}), {key: 'go' + x.session, title: '在 VS Code 终端中启动新会话'})
          : btn('打开会话', () => op('go' + x.session, 'claude', {session: x.session}), {kind: 'plain', key: 'go' + x.session}))),
    limit && h('p.limit', null, limit),
    live.map(r => h('p.live', {key: r.id}, h('span.spin', {'aria-hidden': 'true'}), T.runText(r), h('small', null, T.clock(r.ts) + ' 开始'), btn('停止', () => op('stop' + r.id, 'stop', {action: r.id}, '正在停止。'), {kind: 'plain', key: 'stop' + r.id}))),
    h('ul.goals', null, x.goals.map(g => goalRow(x, g))),
    x.child && !x.goals.length && h('p.quiet', null, '已转至会话副本继续。 ', btn('查看副本', () => show('home', x.child), {kind: 'plain'})),
    open && sessionDetail(x));
}

function goalRow(x, g) {
  const key = x.session + g.id, set = on => op(key, 'monitor', {session: x.session, goal: g.id, on});
  return h('li', {key: g.id}, dot(T.goalTone(g, x)), h('div', null, h('b', null, g.title || g.id), h('span', null, T.goalText(g, x, view().now))),
    g.enabled && !g.finished ? toggle(g.monitor, set, `${g.monitor ? '暂停' : '开启'}监控：${g.title || g.id}`, S.busy.has(key)) : null);
}

// ------------------------------------------------ details of one session

function sessionDetail(x) {
  const id = x.session, set = (name, value) => op('set' + id, 'configure', {session: id, options: {[name]: value}}, '已保存。');
  return h('div.detail', null,
    x.cwd && x.cwd !== x.root && h('p.path', null, '会话目录 ', short(x.cwd)),
    x.checkpoint && h('p.quiet', null, T.checkpointText(x.checkpoint)),
    x.goals.map(g => goalDetail(x, g)),
    more('set' + id, '会话设置', () => optionFields(x, set, {title: true, limitsOnly: !hasGoals(x)})),
    more('jobs' + id, `外部作业${x.jobs.length ? `（${x.jobs.length}）` : ''}`, () => jobs(x)),
    x.runs.length ? more('runs' + id, '续跑与审阅记录', () => h('ul.log', null, x.runs.map(r => h('li', {key: r.id}, h('time', null, T.clock(r.ended || r.ts)), h('span', null, T.runText(r), r.turns ? h('small', null, ` ${r.turns} 轮`) : null),
      r.action === 'review' && r.packet && (r.status === 'reviewed' ? btn('意见', () => op('r' + r.id, 'report', {action: r.id}), {kind: 'plain'}) : btn('审阅包', () => op('r' + r.id, 'packet', {action: r.id}), {kind: 'plain'})),
      r.action === 'review' && r.packet && r.thread && btn('Codex', () => op('r' + r.id, 'codex', {action: r.id}), {kind: 'plain'}))))) : null,
    more('log' + id, '事件', () => events(id)),
    h('div.row', null, x.incident && btn('填写重置时间', () => openArm(id), {kind: 'second'}),
      x.presence === 'unknown' && !x.running && !T.unstarted(x) && btn('标记为已关闭', () => op('c' + id, 'closed', {session: id}, '已标记。'), {kind: 'second', title: '仅在确认会话窗口已关闭时使用'}),
      btn('复制会话 ID', () => op('copy', 'copy', {value: id}, '已复制。'), {kind: 'plain'}),
      h('span.grow'), x.enabled && btn('停止跟踪', () => op('d' + id, 'disable', {session: id}, '已停止跟踪。'), {kind: 'plain', key: 'd' + id}), btn('删除记录', () => op('f' + id, 'forget', {session: id}, '记录已删除。'), {kind: 'plain.danger', key: 'f' + id})));
}

function goalDetail(x, g) {
  const key = x.session + g.id, set = changes => op('g' + key, 'rules', {session: x.session, goal: g.id, changes}, '已保存。'), left = g.deadline - view().now;
  if (g.review === 'none') return h('div.row', null, h('span', null, g.goal, ' 有效期到 ', T.clock(g.deadline)),
    g.enabled ? btn('延长到 7 天后', () => set({hours: 168}), {kind: 'plain', key: 'g' + key})
      : btn('重新跟踪', () => op('x' + key, 'enroll', {session: x.session, root: x.root, goals: [specOf(g)], rules: {review: 'none', monitor: false}}, '已重新跟踪，请确认设置后开启监控。'), {kind: 'plain', key: 'x' + key}));
  return more('goal' + key, h('span', null, '目标 · ', g.title || g.id), () => [
    h('p.goaltext', null, g.goal),
    h('ul.criteria', null, Object.entries(g.criteria).map(([k, c]) => h('li', {key: k}, c.description, c.path && h('button.path', {type: 'button', onclick: () => op('o' + k, 'open-file', {root: x.root, file: c.path, session: x.session})}, c.path), ruleText(c) && h('small', null, ruleText(c))))),
    h('div.fields', null,
      field('审阅方式', choose(g.review, g.review === 'gui-queue' ? T.REVIEW : without(T.REVIEW, 'gui-queue'), review => set({review})), REVIEW_HELP[g.review]),
      field('送审前静默时间', choose(g.idle, withOwn(IDLE, g.idle, v => T.span(v)), v => set({idle: Number(v)})), '会话有新活动时重新计时。'),
      h('div.field', null, h('span', null, '有效期'), h('div.row', null, h('span.value', null, left > 0 ? `到 ${T.clock(g.deadline)}` : '已过期'), btn('从现在起 7 天', () => set({hours: 168}), {kind: 'plain', key: 'g' + key})))),
    check('等会话关闭后再送审', g.require_close, v => set({require_close: v})),
    check('允许在后台任务运行时验收', g.allow_background, v => set({allow_background: v}), '适用于需要持续运行的开发服务器等任务。'),
    check('送审前启用网关预检', g.judge, v => set({judge: v}), S.host.gateway.saved ? '回复未明确声明完成时暂停送审。' : '需要先在「设置与诊断」里配置网关。', !g.judge && !S.host.gateway.saved),
    h('div.row', null,
      btn('复制完成行', () => op('copy', 'copy', {value: g.marker}, '已复制。Claude 完成时要把这一行单独放在回复最后。'), {kind: 'second'}),
      btn('存入目标库', () => op('s' + key, 'goal-save', {root: x.root, spec: specOf(g)}, '已存入这个项目的目标库。'), {kind: 'second', key: 's' + key}),
      g.candidate && !g.candidate.suspended && !g.finished && g.enabled && !x.incident && !x.running && x.phase !== 'active' && btn('现在就送审', () => op('n' + key, 'retry', {session: x.session, goal: g.id}, '会重新送审。'), {kind: 'second', key: 'n' + key, title: '对同一个完成结果再审一次'}),
      h('span.grow'),
      !g.finished && g.enabled && btn('标为已完成', () => op('a' + key, 'accept', {session: x.session, goal: g.id}, '目标已结束。'), {kind: 'plain', key: 'a' + key}),
      g.enabled && !g.finished ? btn('停止跟踪', () => op('x' + key, 'disable', {session: x.session, goal: g.id}, '已停止跟踪这个目标。'), {kind: 'plain', key: 'x' + key})
        : btn('重新跟踪', () => op('x' + key, 'enroll', {session: x.session, root: x.root, goals: [specOf(g)], rules: {review: g.review, gui_thread: g.gui_thread || undefined, idle: g.idle, require_close: g.require_close, judge: g.judge, allow_background: g.allow_background, monitor: false}}, '已重新开始跟踪，监控尚未开启。'), {kind: 'plain', key: 'x' + key})),
  ]);
}
const without = (o, ...names) => Object.fromEntries(Object.entries(o).filter(([k]) => !names.includes(k)));
const specOf = g => ({id: g.id, title: g.title || undefined, goal: g.goal, criteria: g.criteria, review_files: g.review_files});
const RULE = {none: '只要文件存在', exact_line: '有一行正好是', contains: '包含文字', not_contains: '不包含文字'};
const ruleText = c => { const k = ['exact_line', 'contains', 'not_contains'].find(n => c[n] !== undefined); return k ? `${RULE[k]}「${c[k]}」` : ''; };

function optionFields(o, set, {title, limitsOnly}) {
  const extra = [
    h('div.fields', null, o.mode === 'managed' && field('续跑模型', h('input', {value: o.model || '', placeholder: '沿用会话原来的模型', list: 'models', maxlength: 80, onchange: e => set('model', e.target.value.trim() || null)}), '支持 sonnet、haiku 等简称。'),
      o.mode === 'managed' && field('单次续跑轮数上限', h('input', {type: 'number', min: 1, max: 200, value: o.max_turns, onchange: e => set('max_turns', Number(e.target.value))}), '达到上限后停止续跑并发送通知。')),
    h('datalist', {id: 'models'}, ['opus', 'sonnet', 'haiku'].map(value => h('option', {value}))),
    !limitsOnly && check('向 Claude 发送目标说明', o.announce, v => set('announce', v), '通过 Hook 提供目标、验收项和完成行格式。关闭后需手动提供。'),
    field('阶段总结中断识别阈值', h('input', {type: 'number', min: 0, max: 100, step: 1, value: o.checkpoint_score ?? 0,
      onchange: e => set('checkpoint_score', Number(e.target.value))}),
      '0 关闭。1–100 分，建议 75，越低越宽松。开启会将疑似额度中断的回复片段（最多 1200 字）发给已保存的网关。仍须官方满额和恢复读数。'),
    (title || !limitsOnly) && check('额度即将用尽时提醒 Claude 保存进度', o.wrapup, v => set('wrapup', v), '5 小时或本周额度接近上限时，提醒 Claude 在合适的位置暂停并记录进度。'),
  ];
  return [
    h('div.fields', null,
      title && field('名称', h('input', {value: S.forms[o.session] ?? o.title ?? '', maxlength: 200, placeholder: '会话 ' + o.session.slice(0, 8),
        oninput: e => { S.forms[o.session] = e.target.value; },
        onchange: async e => {
          const value = e.target.value;
          if (await set('title', value.trim() || null) && S.forms[o.session] === value) delete S.forms[o.session];
        }})),
      field('额度恢复后', choose(o.mode, T.MODE, v => set('mode', v)), MODE_HELP[o.mode]),
      o.mode === 'managed' && field('会话未关闭时', choose(o.when_open, {notify: '仅提醒', idle: '空闲时续写原会话', fork: '在副本中继续'}, v => set('when_open', v)), OPEN_HELP[o.when_open]),
      o.mode === 'managed' && field('后台续跑的权限', choose(o.permissions, T.PERMISSION, v => set('permissions', v)), PERMISSION_HELP[o.permissions])),
    (!limitsOnly || o.mode === 'managed') && check('确认无外部作业，或所有外部作业均会登记', o.external, v => set('external', v), '外部作业包括在 Claude 之外运行的训练、部署和流水线等。自动执行前需确认此项。'),
    title ? extra : more('addmore', '更多选项', () => [!limitsOnly && reviewChecks(S.add), ...extra]),
  ];
}

function jobs(x) {
  const id = x.session, f = S.forms['job' + id] ||= {name: ''};
  const add = () => f.name.trim() && op('job' + id, 'job', {session: id, name: f.name.trim(), start: true}, '已登记，结束前不会自动续跑或送审。').then(() => { f.name = ''; draw(); });
  return [h('p.quiet', null, '登记后，作业结束前暂停自动续跑和送审。也可通过命令行登记。'),
    x.jobs.map(name => h('div.row', {key: name}, h('code', null, name), btn('已结束', () => op('job' + id, 'job', {session: id, name, start: false}, '已登记结束。'), {kind: 'second', key: 'job' + id}))),
    h('div.row', null, h('input', {value: f.name, maxlength: 64, placeholder: '作业名称，例如 train-01', 'aria-label': '作业名称', oninput: e => { f.name = e.target.value; }, onkeydown: e => e.key === 'Enter' && add()}), btn('登记作业', add, {kind: 'second', key: 'job' + id}))];
}

function events(id) {
  const x = sessionOf(id), had = S.history[id];
  if (!had || had.last !== x.last) {
    S.history[id] = {last: x.last, rows: had?.rows};
    call('history', {session: id}).then(rows => { S.history[id].rows = rows; draw(); }, e => say(e.message, true));
  }
  const rows = S.history[id].rows;
  return !rows ? h('p.quiet', null, '正在读取…') : h('ul.log.scroll', null, rows.slice().reverse().map((e, i) => h('li', {key: e.ts + e.event + i}, h('time', null, T.clock(e.ts)), h('span', null, T.eventText(e, k => x.goals.find(g => g.id === k)?.title || k)))));
}

// ------------------------------------------------ 添加监控

function openAdd(root) {
  const v = view();
  S.add ||= {root: '', sessions: null, listed: true, picked: new Set(), fresh: 0, goals: new Set(), skip: new Set(), rules: {...RULES}, options: {...OPTIONS}, monitor: false, code: null, find: ''};
  const known = [...S.host.folders.map(f => f.root), ...(v?.projects || []).map(p => p.root)];
  if (root && !root.includes('|')) pickRoot(root); else if (!S.add.root && known.length) pickRoot(known[0]); else if (S.add.root) pickRoot(S.add.root, true);
}
function pickRoot(root, keep) {
  const a = S.add;
  if (a.root !== root) Object.assign(a, {sessions: null, sessionsError: null, picked: new Set(), goals: new Set(), skip: new Set(), code: null, fresh: 0, hooks: null, monitor: false});
  a.root = root;
  a.hooks = view().projects.find(p => p.root === root)?.hooks || a.hooks;
  loadSessions(keep);
  loadGoals(root);
  call('hooks-plan', {root}).then(p => { if (a.root === root) { a.hooks = {state: p.changed ? (p.replaces.length ? 'other' : 'none') : 'ok', file: p.file}; draw(); } }, e => { if (a.root === root) { a.hooks = {state: 'broken', message: e.message}; draw(); } });
  draw();
}
function loadSessions() {
  const a = S.add, root = a.root;
  a.sessionsError = null;
  return call('sessions', {root}).then(r => {
    if (a.root === root) { a.sessions = r.sessions; a.listed = r.listed; draw(); }
  }, e => {
    if (a.root === root) { a.sessionsError = e.message; draw(); }
  });
}

function add() {
  const a = S.add || (openAdd(), S.add), v = view();
  const places = new Map([...S.host.folders.map(f => [f.root, f.name + '（当前窗口）']), ...v.projects.filter(p => !S.host.folders.some(f => f.root === p.root)).map(p => [p.root, p.name])]);
  if (a.root && !places.has(a.root)) places.set(a.root, a.root.split(/[\\/]/).pop());
  const browse = () => act('folder', async () => pickRoot(await call('pick-folder')));
  if (!a.root) return h('section.box.hero', null, h('h1', null, '选择项目'), h('p', null, '选择会话所在的项目文件夹。'), btn('选择文件夹…', browse));
  const library = (S.lib?.root === a.root && S.lib.rows) || [], goals = library.filter(g => a.goals.has(g.spec.id));
  const targets = [...a.picked].map(s => ({id: s, cwd: a.sessions?.find(y => y.session === s)?.cwd, hooks: a.sessions?.find(y => y.session === s)?.hooks, name: a.sessions?.find(y => y.session === s)?.title || '会话 ' + s.slice(0, 8), tracked: sessionOf(s)})).concat(Array.from({length: a.fresh}, (_, i) => ({id: 'new' + i, name: a.fresh > 1 ? `新会话 ${i + 1}` : '新会话', fresh: true})));
  const cell = (t, g) => !a.skip.has(t.id + '|' + g.spec.id) && !held(t, g);
  const held = (t, g) => t.tracked?.goals.some(y => y.id === g.spec.id && y.enabled && !y.finished && y.deadline > v.now);
  // Only an intentionally empty selection means quota-only. Missing goals or unchecked matrix cells never do.
  const limitsOnly = a.goals.size === 0;
  const plan = targets.map(t => ({t, list: goals.filter(g => cell(t, g))})).filter(x => limitsOnly || x.list.length);
  const pairs = plan.reduce((n, x) => n + x.list.length, 0), ready = a.hooks?.state === 'ok';
  // Sessions in a worktree or sub-folder may read settings of their own, which the project's hooks do not reach.
  const apart = [...new Map(targets.filter(t => t.hooks && t.hooks.state !== 'ok').map(t => [t.hooks.root, t.hooks])).values()];
  const needsExternal = !limitsOnly || a.options.mode === 'managed';
  const tracked = limitsOnly && targets.find(t => t.tracked?.enabled || t.tracked?.child)?.tracked;
  const why = !targets.length ? '请选择会话'
    : S.lib?.draft ? '请先保存或取消目标草稿'
    : goals.length !== a.goals.size ? '请重新选择目标'
    : tracked ? '已跟踪的会话无需重复添加'
    : !plan.length ? '没有可添加的目标组合'
    : apart.length || !ready && targets.some(t => !t.hooks) ? '请先安装 Hook'
    : !limitsOnly && a.rules.review === 'gui-queue' && !a.rules.gui_thread ? '请填写审阅会话 ID'
    : a.monitor && needsExternal && !a.options.external ? '请确认外部作业' : '';
  const summary = !plan.length ? '选择会话后可查看监控范围。' : limitsOnly
    ? `${plan.length} 个会话 · 仅监控额度 · ${T.MODE[a.options.mode]}`
    : `${plan.length} 个会话 · ${pairs} 个目标`;
  return [
    h('section.box', null, h('h2', null, h('b.num', null, '1'), '项目'),
      h('div.row', null, choose(a.root, Object.fromEntries(places), pickRoot, {'aria-label': '项目'}), btn('其他文件夹…', browse, {kind: 'second', key: 'folder'})),
      h('p.path', null, short(a.root)),
      a.hooks && (ready ? h('p.quiet', null, dot('ok'), ' Hook 已就绪，可接收会话事件。')
        : h('div.note', null, h('p', null, a.hooks.message || (a.hooks.state === 'other' ? '项目 Hook 指向其他状态库或版本较旧。' : '项目尚未安装 Hook。安装后可接收会话启动、完成和额度中断事件。')), btn('查看并安装', () => openHooks(a.root), {key: 'hooks'})))),
    h('section.box', null, h('h2', null, h('b.num', null, '2'), '会话', h('small', null, '可以多选')), sessionPicker(a),
      apart.map(p => h('div.note', {key: 'hooks' + p.root}, h('p', null, `所选会话使用 ${short(p.root)} 中的设置。该目录的 Hook ${T.HOOKS[p.state] || '异常'}，无法接收会话事件。`), btn('查看并安装', () => openHooks(p.root, false, a.root), {key: 'hooks'})))),
    h('section.box', null, h('h2', null, h('b.num', null, '3'), '目标', h('small', null, '可选')),
      h('p.quiet', null, limitsOnly ? '留空时仅监控额度。恢复后可自动续跑或仅提醒，无需验收和审阅。' : '每个目标单独验收和审阅。取消选择所有目标后，仅监控额度。'),
      goals.length !== a.goals.size && btn('清除目标选择', () => { a.goals.clear(); a.skip.clear(); draw(); }, {kind: 'plain'}),
      goalPicker(a, library),
      targets.length && goals.length && targets.length + goals.length > 2 ? h('div.matrix', null, h('table', null,
        h('thead', null, h('tr', null, h('th', null, '分配目标'), goals.map(g => h('th', {key: g.spec.id, scope: 'col'}, g.spec.title || g.spec.id)))),
        h('tbody', null, targets.map(t => h('tr', {key: t.id}, h('th', {scope: 'row'}, t.name), goals.map(g => h('td', {key: g.spec.id}, held(t, g) ? h('small', null, '已在跟踪')
          : h('input', {type: 'checkbox', checked: cell(t, g), 'aria-label': `${t.name}：${g.spec.title || g.spec.id}`, onchange: e => { const k = t.id + '|' + g.spec.id; e.target.checked ? a.skip.delete(k) : a.skip.add(k); draw(); }}))))))) ) : null),
    h('section.box', null, h('h2', null, h('b.num', null, '4'), '监控规则', h('small', null, '适用于本次添加的会话，可在总览中单独调整')), ruleFields(a, limitsOnly), optionFields(a.options, (k, value) => { a.options[k] = k === 'model' ? value || '' : value; draw(); }, {limitsOnly})),
    h('div.box.row.spread.final', null, h('div', null, h('p', null, summary), check('添加后立即开启监控', a.monitor, on => { a.monitor = on; draw(); }, a.monitor ? '' : '未勾选时仅保存设置，需在总览中开启监控。')),
      h('div.row', null, why && h('span.quiet', null, why),
        tracked && btn('查看会话设置', () => {
          const id = tracked.child || tracked.session;
          S.open.add('set' + id);
          show('home', id);
        }, {kind: 'second'}),
        btn(S.busy.has('enroll') ? '正在添加…' : '开始跟踪', () => submit(plan), {key: 'enroll', disabled: !!why}))),
  ];
}

function sessionPicker(a) {
  if (a.sessionsError) return h('div.row', null, a.sessionsError, btn('刷新列表', () => act('sessions', loadSessions), {key: 'sessions'}));
  if (!a.sessions) return h('p.quiet', null, '正在读取会话…');
  const words = a.find.trim().toLowerCase(), rows = a.sessions.filter(x => !words || (x.title + x.session + x.cwd).toLowerCase().includes(words));
  const flip = (s, on) => { on ? a.picked.add(s) : a.picked.delete(s); draw(); };
  const row = x => h('label.pick', {key: x.session}, h('input', {type: 'checkbox', checked: a.picked.has(x.session), onchange: e => flip(x.session, e.target.checked)}),
    h('span', null, h('b', null, x.title || '未命名会话'), h('small', null, [x.session.slice(0, 8), x.last || x.started ? T.clock(x.last || x.started) : '', x.cwd && x.cwd !== a.root ? short(x.cwd) : ''].filter(Boolean).join(' · '))),
    tag(x.status ? {busy: '运行中', waiting: '等待输入', idle: '空闲'}[x.status] || '已打开' : a.listed ? '已关闭' : '状态未知', x.status === 'busy' ? 'run' : ''), sessionOf(x.session)?.enabled && tag('已跟踪', 'ok'));
  return [
    a.sessions.length > 8 && h('input.search', {type: 'search', placeholder: '按名称、ID 或文件夹筛选', 'aria-label': '筛选会话', value: a.find, oninput: e => { a.find = e.target.value; draw(); }}),
    !a.listed && h('p.quiet', null, '无法获取 Claude Code 的会话列表，仅显示 Hook 记录过的会话。'),
    rows.length ? h('div.picks', null, rows.map(row)) : h('p.quiet', null, a.sessions.length ? '没有匹配的会话。' : '该项目暂无可用会话。'),
    h('div.row', null, btn('刷新列表', () => act('sessions', loadSessions), {kind: 'plain', key: 'sessions'}),
      h('label.inline', null, '新建', h('input', {type: 'number', min: 0, max: 10, value: a.fresh, onchange: e => { a.fresh = Math.max(0, Math.min(10, Number(e.target.value) || 0)); draw(); }}), '个会话')),
    a.fresh > 0 && h('p.quiet', null, '添加后可在 VS Code 终端中启动新会话。未设置目标时，请在终端中输入任务。'),
    more('pickcode', '查找未列出的会话', () => [
      h('p', null, '复制识别消息，在目标会话中单独发送，然后返回此处选择「查找」。'),
      h('div.row', null, btn('复制识别消息', () => act('code', async () => { a.code = await call('pick-code'); }, '已复制，请在目标会话里单独发送。'), {kind: 'second', key: 'code'}),
        btn('查找', () => act('code', async () => {
          const root = a.root, hits = await call('picked', {root, code: a.code});
          if (!hits.length) throw new Error('尚未收到识别消息。请确认 Hook 已安装，且消息已发送至当前项目的会话。识别消息 30 分钟内有效。');
          if (a.root !== root) return;
          await loadSessions();
          if (a.root !== root || a.sessionsError) return;
          for (const x of hits) { a.picked.add(x.sid); if (!a.sessions.some(y => y.session === x.sid)) a.sessions.unshift({session: x.sid, cwd: x.cwd, last: x.ts, title: null, status: null}); }
        }, '找到了，已选中。'), {kind: 'second', key: 'code', disabled: !a.code}))]),
  ];
}

function goalPicker(a, library) {
  if (S.lib?.draft) return goalEditor();
  return [
    library.length ? h('div.picks', null, library.map(({spec}) => h('label.pick', {key: spec.id}, h('input', {type: 'checkbox', checked: a.goals.has(spec.id), onchange: e => { e.target.checked ? a.goals.add(spec.id) : a.goals.delete(spec.id); draw(); }}),
      h('span', null, h('b', null, spec.title || spec.id), h('small', null, spec.goal)), h('small', null, `${Object.keys(spec.criteria).length} 条验收项`)))) : null,
    h('div.row', null, btn('新建目标', () => editGoal(), {kind: library.length ? 'second' : ''}), btn('导入文件…', () => importGoal(), {kind: 'plain', key: 'import'})),
  ];
}

function ruleFields(a, limitsOnly) {
  const r = a.rules, set = (k, v) => { r[k] = v; draw(); };
  return [h('div.fields', null,
    !limitsOnly && field('审阅方式', choose(r.review, T.REVIEW, v => set('review', v)), REVIEW_HELP[r.review]),
    !limitsOnly && r.review === 'gui-queue' && field('Codex 审阅会话 ID', h('input', {value: r.gui_thread, placeholder: '只读会话 ID', onchange: e => set('gui_thread', e.target.value.trim())}), '请先在 Codex 中将该会话设为只读。'),
    !limitsOnly && field('送审前静默时间', choose(r.idle, IDLE, v => set('idle', Number(v)))),
    field('有效期', choose(r.hours, HOURS, v => set('hours', Number(v))), '本周额度用尽时，有效期自动延长至额度重置后。'))];
}
function reviewChecks({rules: r}) {
  return [check('等会话关闭后再送审', r.require_close, v => { r.require_close = v; draw(); }),
    check('送审前启用网关预检', r.judge, v => { r.judge = v; draw(); }, S.host.gateway.saved ? '回复未明确声明完成时暂停送审。' : '需要先在「设置与诊断」里配置网关。', !S.host.gateway.saved)];
}

async function submit(plan) {
  const a = S.add, o = a.options, limitsOnly = a.goals.size === 0;
  const rules = limitsOnly ? {review: 'none', hours: a.rules.hours, monitor: a.monitor}
    : {...a.rules, gui_thread: a.rules.review === 'gui-queue' ? a.rules.gui_thread : null, monitor: a.monitor};
  const options = {...o, model: o.model || null};
  if (limitsOnly) {
    options.announce = options.wrapup = false;
    if (o.mode === 'observe') Object.assign(options, {external: false, when_open: 'notify'});
  }
  const items = plan.map(({t, list}) => ({op: 'enroll', args: {root: a.root, ...(t.fresh ? {} : {session: t.id, expected_cwd: t.cwd}), goals: list.map(g => g.spec), rules, options}}));
  await act('enroll', async () => {
    const known = new Set(view().sessions.map(x => x.session));
    const failed = await call('batch', {items}), bad = new Set(failed.map(f => f.i));
    plan.forEach(({t}, i) => { if (!bad.has(i)) t.fresh ? a.fresh-- : a.picked.delete(t.id); });
    if (failed.length) throw new Error(failed.map(f => `${plan[f.i].t.name}：${f.message}`).join(' '));
    a.goals.clear();
    a.skip.clear();
    a.monitor = false;
    S.only = 'all';
    S.find = '';
    S.tab = 'home';
    for (const x of view().sessions) if (!known.has(x.session)) S.open.add(x.session);
  }, `已添加 ${plan.length} 个会话。${a.monitor ? '监控已开启。' : '监控已暂停。'}${plan.some(x => x.t.fresh) ? '新会话请选择「在终端中启动」。' : ''}`);
}

// ------------------------------------------------ 目标库

const libraries = new Map();
function loadGoals(root) {
  const v = view(), first = root || S.lib?.root || S.host.folders[0]?.root || v?.projects[0]?.root;
  if (!first) { S.lib = {root: null, rows: []}; return; }
  if (!libraries.has(first)) libraries.set(first, {root: first, rows: null, draft: null});
  S.lib = libraries.get(first);
  call('goals', {root: first}).then(rows => { if (S.lib.root === first) { S.lib.rows = rows; draw(); } }, e => say(e.message, true));
}

function goals() {
  const v = view(), lib = S.lib || (loadGoals(), S.lib);
  const places = Object.fromEntries([...S.host.folders, ...v.projects].map(p => [p.root, p.name]));
  const browse = () => act('folder', async () => loadGoals(await call('pick-folder')));
  if (!lib.root) return h('section.box.hero', null, h('h1', null, '目标库'), h('p', null, '目标按项目保存。先选一个项目文件夹。'), btn('选择文件夹…', browse));
  if (!(lib.root in places)) places[lib.root] = lib.root.split(/[\\/]/).pop();
  if (lib.draft) return h('section.box', null, h('h2', null, lib.draft.replace ? '编辑目标' : '新建目标'), goalEditor());
  const used = id => v.sessions.filter(x => x.root === lib.root && x.goals.some(g => g.id === id && g.enabled && !g.finished)).length;
  return [
    h('div.row.spread', null, h('div.row', null, choose(lib.root, places, r => { loadGoals(r); draw(); }, {'aria-label': '项目'}), btn('其他文件夹…', browse, {kind: 'plain', key: 'folder'})),
      h('div.row', null, btn('导入文件…', importGoal, {kind: 'second', key: 'import'}), btn('新建目标', () => editGoal()))),
    h('p.quiet', null, '请为目标填写预期结果和验收条件。同一目标可分配给多个会话。修改目标库不会影响已跟踪的会话。'),
    !lib.rows ? h('p.quiet', null, '正在读取…') : !lib.rows.length ? h('section.box.hero', null, h('h1', null, '暂无目标'), h('p', null, '例如「修复登录超时」：测试全部通过，并在 CHANGELOG 里写明原因。'), btn('新建目标', () => editGoal()))
      : lib.rows.map(({spec, ts}) => h('article.box.goal', {key: spec.id}, h('div.row.spread', null, h('h3', null, spec.title || spec.id), h('small.quiet', null, `${T.clock(ts)} 修改${used(spec.id) ? ` · ${used(spec.id)} 个会话在用` : ''}`)),
        h('p.goaltext', null, spec.goal), h('ul.criteria', null, Object.entries(spec.criteria).map(([k, c]) => h('li', {key: k}, c.description, c.path && h('code', null, c.path), ruleText(c) && h('small', null, ruleText(c))))),
        h('div.row', null, btn('用于会话…', () => { show('add', lib.root); S.add.goals.add(spec.id); draw(); }), btn('编辑', () => editGoal(spec, true), {kind: 'second'}), btn('复制一份', () => editGoal({...spec, id: '', title: (spec.title || spec.id) + ' 副本'}), {kind: 'plain'}),
          h('span.grow'), S.confirm === 'goal' + spec.id ? [h('span.quiet', null, '从目标库删除？'), btn('删除', () => op('gd', 'goal-delete', {root: lib.root, id: spec.id}, '已删除。').then(() => { S.confirm = null; loadGoals(lib.root); }), {kind: 'danger', key: 'gd'}), btn('保留', () => { S.confirm = null; draw(); }, {kind: 'plain'})]
            : btn('删除', () => { S.confirm = 'goal' + spec.id; draw(); }, {kind: 'plain.danger'})))),
  ];
}

const newId = title => ((title || '').toLowerCase().match(/[a-z0-9]+/g) || []).join('-').slice(0, 40) || 'goal-' + Math.random().toString(36).slice(2, 7);
function editGoal(spec, replace = false) {
  const rows = Object.entries(spec?.criteria || {c1: {description: ''}}).map(([key, c]) => {
    const rule = ['exact_line', 'contains', 'not_contains'].find(n => c[n] !== undefined) || 'none';
    return {key, description: c.description, path: c.path || '', rule, value: c[rule] || ''};
  });
  S.lib.draft = {id: spec?.id || '', title: spec?.title || '', goal: spec?.goal || '', rows, files: spec?.review_files || [], replace, check: null};
  draw();
}
const importGoal = () => act('import', async () => editGoal(await call('goal-import', {root: S.lib.root})), '已读入，确认后保存。');

function draftSpec(d) {
  d.id ||= newId(d.title);
  const criteria = {};
  for (const r of d.rows) {
    if (!r.description.trim() && !r.path) continue;
    criteria[r.key] = {description: r.description.trim(), ...(r.path ? {path: r.path} : {}), ...(r.path && r.rule !== 'none' ? {[r.rule]: r.value} : {})};
  }
  return {id: d.id, ...(d.title.trim() ? {title: d.title.trim()} : {}), goal: d.goal.trim(), criteria, review_files: d.files};
}

function goalEditor() {
  const d = S.lib.draft, root = S.lib.root, type = (o, k) => e => { o[k] = e.target.value; d.check = null; };
  const pick = (many, fn) => act('files', async () => { fn(await call('pick-files', {root, many})); d.check = null; });
  const addRow = () => { let n = d.rows.length + 1; while (d.rows.some(r => r.key === 'c' + n)) n++; d.rows.push({key: 'c' + n, description: '', path: '', rule: 'none', value: ''}); draw(); };
  const bad = code => code && (code.code ? T.problem(code.code, code, code.text) : null);
  const save = () => act('save', async () => {
    const spec = draftSpec(d);
    await call('goal-save', {root, spec, replace: d.replace});
    const lib = libraries.get(root);
    if (lib?.draft === d) lib.draft = null;
    if (S.lib !== lib) return;
    if (S.tab === 'add' && S.add.root === root) S.add.goals.add(spec.id);
    loadGoals(root);
  }, '目标已保存。');
  return h('div.editor', null,
    field('标题', h('input', {value: d.title, maxlength: 120, placeholder: '例如：修复登录超时', oninput: type(d, 'title')})),
    field('目标说明', h('textarea', {value: d.goal, rows: 4, maxlength: 8000, placeholder: '请说明预期结果和工作范围，供 Claude 和审阅者参考。', oninput: type(d, 'goal')})),
    h('fieldset', null, h('legend', null, '验收条件', h('small', null, '每项填写一个可验证的结果。所选证据文件将在验收时检查并提交审阅。')),
      d.rows.map((r, i) => h('div.crit', {key: r.key}, h('div.row', null, h('span.num', null, i + 1), h('input.grow', {value: r.description, maxlength: 2000, 'aria-label': `验收项 ${i + 1}`, placeholder: '例如：全部测试通过，结果保存在 test-result.txt', oninput: type(r, 'description')}),
        d.rows.length > 1 && h('button.icon', {type: 'button', title: '删除这一条', 'aria-label': '删除这一条', onclick: () => { d.rows.splice(i, 1); d.check = null; draw(); }}, icon(ICON.close))),
        h('div.row.evidence', null, r.path ? [h('code', null, r.path), choose(r.rule, RULE, v => { r.rule = v; d.check = null; draw(); }, {'aria-label': '检查方式'}), r.rule !== 'none' && h('input', {value: r.value, maxlength: 500, 'aria-label': '要检查的文字', placeholder: '要检查的文字', oninput: type(r, 'value')}),
          btn('换文件', () => pick(false, ([f]) => { r.path = f; }), {kind: 'plain', key: 'files'}), btn('不用文件', () => { r.path = ''; d.check = null; draw(); }, {kind: 'plain'})]
          : [btn('选择证据文件…', () => pick(false, ([f]) => { r.path = f; }), {kind: 'plain', key: 'files'}), h('input', {value: '', 'aria-label': '证据文件的相对路径', placeholder: '或者填写完成后才会有的相对路径', onchange: e => { r.path = e.target.value.trim(); d.check = null; draw(); }})]),
        d.check && r.key in d.check.checks && h('p.result', null, dot(d.check.checks[r.key] ? 'you' : 'ok'), bad(d.check.checks[r.key]) || '现在已经满足')))),
    btn('再加一条', addRow, {kind: 'second'}),
    more('goalmore', '更多', () => [
      field('目标 ID', h('input', {value: d.id, maxlength: 64, disabled: d.replace, placeholder: '留空自动生成', oninput: type(d, 'id')}), '出现在完成行里。只能用字母、数字、- 和 _。'),
      h('div', null, h('b', null, '附加给审阅者的文件'), d.files.map((f, i) => h('div.row', {key: f}, h('code', null, f), btn('移除', () => { d.files.splice(i, 1); draw(); }, {kind: 'plain'}), d.check?.files[f]?.code && h('small.warn', null, bad(d.check.files[f])))),
        btn('添加文件…', () => pick(true, files => { d.files = [...new Set([...d.files, ...files])]; }), {kind: 'second', key: 'files'}))]),
    d.check && h('div.note', null, h('p', null, 'Claude 完成后要单独写出这一行，工具会核对验收项是否齐全：'), h('code.block', null, d.check.marker)),
    h('div.row', null, btn('保存目标', save, {key: 'save'}), btn('核对现有文件', () => act('check', async () => { d.check = await call('goal-check', {root, spec: draftSpec(d)}); }), {kind: 'second', key: 'check'}), btn('取消', () => { S.lib.draft = null; draw(); }, {kind: 'plain'})));
}

// ------------------------------------------------ 设置与诊断

function loadSettings() {
  if (S.host?.state !== 'ready') return;
  S.gateway ||= {...S.host.gateway.config};
  runDoctor();
}
const runDoctor = () => act('doctor', async () => { S.doctor = await call('doctor'); });

function settings() {
  const v = view(), g = S.gateway ||= {...S.host.gateway.config}, gw = S.host.gateway;
  const changed = Object.keys({...g, ...gw.config}).some(k => g[k] !== gw.config[k]), type = k => e => { g[k] = k === 'max_tokens' ? Number(e.target.value) : e.target.value; draw(); };
  return [
    h('section.box', null, h('div.row.spread', null, h('h2', null, '运行检查'), btn(S.busy.has('doctor') ? '正在检查…' : '重新检查', runDoctor, {kind: 'second', key: 'doctor'})),
      S.doctor ? h('ul.checks', null, S.doctor.map((c, i) => {
        const [fact, advice] = T.checkText(c);
        return h('li', {key: c.id + (c.root || i)}, dot(c.ok ? 'ok' : c.ok === null ? 'off' : 'you'), h('div', null, h('b', null, T.CHECK[c.id] || c.id, c.name && ` · ${c.name}`), h('span', null, [fact, advice].filter(Boolean).join('。'))), c.id === 'hooks' && !c.ok && c.state !== 'gone' && btn('查看并安装', () => openHooks(c.root, false, c.project !== c.root && c.project), {kind: 'plain'}));
      })) : h('p.quiet', null, '正在检查…'),
      h('p.quiet', null, `命令行部分 ${S.host.installed.version}，状态保存在 `, h('code', null, short(S.host.installed.home)), v.runner && `。自动步骤由窗口「${v.runner.label}」启动`, '。'),
      h('div.row', null, btn('重新安装命令行部分', reinstall, {kind: 'plain', key: 'install'}), btn('查看日志', () => call('log'), {kind: 'plain'}))),
    h('section.box', null, h('h2', null, '次数与额度上限'), h('p.quiet', null, '自动续跑和审阅会消耗订阅额度。可在此设置执行次数和等待时间上限。'),
      h('div.limits', null, Object.entries(T.LIMIT).map(([k, [label, unit, help]]) => h('label', {key: k}, h('span', null, label, help && h('small', null, help)), h('span.row', null, h('input', {type: 'number', value: v.limits[k], min: 0, onchange: e => { const value = Number(e.target.value); op('limits', 'limits', {changes: {[k]: value}}, '已保存。').then(ok => { if (!ok) e.target.value = v.limits[k]; else call('look'); }); }}), unit)))),
      check('允许自动续跑使用付费额度', !!v.limits.paid_usage, on => op('limits', 'limits', {changes: {paid_usage: Number(on)}}, '已保存。').then(() => call('look')), '只在你的账号开启了付费额度（usage credits）时有区别。关闭时，套餐额度再次用完就停下，等下次重置。'),
      check('Codex 不能只限定在审阅包内读取时，仍然送审', !!v.limits.broad_read, on => op('limits', 'limits', {changes: {broad_read: Number(on)}}, '已保存。').then(() => call('look')),
        S.host.windows ? 'Windows 上不提供：Codex 在那里的只读命令仍然能删除文件。请改用「在 Codex 应用里审阅」或「只准备审阅包」。' : '这样审阅过程中 Codex 可能读到审阅包以外的文件。一般不需要打开。', S.host.windows && !v.limits.broad_read)),
    h('section.box', null, h('h2', null, '预检网关', h('small', null, '可选')), h('p.quiet', null, '预检会将目标、验收项说明和最后一次回复发送至指定网关。若回复未明确声明全部完成，将暂停送审。阶段总结识别可在会话设置中单独启用。'),
      h('div.fields', null, field('协议', choose(g.provider, {anthropic: 'Anthropic Messages', openai: 'OpenAI Chat Completions'}, v2 => { g.provider = v2; draw(); })), field('认证方式', choose(g.auth, {bearer: 'Authorization: Bearer', 'x-api-key': 'x-api-key', 'api-key': 'api-key', 'x-goog-api-key': 'x-goog-api-key'}, v2 => { g.auth = v2; draw(); })),
        field('基础地址', h('input', {value: g.base, placeholder: 'https://gateway.example.com', oninput: type('base')}), '只填到域名或 /v1，不要包含具体接口路径。'), field('模型', h('input', {value: g.model, oninput: type('model')})), field('输出上限', h('input', {type: 'number', min: 16, max: 4096, value: g.max_tokens, oninput: type('max_tokens')}))),
      h('p.quiet', null, dot(gw.key ? 'ok' : 'off'), gw.key ? (gw.tested && !changed ? ' 测试通过，密钥已保存至系统安全存储。' : ' 该地址的密钥已保存，尚未测试。') : gw.stored ? ' 保存的密钥属于另一个地址或认证方式，测试时会请你重新填写。' : ' 尚未配置密钥，测试时需填写。'),
      h('div.row', null, btn(S.busy.has('gateway') ? '正在测试…' : '保存并测试', () => op('gateway', 'gateway-test', {config: g}, '测试通过。可以在目标的规则里开启预检。'), {key: 'gateway'}), btn('只保存', () => op('gateway', 'gateway-save', {config: g}, '已保存。'), {kind: 'second', key: 'gateway', disabled: !changed}),
        gw.stored && btn('更换密钥', () => op('gateway', 'gateway-test', {config: g, renew: true}, '测试通过。'), {kind: 'plain', key: 'gateway'}), gw.stored && btn('清除密钥', () => op('gateway', 'gateway-forget', {}, '密钥已清除。'), {kind: 'plain.danger', key: 'gateway'}))),
    h('section.box', null, h('h2', null, '项目'), v.projects.length ? h('ul.checks', null, v.projects.map(p => {
      const busy = v.sessions.some(x => x.root === p.root);
      return [h('li', {key: p.root}, dot(p.hooks.state === 'ok' ? 'ok' : 'off'), h('div', null, h('b', null, p.name), h('span', null, `${short(p.root)} · Hook ${T.HOOKS[p.hooks.state]}`)),
        p.hooks.state !== 'gone' && (p.hooks.state === 'ok' ? btn('移除 Hook', () => openHooks(p.root, true), {kind: 'plain'}) : btn('查看并安装', () => openHooks(p.root), {kind: 'plain'})), !busy && btn('移出列表', () => op('drop' + p.root, 'project-drop', {root: p.root}, '已移出列表，项目文件没有变化。'), {kind: 'plain', key: 'drop' + p.root})),
        (p.folders || []).map(f => h('li', {key: f.root}, dot(f.hooks.state === 'ok' ? 'ok' : f.needed ? 'you' : 'off'), h('div', null, h('b', null, `${p.name} · 会话目录`), h('span', null, `${short(f.root)} · Hook ${T.HOOKS[f.hooks.state] || '异常'}`)),
          f.hooks.state === 'ok' ? btn('移除 Hook', () => openHooks(f.root, true, p.root), {kind: 'plain'}) : btn('查看并安装', () => openHooks(f.root, false, p.root), {kind: 'plain'})))];
    })) : h('p.quiet', null, '暂无项目。')),
    h('section.box', null, h('h2', null, '清理'), h('p.quiet', null, '审阅包里有当时的证据文件副本。旧的可以删除，每次审阅的结论会保留。'),
      h('div.row', null, btn('删除 30 天前的审阅材料', () => op('purge', 'purge', {days: 30}, r => `删除了 ${r.folders} 个文件夹，${(r.bytes / 1048576).toFixed(1)} MB。`), {kind: 'second', key: 'purge'}))),
  ];
}

// ------------------------------------------------ dialogs

let dialog = null;                                   // a function returning the content, or null
function drawDialog() {
  const box = $('dialog');
  if (!dialog) { S.dialogError = null; if (box.open) box.close(); return; }
  morph(box, h('dialog', {id: 'dialog', open: box.open, onclose: () => { dialog = null; S.dialogError = null; }}, dialog(),
    S.dialogError && h('div.row.note', {role: 'alert'}, S.dialogError, btn('关闭提示', () => { S.dialogError = null; draw(); }, {kind: 'plain'}))));
  if (!box.open) box.showModal();
}
const shut = () => { dialog = null; draw(); };

// `project`: set when `root` is the folder of a session inside that project, not a project of its own.
function openHooks(root, remove = false, project = null) {
  return act('hooks', async () => {
    const plan = await call('hooks-plan', {root, remove});
    const lines = (plan.before || '').split('\n'), next = (plan.after || '').split('\n');
    const apply = () => act('apply', async () => {
      await call('hooks-apply', {root, expect: plan.expect, remove});
      if (!remove && !project) await call('project-add', {root});
      if (S.add?.root === root) S.add.hooks = {state: remove ? 'none' : 'ok'};
      if (project && S.add?.root === project) await loadSessions();
      if (S.doctor) runDoctor();
      dialog = null;
    }, remove ? 'Hook 已移除。' : 'Hook 已安装。正在运行的会话会自动加载。');
    dialog = () => [h('h2', null, remove ? '移除 Hook' : '安装 Hook'),
      !plan.changed ? h('p', null, remove ? '这个项目里没有本工具的 Hook。' : '已经是最新的，不需要改动。') : [
        h('p', null, remove ? '会从下面的文件里去掉本工具的条目，其他设置不变。' : '会在下面的文件里加入会话事件的 Hook，其他设置和 Hook 不变。原文件会先备份。'),
        h('p.path', null, short(plan.file)),
        plan.replaces.length && !remove ? h('p.warn', null, `会替换指向其他状态库的旧条目：${plan.replaces.join('、')}`) : null,
        plan.tracked ? h('p.warn', null, '该文件已由 Git 跟踪，修改后请检查提交内容。') : plan.exclude ? h('p.quiet', null, '将此文件加入本机的 .git/info/exclude，仅影响当前仓库。') : null,
        h('pre.diff', null, diff(lines, next).map(([mark, line]) => h('div' + (mark === '+' ? '.add' : mark === '-' ? '.del' : ''), null, mark + ' ' + line)))],
      h('div.row', null, plan.changed && btn(remove ? '移除' : '安装', apply, {key: 'apply'}), btn(plan.changed ? '取消' : '关闭', shut, {kind: plan.changed ? 'plain' : ''}))];
  });
}

// Line diff by common beginning and end plus a small table for the middle; settings files are short.
function diff(a, b) {
  let i = 0, j = 0;
  while (i < a.length && i < b.length && a[i] === b[i]) i++;
  while (j < a.length - i && j < b.length - i && a[a.length - 1 - j] === b[b.length - 1 - j]) j++;
  const x = a.slice(i, a.length - j), y = b.slice(i, b.length - j), out = [];
  if (x.length * y.length > 250000) out.push(...x.map(l => ['-', l]), ...y.map(l => ['+', l]));
  else {
    const L = Array.from({length: x.length + 1}, () => new Uint16Array(y.length + 1));
    for (let m = x.length - 1; m >= 0; m--) for (let n = y.length - 1; n >= 0; n--) L[m][n] = x[m] === y[n] ? L[m + 1][n + 1] + 1 : Math.max(L[m + 1][n], L[m][n + 1]);
    let m = 0, n = 0;
    while (m < x.length || n < y.length) {
      if (m < x.length && n < y.length && x[m] === y[n]) { out.push([' ', x[m]]); m++; n++; }
      else if (n >= y.length || (m < x.length && L[m + 1][n] >= L[m][n + 1])) out.push(['-', x[m++]]);
      else out.push(['+', y[n++]]);
    }
  }
  const near = lines => lines.map(l => [' ', l]);
  const head = a.slice(0, i), tail = a.slice(a.length - j);
  return [...(head.length > 3 ? [[' ', '…'], ...near(head.slice(-3))] : near(head)), ...out, ...(tail.length > 3 ? [...near(tail.slice(0, 3)), [' ', '…']] : near(tail))].filter(([, l], k, all) => l || (k && k < all.length - 1));
}

function openArm(session) {
  const x = sessionOf(session), f = {kind: x?.incident?.kind === 'seven_day' ? 'weekly' : '5h', time: ''};
  const save = () => act('arm', async () => {
    if (!f.time) throw new Error('请填写时间。');
    await call('arm', {session, kind: f.kind, time: new Date(f.time).toISOString()});
    dialog = null;
  }, '重置时间已记下。');
  dialog = () => [h('h2', null, '填写重置时间'), h('p', null, 'Claude Code 的提示或 /usage 里会写明重置时间。请照着填，不要估算。'),
    h('div.fields', null, field('额度', choose(f.kind, {'5h': '5 小时额度', weekly: '本周额度'}, v => { f.kind = v; draw(); })), field('重置时间（本机时间）', h('input', {type: 'datetime-local', value: f.time, onchange: e => { f.time = e.target.value; }}))),
    h('div.row', null, btn('保存', save, {key: 'arm'}), btn('取消', shut, {kind: 'plain'}))];
  draw();
}

setInterval(() => { if (!document.hidden) draw(); }, 30000);          // relative times and "resets at" stay right
call('ready');
