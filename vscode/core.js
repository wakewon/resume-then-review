'use strict';
// Everything that needs no VS Code: finding and calling the command line part, gateway settings, links.
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const {execFile, spawn} = require('node:child_process');
const text = require('./media/text');

const home = os.homedir();
const win = process.platform === 'win32';
const secretName = 'session-watch.gateway.credential';
const defaults = {provider: 'anthropic', base: '', auth: 'bearer', model: 'claude-haiku-5-5', max_tokens: 1024};
const stateHome = () => path.join(process.env.XDG_STATE_HOME || path.join(home, '.local/state'), 'session-watch');       // as in install.py
const validId = s => typeof s === 'string' && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(s);
const fold = p => win ? path.normalize(p).replace(/^[a-z]:/, drive => drive.toUpperCase()) : p;
const inside = (file, dir) => fold(file) === fold(dir) || fold(file).startsWith(fold(dir.endsWith(path.sep) ? dir : dir + path.sep));

class Refusal extends Error {
  constructor(code, detail = {}, raw = '') {
    super(text.problem(code, detail, raw));
    this.code = code;
    this.detail = detail;
  }
}

// ------------------------------------------------ the command line part

function newer(a, b) {
  const [x, y] = [a, b].map(v => String(v).split('.').map(Number));
  for (let i = 0; i < 3; i++) if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0);
  return false;
}

// What install.py left behind: {version, python, tool, home, starter}; {version: '0.4'} for the older single file; null if nothing is there.
async function installation(prefix) {
  const base = path.resolve(prefix.replace(/^~(?=$|[\\/])/, home));
  try {
    const x = JSON.parse(await fs.readFile(path.join(base, 'share/session-watch/install.json'), 'utf8'));
    if (['version', 'python', 'tool', 'home', 'starter'].every(k => typeof x[k] === 'string')) return x;
  } catch { /* not installed by install.py */ }
  try {
    await fs.access(path.join(base, 'bin/session-watch'));
    return {version: '0.4'};
  } catch { return null; }
}

function environment(parent, key, config) {
  const env = {...parent};
  for (const name of Object.keys(env)) if (/^(WATCH_|ANTHROPIC_|OPENAI_|CLAUDE_CODE_(OAUTH_TOKEN|USE_)|PYTHON|ELECTRON_RUN_AS_NODE$)/i.test(name)) delete env[name];
  if (!win) env.PATH = [...new Set([...(env.PATH || '/usr/bin:/bin').split(':'), path.join(home, '.local/bin'), '/opt/homebrew/bin', '/usr/local/bin'])].join(':');
  if (key) env.WATCH_GATEWAY_API_KEY = key;
  if (key && config) env.WATCH_GATEWAY_CONFIG = JSON.stringify(config);
  return env;
}

// VS Code speaks UTF-8 over pipes even when Windows uses a legacy console code page.
const pythonFlags = ['-E', '-s', '-X', 'utf8'];
const argv = (at, ...args) => [...pythonFlags, at.tool, '--home', at.home, ...args];

// One request to the command line part. Arguments travel on stdin, never on the command line; no shell is involved.
function call(at, op, args = {}, key) {
  return new Promise((resolve, reject) => {
    const child = execFile(at.python, argv(at, 'rpc'), {cwd: home, env: environment(process.env, key), timeout: 90000, maxBuffer: 32 * 1024 * 1024, windowsHide: true}, (err, out) => {
      let x;
      try { x = JSON.parse(out); } catch { return reject(new Refusal(err?.code === 'ENOENT' ? 'no-python' : 'no-answer')); }
      if (x.ok) resolve(x.value); else reject(new Refusal(x.code, x.detail, x.text));
    });
    child.stdin.on('error', () => {});
    child.stdin.end(JSON.stringify({op, args}));
  });
}
Object.assign(text.PROBLEM, {'no-python': '找不到安装时使用的 Python，请重新安装命令行部分。', 'no-answer': '命令行程序未正常响应。若重试后仍失败，请重新安装命令行程序。'});

// A step may run for hours, so it is its own process and survives a window reload. Its result is in the state directory.
// Windows ends every child that is not detached together with the extension host, but not what that child has started.
function dispatch(at, item, key, done, config) {
  // The CLI will reject the key if another window changed the saved gateway in the meantime.
  if (key && !config) throw new Error('网关配置已变化，请刷新后重试。');
  const child = spawn(at.python, argv(at, 'dispatch', item.session, '--action', item.action, ...(item.goal ? ['--goal', item.goal] : [])),
    {cwd: home, env: environment(process.env, key, config), detached: true, stdio: 'ignore', windowsHide: true});
  child.once('error', done);
  child.once('exit', done);
  child.unref();
}

// Full paths only: for a bare name Windows looks in the current folder first, and that can be a project.
const onPath = name => (process.env.PATH || '').split(path.delimiter).map(d => path.join(d.replace(/^"(.*)"$/, '$1'), name)).filter(f => path.isAbsolute(f));

