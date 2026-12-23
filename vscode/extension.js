'use strict';
// VS Code host: keeps the picture of all sessions current, starts steps that are due, and serves the setup page.
const vscode = require('vscode');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const core = require('./core');
const text = require('./media/text');
const {window, workspace, commands, env, Uri, TreeItem, ThemeIcon, ThemeColor, TreeItemCollapsibleState: Fold} = vscode;

const NAME = 'Resume Then Review';
const RUNNING = ['claimed', 'dispatching'];
const CLAUDE = 'anthropic.claude-code';
const pauseFor = ms => new Promise(resolve => setTimeout(resolve, ms));
const canonical = p => core.fold(fs.realpathSync.native(p));
const real = p => { try { return canonical(p); } catch { return core.fold(p); } };
const plain = value => String(value).replace(/\]\s*\(/g, ']（');
const messageOf = e => ['ENOENT', 'ENOTDIR'].includes(e.code) ? '文件或项目文件夹已移走，请重新选择。' : e.message;
const gatewayId = g => JSON.stringify(Object.fromEntries(Object.entries(g).sort(([a], [b]) => a.localeCompare(b))));
const folders = () => (workspace.workspaceFolders || []).filter(f => f.uri.scheme === 'file').map(f => ({root: real(f.uri.fsPath), name: f.name}));
const titleOf = x => x.title || '会话 ' + x.session.slice(0, 8);
const cancelled = () => Object.assign(new Error('已取消。'), {code: 'cancelled'});
const ask2 = async (message, detail, button) => { if (await window.showWarningMessage(plain(message), {modal: true, detail: plain(detail)}, button) !== button) throw cancelled(); };

