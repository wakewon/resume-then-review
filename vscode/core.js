'use strict';
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const {execFile} = require('node:child_process');
const {randomUUID} = require('node:crypto');

const home = os.homedir();
const cli = path.join(home, '.local/bin/session-watch');
const sample = path.join(home, 'session-watch-toy');
const statePath = demo => path.join(home, '.local/state', demo ? 'session-watch-toy' : 'session-watch');
const validId = s => typeof s === 'string' && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(s);
const defaults = {provider:'anthropic', base:'', auth:'bearer', model:'claude-haiku-5-5', limit:1024};
const secretName = 'session-watch.gateway.credential';

function settings(g) {
  const {provider, auth} = g;
  const model = String(g.model || '').trim();
  const limit = Number(g.limit);
  if (!['anthropic','openai'].includes(provider) || !['bearer','x-api-key','api-key','x-goog-api-key'].includes(auth)) {
    throw new Error('请选择支持的网关协议和认证方式。');
  }
  const raw = String(g.base || '').trim();
  let url;
  try { url = new URL(raw); } catch { throw new Error('请填写纯 HTTPS 地址，去掉 Markdown 链接格式。'); }
  if (!/^https:\/\/[^/]/i.test(raw) || url.protocol !== 'https:' || !url.hostname || /[\s\\?#@]/.test(raw) ||
      url.username || url.password || /\/(messages|chat\/completions)\/?$/.test(url.pathname)) {
    throw new Error('请输入 HTTPS 基础地址，不含凭据、参数或完整接口路径。');
  }
  if (!/^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,199}$/.test(model)) throw new Error('请核对模型 ID。');
  if (!Number.isInteger(limit) || limit < 16 || limit > 4096) throw new Error('输出上限应为 16 到 4096 的整数。');
  return {provider, base:url.href.replace(/\/+$/, ''), auth, model, limit};
}

function endpoint(g) {
  return g.base + (g.base.endsWith('/v1') ? '' : '/v1') + (g.provider === 'anthropic' ? '/messages' : '/chat/completions');
}
function scope(g) { return JSON.stringify([g.provider, endpoint(g), g.auth]); }
function judgeArgs(g) {
  return ['--judge-provider',g.provider,'--judge-base-url',g.base,'--judge-auth',g.auth,
    '--judge-model',g.model,'--judge-max-tokens',String(g.limit)];
}

function environment(parent, key) {
  const env = {...parent};
  for (const name of Object.keys(env)) {
    if (/^WATCH_|^ANTHROPIC_|^CLAUDE_CODE_(OAUTH_TOKEN|USE_)|^PYTHON(PATH|HOME)$/.test(name)) delete env[name];
  }
  env.PATH = [path.join(home,'.local/bin'),'/opt/homebrew/bin','/usr/local/bin',env.PATH || '/usr/bin:/bin'].join(':');
  if (key) env.WATCH_GATEWAY_API_KEY = key;
  return env;
}

function run(demo, args, key) {
  // No shell, no project executable, no secret on argv. The CLI sanitizes gateway errors.
  const full = ['--home',statePath(demo),...args];
  const timeout = ['run-owned','tick'].includes(args[0]) ? 0 : 60000;
  return new Promise((resolve,reject) => {
    const child = execFile(cli,full,{cwd:home,env:environment(process.env,key),timeout,maxBuffer:8*1024*1024},
      (err,stdout,stderr) => {
        if (err) {
          if (err.code === 'ENOENT') return reject(new Error('找不到 ~/.local/bin/session-watch，请先安装本机命令行工具。'));
          const line = stderr.split('\n').find(x => x.startsWith('session-watch: '));
          const detail = line && line.length <= 200 && (!key || !line.includes(key)) ? line.slice(15) : '';
          return reject(new Error(detail || '本机命令未完成，请检查会话事件、登录和安装版本。'));
        }
        try { resolve(stdout.trim() ? JSON.parse(stdout) : null); }
        catch { reject(new Error('命令行程序未返回有效的 JSON。')); }
      });
    child.stdin.end();
  });
}

function mergeHooks(existing, generated) {
  if (!existing || typeof existing !== 'object' || Array.isArray(existing)) throw new Error('项目配置必须是 JSON 对象。');
  if (existing.disableAllHooks) throw new Error('当前项目已关闭 Hook，请先检查项目设置。');
  const hooks = existing.hooks === undefined ? {} : existing.hooks;
  if (!hooks || typeof hooks !== 'object' || Array.isArray(hooks)) throw new Error('现有 hooks 格式无法安全合并。');
  const updated = {...hooks};
  for (const [event, items] of Object.entries(generated.hooks)) {
    const previous = hooks[event] ?? [];
    if (!Array.isArray(previous)) throw new Error('项目 Hook 格式异常，未写入。');
    const command = items[0].hooks[0].command;
    const ours = previous.flatMap(group => group.hooks || [])
      .filter(h => typeof h.command === 'string' && /watch\.py['"]?\s+--home\b/.test(h.command));
    if (ours.some(h => h.command !== command)) throw new Error('项目已有另一份 Session Watch Hook，请先确认其状态目录。');
    if (!ours.length) updated[event] = [...previous, ...items];
  }
  return {...existing,hooks:updated};
}

async function statIfExists(file) {
  try { return await fs.lstat(file); } catch (err) { if (err.code !== 'ENOENT') throw err; }
}

async function hookPlan(root, demo) {
  const dir = path.join(root,'.claude');
  const file = path.join(dir,'settings.local.json');
  const folder = await statIfExists(dir);
  if (folder && !folder.isDirectory()) throw new Error('拒绝写入链接或非目录的 .claude。');
  const info = await statIfExists(file);
  if (info && (!info.isFile() || info.size > 1000000)) throw new Error('请检查项目设置文件类型与大小。');
  const original = info ? await fs.readFile(file,'utf8') : null;
  let current = {};
  if (original !== null) {
    try { current = JSON.parse(original); }
    catch { throw new Error('项目设置包含注释或不符合 JSON 语法，未覆盖原文件。'); }
  }
  const generated = await run(demo,['hooks','--discover-workspace',root]);
  const merged = mergeHooks(current,generated);
  return {file,original,merged,changed:JSON.stringify(current)!==JSON.stringify(merged)};
}

async function installHooks(root,demo,plan) {
  const latest = await hookPlan(root,demo);
  if (latest.original !== plan.original) throw new Error('项目设置已更改，请重试。');
  if (!latest.changed) return;
  const dir = path.dirname(latest.file);
  await fs.mkdir(dir,{recursive:true,mode:0o700});
  const tmp = path.join(dir,'.session-watch-'+randomUUID()+'.tmp');
  try {
    await fs.writeFile(tmp,JSON.stringify(latest.merged,null,2)+'\n',{mode:0o600,flag:'wx'});
    if (latest.original === null) {
      await fs.link(tmp,latest.file);
    } else {
      if (await fs.readFile(latest.file,'utf8') !== latest.original) throw new Error('项目设置在写入前已有变化。');
      await fs.rename(tmp,latest.file);
    }
  } finally { await fs.rm(tmp,{force:true}); }
}
module.exports = {run, settings, endpoint, scope, judgeArgs, defaults, environment, validId, secretName,
  sample, statePath, hookPlan, installHooks, mergeHooks};