async function pythons(old) {
  const names = [];
  if (old?.python) names.push(old.python);
  if (!win) {
    try { names.push(/exec (\S*python[\w.]*)/.exec(await fs.readFile(path.join(home, '.local/bin/session-watch'), 'utf8'))?.[1]); } catch { /* no older starter */ }
    const dirs = environment(process.env).PATH.split(':');
    for (const name of ['python3', 'python3.15', 'python3.14', 'python3.13', 'python3.12', 'python3.11', 'python3.10']) for (const dir of dirs) names.push(path.join(dir, name));
  } else names.push(...onPath('py.exe'), ...onPath('python.exe'));      // the launcher knows real installations; other programs put their own Python on PATH
  // On a Mac without developer tools /usr/bin/python3 only opens an installer dialog.
  return [...new Set(names.filter(n => n && !(process.platform === 'darwin' && n.startsWith('/usr/bin/'))))];
}

async function findPython(old) {
  for (const name of await pythons(old)) {
    if (path.isAbsolute(name)) { try { await fs.access(name); } catch { continue; } }
    const found = await new Promise(resolve => execFile(name, [...(win && path.basename(name) === 'py.exe' ? ['-3'] : []), ...pythonFlags, '-c', 'import sys;print(sys.executable if sys.version_info>=(3,10) and sys.prefix==sys.base_prefix else "")'],
      {timeout: 10000, windowsHide: true}, (err, out) => resolve(err ? '' : out.trim())));
    if (found) return found;
  }
  throw new Refusal('python-missing');
}
text.PROBLEM['python-missing'] = '未检测到可用的 Python，请安装 Python 3.10 或更高版本后重试。';

function installResult(out) {
  for (const line of out.trim().split(/\r?\n/).reverse()) {
    try {
      const data = JSON.parse(line);
      if (['version', 'python', 'tool', 'home', 'starter'].every(k => typeof data?.[k] === 'string')) return data;
    } catch { /* a diagnostic line */ }
  }
  throw new Error('安装程序没有返回完整的安装信息，请查看日志。');
}

async function install(folder, prefix, old) {
  const python = await findPython(old);
  return new Promise((resolve, reject) => execFile(python, [...pythonFlags, path.join(folder, 'install.py'), '--prefix', prefix.replace(/^~(?=$|[\\/])/, home)],
    {cwd: home, env: environment(process.env), timeout: 120000, windowsHide: true}, (err, out, stderr) => {
      if (err) return reject(new Error('安装没有完成：' + (stderr.trim().split('\n').pop() || err.message).replace(/^install: /, '').slice(0, 300)));
      try { resolve(installResult(out)); } catch (e) { reject(e); }
    }));
}

// ------------------------------------------------ gateway

function settings(g) {
  const {provider, auth} = g;
  const model = String(g.model || '').trim();
  const limit = Number(g.max_tokens);
  if (!['anthropic', 'openai'].includes(provider) || !['bearer', 'x-api-key', 'api-key', 'x-goog-api-key'].includes(auth)) throw new Error('请选择支持的网关协议和认证方式。');
  const raw = String(g.base || '').trim();
  let url;
  try { url = new URL(raw); } catch { throw new Error('请填写纯 HTTPS 地址，去掉 Markdown 链接格式。'); }
  if (!/^https:\/\/[^/]/i.test(raw) || url.protocol !== 'https:' || !url.hostname || /[\s\\?#@]/.test(raw) || url.username || url.password || /\/(messages|chat\/completions)\/?$/.test(url.pathname)) {
    throw new Error('请输入 HTTPS 基础地址，不含凭据、参数或完整接口路径。');
  }
  if (!/^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,199}$/.test(model)) throw new Error('请核对模型 ID。');
  if (!Number.isInteger(limit) || limit < 16 || limit > 4096) throw new Error('输出上限应为 16 到 4096 的整数。');
  return {provider, base: url.href.replace(/\/+$/, ''), auth, model, max_tokens: limit};
}
const endpoint = g => g.base + (g.base.endsWith('/v1') ? '' : '/v1') + (g.provider === 'anthropic' ? '/messages' : '/chat/completions');
// A stored key belongs to one protocol, address and kind of authentication. 0.4 wrote the same form.
const scope = g => JSON.stringify([g.provider, endpoint(g), g.auth]);
const upgraded = old => settings({...old, max_tokens: old.max_tokens ?? old.limit});

// ------------------------------------------------ handing over to the official apps

const claudeLink = (scheme, session, prompt) => `${scheme}://anthropic.claude-code/open?` + new URLSearchParams({...(session ? {session} : {}), ...(prompt ? {prompt} : {})}).toString().replace(/\+/g, '%20');

function reworkPrompt(goal, detail) {
  const v = detail.verdict, list = (title, rows) => rows.length ? `${title}\n${rows.map(r => '- ' + r).join('\n')}\n` : '';
  let body = `${v.summary}\n${list('问题：', v.findings)}${list('无法确认：', v.uncertainties)}${v.next_step ? '建议：' + v.next_step + '\n' : ''}`;
  if (body.length > 2400) body = body.slice(0, 2400) + `…\n（完整意见见 ${detail.report}）\n`;
  return `另一个只读审阅者检查了目标「${goal.title || goal.id}」，结论是「${text.VERDICT[v.verdict]}」。请先逐条核对这些意见是否成立，成立的再修改，不成立的说明理由。\n\n${body}\n`
    + `全部满足后，在回复最后单独一行给出：\n${goal.marker}`;
}

module.exports = {installResult, onPath, fold, Refusal, installation, newer, environment, call, dispatch, findPython, install, argv, settings, endpoint, scope, upgraded, defaults, secretName, validId, inside, claudeLink, reworkPrompt, home, stateHome};