// Match watch_setup.OURS so the preview only shows commands that the installer actually replaces.
const watchHook = /(?<![\p{L}\p{N}_.-])watch\.py['"]?\s+['"]?--home['"]?\s.+?\s['"]?hook['"]?(?:\s|$)/u;
function hookPreview(raw) {
  if (!raw?.trim()) return '';
  const hooks = Object.create(null);
  for (const [event, groups] of Object.entries(JSON.parse(raw).hooks || {})) {
    for (const group of groups) {
      const own = (group.hooks || []).filter(h => typeof h?.command === 'string' && (h.args == null ? watchHook.test(h.command)
        : Array.isArray(h.args) && h.args.every(x => typeof x === 'string') && /(?:^|[\\/])watch\.py$/.test(h.args.at(-4))
          && h.args.at(-3) === '--home' && h.args.at(-1) === 'hook'))
        .map(({type, command, args, timeout, shell}) => ({type, command, args, timeout, shell}));
      if (own.length) (hooks[event] ||= []).push({matcher: group.matcher, hooks: own});
    }
  }
  return Object.keys(hooks).length ? JSON.stringify({hooks}, null, 2) : '';
}

async function activate(context) {
  const me = crypto.randomUUID();
  const log = window.createOutputChannel(NAME, {log: true});
  const changes = new vscode.EventEmitter();
  const tasks = new Set();                  // steps started by this window
  const backoff = new Map();
  const told = new Set();                   // notifications this window has dealt with
  const bundled = await bundledTool();
  let at = null, view = null, trouble = null;
  let state = 'loading';                    // loading | missing | old | ready
  let panel, looking, dueAt = 0, watcher, nudge, stampSeen = 0, disposed = false, moved = false;

  // ------------------------------------------------ the command line part

  async function bundledTool() {
    for (const folder of [path.join(context.extensionPath, 'cli'), path.join(context.extensionPath, '..')]) {
      try { return {folder, version: /^VERSION = "([^"]+)"/m.exec(await fs.promises.readFile(path.join(folder, 'watch_core.py'), 'utf8'))[1]}; } catch { /* next */ }
    }
    return {folder: null, version: context.extension.packageJSON.version};
  }
  const prefix = () => workspace.getConfiguration('sessionWatch').get('prefix') || '~/.local';

  async function find() {
    at = await core.installation(prefix());
    state = !at ? 'missing' : !at.tool || core.newer(bundled.version, at.version) ? 'old' : 'ready';
  }
  function ask(op, args = {}, key) {
    if (state !== 'ready') return Promise.reject(new Error(state === 'missing' ? '请先安装命令行部分。' : '请先更新命令行部分。'));
    return core.call(at, op, args, key);
  }

  // One look at everything. The command line part decides what may start; only one window at a time gets that list.
  function look() {
    looking ||= (async () => {
      try {
        await find();
        if (state === 'ready') {
          await fs.promises.mkdir(at.home, {recursive: true, mode: 0o700});
          follow();
          const seen = await stamp();
          const next = await ask('poll', {me, label: workspace.name || '没有打开文件夹的窗口'});
          if (disposed) return;
          stampSeen = seen;                  // a change during the look, ours or not, leads to one more look
          view = next;
          if (!moved) await moveGateway();
          dueAt = Date.now() + pause() * 1000;
          start(view.ready);
          // The terminal may hold the polling lease but has no access to VS Code's SecretStorage.
          // The CLI atomically claims each assessment even across separate extension hosts.
          for (const x of view.sessions) {
            if (x.checkpoint?.pending && view.judge) void assessCheckpoint(x, view.judge);
          }
          tell();
        } else { view = null; dueAt = Date.now() + 300000; }
        trouble = null;
      } catch (e) {
        trouble = e.message;
        dueAt = Date.now() + 60000;
        log.error(e.message);
      }
    })().finally(() => { looking = undefined; if (!disposed) publish(); });
    return looking;
  }
  const fresh = async () => { await looking; await look(); };

  function pause() {
    const waits = view.sessions.flatMap(x => x.goals.filter(g => g.monitor).map(g => g.gate.code));
    let s = 300;
    if (view.sessions.some(x => x.presence === 'busy')) s = 120;
    if (waits.some(c => c === 'close' || c === 'idle-unknown')) s = 60;
    if (tasks.size || view.sessions.some(x => x.runs.some(r => RUNNING.includes(r.status)))) s = 30;
    return Math.max(5, view.next_due ? Math.min(s, view.next_due - view.now + 1) : s);
  }

  // Hooks and other windows write to the state database; its file time says when another look is worthwhile.
  const stamp = () => fs.promises.stat(path.join(at.home, 'watch.db')).then(x => x.mtimeMs, () => 0);
  function follow() {
    if (watcher?.folder === at.home) return;
    watcher?.close();
    try {
      watcher = fs.watch(at.home, (event, name) => {
        if (name === 'watch.db') nudge ||= setTimeout(async () => { nudge = undefined; if (!disposed && await stamp() !== stampSeen) await fresh(); }, 700);
      });
      watcher.folder = at.home;
      watcher.on('error', () => { watcher?.close(); watcher = undefined; });
    } catch { watcher = undefined; }          // the timer below still looks every few minutes
  }

  async function assessCheckpoint(x, config) {
    const id = x.incident.id, task = 'checkpoint:' + id;
    if (tasks.has(task)) return;
    tasks.add(task);
    try {
      const key = await credential(config);
      if (!key || disposed) return;
      if (await ask('assess-checkpoint', {session: x.session, incident: id, config}, key)) void fresh();
    } catch (e) { log.warn('阶段总结预检失败，已暂停续跑。'); }
    finally { tasks.delete(task); }
  }

  let declined = false, asking;
  function start(items) {
    if (!items.length) return;
    if (context.globalState.get('consent') !== 1) {
      if (!declined && !asking) void consent().then(fresh, e => {
        declined = true;
        if (e.code !== 'cancelled') log.error(e.message);
      });
      return;
    }
    for (const item of items) {
      const k = JSON.stringify(item);
      const previous = view.sessions.find(x => x.session === item.session)?.runs[0]?.id;
      const prior = backoff.get(k);
      if (tasks.has(k) || (prior && prior.until > Date.now() && prior.previous === previous)) continue;
      backoff.delete(k);
      tasks.add(k);
      const goal = view.sessions.find(x => x.session === item.session)?.goals.find(g => g.id === item.goal);
      const config = goal?.judge && view.judge;
      const done = () => {
        if (!tasks.delete(k) || disposed) return;
        // A refusal or failed spawn can leave the same step ready. Avoid an
        // exit -> poll -> spawn loop even when the CLI could not write a record.
        backoff.set(k, {previous, until: Date.now() + 60000});
        void fresh();
      };
      log.info(`${item.action} ${item.session.slice(0, 8)} ${item.goal || ''}`);
      (async () => core.dispatch(at, item, config ? await credential(config) : undefined, done, config))().catch(e => { log.error(e.message); done(); });
    }
  }

  // ------------------------------------------------ telling the user

  const here = x => folders().some(f => f.root === (x.cwd || x.root));

  // Every window sees every session. The one with the project open speaks first; the state directory makes sure only one does.
  async function claim(key, x) {
    if (told.has(key)) return false;
    told.add(key);
    await pauseFor(here(x) ? 0 : window.state.focused ? 3000 : 9000);
    return !disposed && ask('ack', {key}).catch(() => { told.delete(key); return false; });
  }

  function tell() {
    for (const x of view.sessions) for (const r of x.runs) {
      if (!r.ack && !RUNNING.includes(r.status) && !(r.status === 'stopped' && (r.stop || r.reason === 'disabled')) && view.now - (r.ended || r.ts) < 86400) void tellRun(x, r).catch(e => log.error(e.message));
    }
    for (const a of view.attention) if (a.key) void tellReset(a).catch(e => log.error(e.message));
  }
  async function tellRun(x, r) {
    if (!await claim(r.id, x)) return;
    const g = x.goals.find(y => y.id === r.goal);
    const open = view.attention.some(a => a.code === 'unfinished' && a.action === r.id);
    const message = `${titleOf(x)}${g ? ` ·「${g.title || g.id}」` : ''}：${text.runText(r)}${open ? '，目标还没有完成' : ''}`;
    const good = (r.status === 'recovered' && !r.denied?.length && !open) || r.verdict === 'complete' || ['handoff_ready', 'queued_unverified'].includes(r.status);
    const buttons = r.action === 'resume' ? {'在 Claude Code 中打开': () => openClaude(r.child || x.session)}
      : r.status === 'reviewed' ? {'查看意见': () => openReport(r.id), ...(r.verdict === 'complete' ? {} : {'带回 Claude 修改': () => rework(r.id)})}
      : ['handoff_ready', 'queued_unverified'].includes(r.status) ? (r.backend === 'dot' ? {'打开审阅包': () => openPacket(r.id)} : {'在 Codex 中打开': () => openCodex(r.id)})
      : {'查看': () => open('home', x.session)};
    await offer(good ? 'info' : 'warn', message, buttons);
  }
  async function tellReset(a) {
    const x = view.sessions.find(y => y.session === a.session);
    if (!x || !await claim(a.key, x)) return;
    const [message, buttons] = text.attention(a, x, view.now);
    const go = buttons.find(b => b[1] === 'claude');
    await offer(a.code === 'continue' ? 'info' : 'warn', `${titleOf(x)}：${message}`, {...(go ? {[go[0]]: () => openClaude(x.session, go[2].prompt)} : {}), '查看': () => open('home', x.session)});
  }
  async function offer(kind, message, buttons) {
    const pick = await (kind === 'info' ? window.showInformationMessage : window.showWarningMessage)(plain(message), ...Object.keys(buttons));
    if (pick) await guard(buttons[pick]);
  }
  async function guard(fn) {
    try { return await fn(); } catch (e) { if (e.code !== 'cancelled') window.showErrorMessage(plain(NAME + "：" + messageOf(e))); }
  }

  // ------------------------------------------------ handing over to the official apps

  async function openClaude(session, prompt = '') {
    const x = view?.sessions.find(y => y.session === session);
    if (!x || !core.validId(session)) throw new core.Refusal('untracked');
    const cwd = x.cwd || x.root;
    checkSession(x);
    if (prompt) await env.clipboard.writeText(prompt);
    const copied = prompt ? '要发送的内容已复制，粘贴后发送即可。' : '';
    if (['busy', 'idle'].includes(x.presence) && x.client && !/vscode/.test(x.client)) {
      window.showInformationMessage(plain(`「${titleOf(x)}」还在${x.client === 'cli' ? '终端' : '另一个应用'}里开着，请到那里继续。${copied}`));
      return;
    }
    if (!here(x)) {
      await ask2('先打开这个会话的项目文件夹', `${cwd}\n\nClaude Code 只能在会话所属的文件夹里打开它。${copied}`, '在新窗口打开项目');
      await commands.executeCommand('vscode.openFolder', Uri.file(cwd), {forceNewWindow: true});
      return;
    }
    if (!vscode.extensions.getExtension(CLAUDE)) throw new Error(`这个窗口没有安装 Claude Code 扩展。可以在终端里运行 claude --resume ${x.session}。${copied}`);
    // A string keeps the exact encoding; a Uri object would be re-encoded and lose & and # in the text.
    await env.openExternal(core.claudeLink(env.uriScheme, x.session, prompt));
    if (prompt) window.setStatusBarMessage('$(check) 内容已填入输入框并复制，确认后再发送', 8000);
  }
  async function openCodex(action) {
    const {link} = await ask('review', {action});
    if (!link.startsWith('codex://')) throw new Error('链接无效。');
    await env.openExternal(link);
  }
  async function openReport(action) {
    const r = await ask('review', {action});
    if (r.report) await commands.executeCommand('markdown.showPreview', Uri.file(r.report));
    else await window.showTextDocument(Uri.file(r.log || path.join(r.packet, 'request.json')), {preview: true});
  }
  async function openPacket(action) { await commands.executeCommand('revealFileInOS', Uri.file(path.join((await ask('review', {action})).packet, 'REVIEW.md'))); }
  async function rework(action) {
    const r = await ask('review', {action});
    const x = view.sessions.find(y => y.session === r.session), g = x?.goals.find(y => y.id === r.goal);
    if (!r.verdict || !g) throw new Error('这次审阅没有可用的意见。');
    await openClaude(x.session, core.reworkPrompt(g, r));
  }

  // ------------------------------------------------ gateway

  async function credential(g) {
    try {
      const entry = JSON.parse(await context.secrets.get(core.secretName));
      return entry.scope === core.scope(g) ? entry.key : undefined;
    } catch { return undefined; }
  }
  // 0.4 kept the gateway address in this extension's settings. It now lives in the state directory, where the terminal can use it too.
  async function moveGateway() {
    moved = true;
    if (view.judge || context.globalState.get('gatewayMoved')) return;
    let old = context.globalState.get('gateway');
    if (!old) { try { old = JSON.parse(await fs.promises.readFile(path.join(at.home, 'vscode-defaults.json'), 'utf8')); } catch { /* none */ } }
    try { if (old) view.judge = await ask('judge-save', {config: core.upgraded(old)}); } catch (e) { log.warn('gateway settings were not taken over: ' + e.message); }
    await context.globalState.update('gatewayMoved', true);
  }
  async function gatewayState() {
    const g = view?.judge || null;
    return {config: g || core.defaults, saved: !!g, stored: !!await context.secrets.get(core.secretName), key: !!(g && await credential(g)), tested: !!g && context.globalState.get('gatewayTested') === gatewayId(g)};
  }
  async function enterKey(g) {
    const key = await window.showInputBox({title: `${NAME} · 网关密钥`, prompt: `只会发送到 ${core.endpoint(g)}。请使用网关自己的密钥，不要填 Claude 或 Codex 的登录凭据。`, password: true, ignoreFocusOut: true,
      validateInput: v => /^[!-~]{1,2048}$/.test(v) ? null : '密钥不能为空，也不能包含空格。'});
    if (!key) throw cancelled();
    await context.globalState.update('gatewayTested', undefined);
    await context.secrets.store(core.secretName, JSON.stringify({scope: core.scope(g), key}));
    return key;
  }

  // ------------------------------------------------ what the page may ask for

  // Paths in page messages must come from this window, the local project list or a native picker.
  const selected = new Set(), offered = new Set();        // `offered`: folders of listed sessions, only good for their hooks
  const rooted = new Set(['picked', 'sessions', 'goals', 'goal-save', 'goal-delete', 'goal-check', 'enroll', 'project-add', 'project-drop', 'hooks-plan', 'hooks-apply']);
  function checkRoot(root, allowMissing = false, hooks = false) {
    const known = selected.has(root) || folders().some(f => f.root === root) || view?.projects.some(p => p.root === root
      || hooks && p.folders?.some(f => f.root === root)) || hooks && offered.has(root);
    if (!known || typeof root !== 'string' || !path.isAbsolute(root)) throw new Error('请先在本窗口选择这个项目文件夹。');
    if (!allowMissing) checkFolder(root);
  }
  function checkFolder(root) {
    if (canonical(root) !== core.fold(root) || !fs.statSync(root).isDirectory()) throw new Error('项目路径已变化，请重新选择。');
  }
  function checkSession(x) {
    checkRoot(x.root, true);
    checkFolder(x.cwd || x.root);
  }
  function localPath(uri) {
    if (uri.scheme !== 'file') throw new Error('请选择本机的文件或文件夹。');
    return canonical(uri.fsPath);
  }

  // The page must present a preview from this host for the exact operation, destination and contents.
  const previewKey = crypto.randomBytes(32);
  const previewId = (root, remove, plan) => crypto.createHmac('sha256', previewKey)
    .update(JSON.stringify([root, !!remove, plan.file, plan.expect, plan.after])).digest('hex');

  function consent() {
    if (context.globalState.get('consent') === 1) return Promise.resolve();
    return asking ||= requestConsent().finally(() => { asking = undefined; });
  }
  async function requestConsent() {
    await ask2('开启自动步骤前请确认', '• 额度恢复后，会用你已登录的官方 Claude Code 在后台继续「自动续跑」的会话；目标完成后，会用官方 Codex 做一次只读审阅。\n'
      + '• 两边都会消耗你自己的订阅额度，次数有上限，可以在「设置与诊断」里调整。\n• 只在 VS Code 开着、电脑没有休眠时运行。\n• 随时可以用「全部暂停」停下所有自动步骤。', '明白，开启');
    await context.globalState.update('consent', 1);
  }

  const quiet = new Set(['sessions', 'history', 'goals', 'goal-save', 'goal-delete', 'goal-check', 'hooks-plan', 'picked', 'doctor', 'review', 'purge', 'limits']);    // nothing on the overview changes
  const pass = new Set([...quiet, 'enroll', 'configure', 'rules', 'monitor', 'pause-all', 'unblock', 'disable', 'forget', 'confirm', 'accept', 'retry', 'closed', 'arm', 'job', 'stop', 'project-add', 'project-drop', 'hooks-apply', 'usage']);
  const before = {
    configure: a => a.options?.mode === 'managed' && view.sessions.some(x => x.session === a.session && x.goals.some(g => g.monitor)) && consent(),
    monitor: a => a.on && consent(),
    enroll: a => a.rules?.monitor && consent(),
    async retry(a) {
      if (a.allow_flagged) await ask2('仍然送审？', '审阅材料里有像密钥的内容，它会随材料发送给 Codex。请先确认那只是示例或已经失效。', '仍然送审');
      await consent();   // retry also turns monitoring back on
    },
    async limits({changes}) {
      if (changes?.broad_read === 1 && process.platform === 'win32') throw new Error('Windows 上不能扩大读取范围：Codex 在那里的只读命令仍然能删除文件。');
      if (changes?.paid_usage === 1) await ask2('允许自动续跑使用付费额度？', '套餐额度用完后，后台任务可能产生额外费用。', '允许付费额度');
      if (changes?.broad_read === 1) await ask2('放宽审阅读取范围？', '无法隔离审阅包时，Codex 也可能读取包以外的文件。', '允许扩大读取范围');
    },
    disable: a => !a.goal && ask2('停止跟踪这个会话？', '自动步骤会停止，已有记录保留。会话本身不受影响，之后可以重新添加。', '停止跟踪'),
    forget: () => ask2('删除这个会话的记录？', '会删除跟踪记录、审阅包和审阅意见，不能恢复。Claude Code 里的会话和项目文件不受影响。', '删除记录'),
    purge({days}) {
      if (!Number.isSafeInteger(days) || days < 1) throw new Error('请填写有效的保留天数。');
      return ask2(`删除 ${days} 天前的审阅材料？`, '会删除旧的审阅包、审阅意见和运行日志，不能恢复。每次审阅的结论仍会保留。', '删除');
    },
  };
  async function op(name, args) {
    if (!pass.has(name)) throw new Error('不支持的操作。');
    if (state !== 'ready') return ask(name, args);
    if (rooted.has(name)) checkRoot(args.root, name === 'project-drop', /^hooks-/.test(name));
    if (name === 'unblock') backoff.clear();
    if (['enroll', 'configure'].includes(name) && args.options?.when_open === 'idle') {
      await ask2('允许空闲时续写原会话？', '额度恢复后会优先尝试原进程，必要时另起官方 CLI 向同一会话写入。续跑期间请勿在原窗口发消息，同时写入可能丢失消息。检测到冲突时会尝试停止后台续跑，但无法保证没有重叠。结束后请重新打开原会话。', '允许续写');
    }
    if (name === 'rules' && Object.hasOwn(args.changes || {}, 'monitor')) throw new Error('请通过监控开关开启或暂停自动步骤。');
    if (name === 'hooks-plan' || name === 'hooks-apply') {
      const {root, remove = false} = args;
      if (typeof remove !== 'boolean') throw new Error('请重新查看 Hook 改动。');
      const plan = await ask('hooks-plan', {root, remove});
      const expect = previewId(root, remove, plan);
      if (name === 'hooks-plan') return {...plan, expect, before: hookPreview(plan.before), after: hookPreview(plan.after)};
      if (args.expect !== expect) throw new core.Refusal('settings-changed');
      if (!core.inside(plan.file, root)) await ask2('将修改项目目录以外的设置', plan.file, '确认修改');
      return ask('hooks-apply', {root, remove, expect: plan.expect});
    }
    await before[name]?.(args);
    const value = await ask(name, args);
    if (name === 'sessions') for (const x of value?.sessions || []) if (x.hooks) offered.add(x.hooks.root);
    return value;
  }

  const calls = {
    ready: () => publish(),
    'page-error': ({message}) => log.error('page: ' + String(message).slice(0, 1000)),
    look: () => fresh(),
    async batch({items}) {                    // several changes, one look at the end; says which ones failed
      if (!Array.isArray(items)) throw new Error('批量操作格式无效。');
      const failed = [];
      for (const [i, x] of items.entries()) {
        try {
          if (!['monitor', 'enroll', 'configure'].includes(x?.op)) throw new Error('不支持的批量操作。');
          await op(x.op, x.args);
        } catch (e) { if (e.code === 'cancelled') throw e; failed.push({i, message: messageOf(e)}); }
      }
      await fresh();
      return failed;
    },
    async 'pick-folder'() {
      const source = panel;
      const hit = await window.showOpenDialog({canSelectFiles: false, canSelectFolders: true, openLabel: '选择项目'});
      if (!hit || panel !== source) throw cancelled();
      const root = localPath(hit[0]);
      selected.add(root);
      return root;
    },
    async 'pick-files'({root, many}) {
      checkRoot(root);
      const hits = await window.showOpenDialog({defaultUri: Uri.file(root), canSelectMany: !!many, openLabel: '选择文件'});
      if (!hits) throw cancelled();
      return hits.map(u => {
        const file = localPath(u);
        if (!core.inside(file, root)) throw new Error('只能选择项目文件夹里的文件。');
        return path.relative(root, file).split(path.sep).join('/');
      });
    },
    async 'goal-import'({root}) {
      checkRoot(root);
      const hit = await window.showOpenDialog({defaultUri: Uri.file(root), filters: {'目标文件': ['json']}, openLabel: '导入目标'});
      if (!hit) throw cancelled();
      if (hit[0].scheme !== 'file') throw new Error('请选择本机的目标文件。');
      return ask('goal-load', {file: hit[0].fsPath});
    },
    async 'pick-code'() {
      const code = crypto.randomUUID();
      await env.clipboard.writeText('WATCH_PICK ' + code);
      return code;
    },
    async terminal({session, prompt}) {
      const x = view.sessions.find(y => y.session === session);
      if (!x || !text.unstarted(x)) throw new Error('这个会话已经开始过了，请从 Claude Code 里打开它。');
      checkSession(x);
      const args = core.argv(at, 'run-owned', session, '--new', ...(prompt ? ['--prompt', prompt] : []));
      window.createTerminal({name: 'Claude · ' + titleOf(x), cwd: x.cwd || x.root, shellPath: at.python, shellArgs: args, iconPath: new ThemeIcon('eye')}).show();
    },
    claude: ({session, prompt}) => openClaude(session, prompt),
    codex: ({action}) => openCodex(action),
    report: ({action}) => openReport(action),
    packet: ({action}) => openPacket(action),
    rework: ({action}) => rework(action),
    copy: ({value}) => env.clipboard.writeText(String(value).slice(0, 20000)),
    async 'open-file'({root, file, session}) {
      if (session) {
        const x = view.sessions.find(y => y.session === session && y.root === root);
        if (!x) throw new core.Refusal('untracked');
        checkSession(x);
        root = x.cwd || root;
      } else checkRoot(root);
      if (typeof file !== 'string' || path.isAbsolute(file) || file.split(/[\\/]/).includes('..')) throw new Error('只能打开项目里的文件。');
      const full = canonical(path.resolve(root, file));
      if (!core.inside(full, root) || !fs.statSync(full).isFile()) throw new Error('只能打开项目里的文件。');
      await window.showTextDocument(Uri.file(full), {preview: true, viewColumn: vscode.ViewColumn.Beside});
    },
    'open-folder': ({root}) => {
      checkRoot(root);
      return commands.executeCommand('vscode.openFolder', Uri.file(root), {forceNewWindow: true});
    },
    async install() {
      if (!bundled.folder) throw new Error('扩展包里缺少命令行部分，请重新安装扩展。');
      const x = await core.install(bundled.folder, prefix(), at);
      log.info(`command line part ${x.version} installed`);
      await fresh();
      return x;
    },
    log: () => log.show(),
    async 'gateway-save'({config}) {
      await ask('judge-save', {config: core.settings(config)});
      await fresh();
    },
    async 'gateway-test'({config, renew}) {
      const g = core.settings(config);
      const key = !renew && await credential(g) || await enterKey(g);
      await ask('judge-save', {config: g});
      const {label} = await ask('judge-check', {config: g}, key);
      await context.globalState.update('gatewayTested', label === 'COMPLETE' ? gatewayId(g) : undefined);
      await fresh();
      if (label !== 'COMPLETE') throw new Error(`网关连得上，但样例判断成了 ${label}。请换一个模型再试。`);
    },
    async 'gateway-forget'() {
      await ask2('清除保存的网关密钥？', '开启了预检的目标会停在送审之前，直到重新填写密钥。', '清除密钥');
      await context.secrets.delete(core.secretName);
      await fresh();
    },
  };

  async function handle(message, source) {
    const {call, args = {}, seq} = message || {};
    if (panel !== source || typeof call !== 'string' || typeof seq !== 'number' || !args || typeof args !== 'object') return;
    let answer;
    try {
      let value;
      if (Object.hasOwn(calls, call)) value = await calls[call](args);
      else {
        value = await op(call, args);
        if (!quiet.has(call)) await fresh();
      }
      answer = {ok: true, value};
    } catch (e) { answer = {ok: false, code: e.code || 'error', message: messageOf(e), detail: e.detail}; }
    if (panel === source) source.webview.postMessage({reply: seq, ...answer});
  }

  // ------------------------------------------------ page, sidebar and status bar

  async function publish() {
    const mine = view?.attention || [];
    const on = view ? view.sessions.reduce((n, x) => n + x.goals.filter(g => g.monitor).length, 0) : 0;
    commands.executeCommand('setContext', 'sessionWatch.state', state);
    changes.fire();
    tree.badge = mine.length ? {value: mine.length, tooltip: `${mine.length} 项需要你处理`} : undefined;
    if (state === 'ready' && !view?.sessions.length && !trouble) bar.hide();
    else {
      const busy = view?.sessions.some(x => x.runs.some(r => RUNNING.includes(r.status)));
      bar.text = state === 'loading' ? '$(eye) …' : state !== 'ready' ? `$(eye) ${state === 'missing' ? '待安装' : '待更新'}` : trouble ? '$(eye) 读不到状态'
        : `$(${busy ? 'sync~spin' : on ? 'eye' : 'eye-closed'}) 监控 ${on}${mine.length ? ` · 待处理 ${mine.length}` : ''}`;
      bar.tooltip = trouble || usageLine() || NAME;
      bar.backgroundColor = mine.length || trouble ? new ThemeColor('statusBarItem.warningBackground') : undefined;
      bar.show();
    }
    panel?.webview.postMessage({push: 'state', value: {windows: process.platform === 'win32', state, trouble, view, folders: folders(), gateway: await gatewayState(), userHome: core.home, bundled: bundled.version, installed: at && {version: at.version, home: at.home}, prefix: prefix(), stateHome: core.stateHome()}});
  }
  function usageLine() {
    const w = view?.usage.windows;
    return w && NAME + '\n' + Object.entries(w).map(([k, x]) => `${text.windowName(k)} ${x.used}%${x.resets_at ? `，${text.clock(x.resets_at)} 重置` : ''}`).join('\n') + `\n${text.clock(view.usage.at)} 读取`;
  }

  const bar = window.createStatusBarItem('sessionWatch.status', vscode.StatusBarAlignment.Right, 90);
  bar.name = NAME;
  bar.command = 'sessionWatch.open';
  const TONE = {ok: ['pass', 'testing.iconPassed'], run: ['sync', 'charts.blue'], wait: ['clock', undefined], you: ['bell-dot', 'charts.orange'], off: ['circle-slash', 'disabledForeground']};
  const icon = tone => new ThemeIcon(TONE[tone][0], TONE[tone][1] && new ThemeColor(TONE[tone][1]));
  const RANK = ['you', 'run', 'wait', 'off', 'ok'];
  const tree = window.createTreeView('sessionWatch.sessions', {showCollapseAll: true, treeDataProvider: {
    onDidChangeTreeData: changes.event,
    getChildren(node) {
      if (!view) return [];
      if (!node) return view.projects.filter(p => view.sessions.some(x => x.root === p.root)).map(p => ({kind: 'project', p}));
      if (node.kind === 'project') return view.sessions.filter(x => x.root === node.p.root).map(x => ({kind: 'session', x}));
      return node.kind === 'session' ? node.x.goals.map(g => ({kind: 'goal', x: node.x, g})) : [];
    },
    getTreeItem({kind, p, x, g}) {
      if (kind === 'project') {
        const n = view.attention.filter(a => (a.project || a.root) === p.root || view.sessions.some(y => y.session === a.session && y.root === p.root)).length;
        return Object.assign(new TreeItem(p.name, Fold.Expanded), {id: p.root, description: n ? `${n} 项待处理` : '', tooltip: p.root, iconPath: new ThemeIcon('folder'), contextValue: 'project'});
      }
      const command = {command: 'sessionWatch.open', title: '查看', arguments: [x.session]};
      if (kind === 'session') {
        const tones = x.goals.map(y => text.goalTone(y, x)), hot = view.attention.some(a => a.session === x.session);
        const about = text.limitText(x, view.now) || text.stateText(x);
        return Object.assign(new TreeItem(titleOf(x), x.goals.length ? Fold.Expanded : Fold.None), {id: x.session, description: about, tooltip: `${titleOf(x)}\n${x.session}\n${text.MODE[x.mode]} · ${about}`,
          iconPath: icon(hot ? 'you' : RANK.find(t => tones.includes(t)) || 'off'), contextValue: 'session', command});
      }
      const say = text.goalText(g, x, view.now);
      return Object.assign(new TreeItem(g.title || g.id), {id: x.session + g.id, description: say, tooltip: `${g.goal}\n\n${say}`, iconPath: icon(text.goalTone(g, x)),
        contextValue: g.finished || !g.enabled ? 'goal-done' : g.monitor ? 'goal-on' : 'goal-off', command});
    },
  }});

  async function open(tab = 'home', session) {
    const show = () => panel?.webview.postMessage({push: 'show', value: {tab, session}});
    if (panel) { panel.reveal(); show(); return; }
    const media = Uri.joinPath(context.extensionUri, 'media');
    const page = panel = window.createWebviewPanel('sessionWatch.dashboard', NAME, vscode.ViewColumn.Active, {enableScripts: true, retainContextWhenHidden: true, localResourceRoots: [media]});
    page.iconPath = Uri.joinPath(media, 'watch.svg');
    page.onDidDispose(() => { if (panel === page) { panel = undefined; selected.clear(); offered.clear(); } });
    page.webview.onDidReceiveMessage(async m => { await handle(m, page); if (panel === page && m?.call === 'ready') show(); });
    page.onDidChangeViewState(e => { if (e.webviewPanel.visible) void look(); });
    const link = file => page.webview.asWebviewUri(Uri.joinPath(media, file)).toString();
    page.webview.html = (await fs.promises.readFile(Uri.joinPath(media, 'index.html').fsPath, 'utf8')).replaceAll('{{nonce}}', crypto.randomBytes(18).toString('base64'))
      .replaceAll('{{source}}', page.webview.cspSource).replace('{{css}}', link('app.css')).replace('{{text}}', link('text.js')).replace('{{js}}', link('app.js'));
  }

  const register = (name, fn) => context.subscriptions.push(commands.registerCommand('sessionWatch.' + name, arg => guard(() => fn(arg))));
  const change = on => async ({x, g}) => { await op('monitor', {session: x.session, goal: g.id, on}); await fresh(); };
  register('open', id => open('home', core.validId(id) ? id : undefined));
  register('setup', node => open('add', node?.p?.root));
  register('gateway', () => open('settings'));
  register('checkpointCheck', async () => {
    await fresh();
    const config = view?.judge, key = config && await credential(config);
    if (!key) throw new Error('没有可用于当前网关的已保存密钥，请检查网关设置。');
    const thresholds = [...new Set(view.sessions.filter(x => x.enabled && x.goals.some(g => g.monitor))
      .map(x => x.checkpoint_score).filter(Boolean))];
    const {score} = await ask('checkpoint-check', {config}, key);
    const result = thresholds.map(n => '阈值 ' + n + (score >= n ? ' 已通过' : ' 未通过')).join('，');
    window.showInformationMessage('阶段总结虚构样例 · ' + (score ? 'STOP ' + score : 'HOLD') +
      (result ? ' · ' + result : '') + '。未触发续跑。');
  });
  register('refresh', fresh);
  register('install', async () => { await calls.install(); window.showInformationMessage(`${NAME}：命令行部分 ${at.version} 已就绪。`); });
  register('pauseAll', async () => { const {paused} = await op('pause-all', {}); await fresh(); window.showInformationMessage(paused ? `已暂停 ${paused} 个目标的自动步骤。正在运行的步骤会继续完成，可以在管理页停止。` : '没有开启的自动步骤。'); });
  register('monitorOn', change(true));
  register('monitorOff', change(false));
  register('openClaude', ({x}) => openClaude(x.session));

  const timer = setInterval(() => { if (Date.now() >= dueAt) void look(); }, 10000);     // wall-clock time, so waking from sleep is noticed
  context.subscriptions.push(log, changes, tree, bar, workspace.onDidChangeWorkspaceFolders(() => publish()), window.onDidChangeWindowState(e => { if (e.focused && Date.now() >= dueAt) void look(); }),
    workspace.onDidChangeConfiguration(e => { if (e.affectsConfiguration('sessionWatch')) void fresh(); }), context.secrets.onDidChange(() => publish()),
    {dispose() { disposed = true; clearInterval(timer); clearTimeout(nudge); watcher?.close(); panel?.dispose(); }});
  leave = () => state === 'ready' && ask('leave', {me}).catch(() => {});
  void look();
  return {me, look: fresh, ask, calls, state: () => ({state, view, trouble, at})};
}

let leave = () => {};
module.exports = {activate, deactivate: () => leave()};
