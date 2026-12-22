'use strict';
const vscode = require('vscode');
const path = require('node:path');
const fs = require('node:fs/promises');
const crypto = require('node:crypto');
const core = require('./core');
const {window,workspace,commands,Uri,TreeItem,ThemeIcon} = vscode;
const localFolder = () => workspace.workspaceFolders?.find(f => f.uri.scheme === 'file')?.uri.fsPath;
const confirm = async (message,detail,button) =>
  await window.showWarningMessage(message,{modal:true,detail},button) === button;

async function initialGateway(context) {
  const current = context.globalState.get('gateway');
  if (current) return core.settings(current);
  try {
    const file = path.join(core.statePath(false),'vscode-defaults.json');
    return core.settings(JSON.parse(await fs.readFile(file,'utf8')));
  } catch { return {...core.defaults}; }
}

async function activate(context) {
  let gateway = await initialGateway(context);
  let enabled = context.globalState.get('judgeEnabled',false);
  let project = localFolder() || '';
  let demo = project === core.sample;
  let panel, currentPick, pickWorkspace, busy = false, disposed = false;
  let rows = [];
  const tasks = new Map();
  const changes = new vscode.EventEmitter();
  const send = message => panel?.webview.postMessage(message);
  const notify = (message, error=false) => {
    if (panel) send({type:'notice',message,error});
    else (error ? window.showErrorMessage : window.showInformationMessage)(message);
  };
  const credential = async g => {
    const saved = await context.secrets.get(core.secretName);
    if (!saved) return;
    const entry = JSON.parse(saved);
    if (entry.scope === core.scope(g)) return entry.key;
  };
  async function publishGateway() {
    const stored = await context.secrets.get(core.secretName);
    const hasKey = !!(stored && JSON.parse(stored).scope === core.scope(gateway));
    send({type:'gateway',gateway,hasKey,stored:!!stored,enabled});
  }
  async function refresh() {
    const source = demo;
    const next = await core.run(source,['status']);
    if (disposed || source !== demo) return;
    rows = next;
    changes.fire();
    send({type:'state',rows,demo,project,workspace:localFolder() || '',
      running:[...tasks.keys()].filter(k => k.startsWith(source+'|')).map(k=>k.split('|')[1])});
  }
  const tree = {
    onDidChangeTreeData:changes.event,
    getTreeItem: x => x,
    getChildren() {
      const item = (title,icon,command,args=[]) => {
        const node = new TreeItem(title);
        node.iconPath = new ThemeIcon(icon);
        node.command = {title, command,arguments:args};
        return node;
      };
      return [item('打开管理台','dashboard','sessionWatch.open'),
        item('接入项目','folder-opened','sessionWatch.setup'),
        item('配置判断网关','settings-gear','sessionWatch.gateway'),
        ...rows.slice().reverse().map(r=>{
          const active = tasks.has(demo+'|'+r.session);
          const node = item(r.goal+' · '+r.session.slice(0,8),active?'pulse':r.enabled?'circle-outline':'circle-slash',
            'sessionWatch.open',[r.session]);
          node.description=(demo?'示例 · ':'')+(active?'监控中':!r.enabled?'已停用':r.phase);
          return node;
        })];
    }
  };
  async function open(tab='sessions', id) {
    if (panel) {
      panel.reveal();
      await refresh();
      send({type:'tab',tab,id});
      return;
    }
    const media = Uri.joinPath(context.extensionUri,'media');
    const html = await fs.readFile(path.join(media.fsPath,'index.html'),'utf8');
    const view = window.createWebviewPanel('sessionWatch.dashboard','Session Watch',vscode.ViewColumn.Active,
      {enableScripts:true,retainContextWhenHidden:true,localResourceRoots:[media]});
    panel = view;
    view.iconPath = Uri.joinPath(media,'watch.svg');
    view.onDidDispose(()=>{ if (panel===view) panel=undefined; });
    view.webview.onDidReceiveMessage(async msg=>{
      if (msg?.type === 'ready') {
        await publishGateway();
        await refresh().catch(e=>notify(e.message,true));
        send({type:'tab',tab,id});
        return;
      }
      if (busy || !workspace.isTrusted || !msg || typeof msg.type!=='string') return;
      busy = true;
      if (!msg.quiet) send({type:'busy',value:true});
      try { await dispatch(msg); }
      catch (e) { notify(e.message,true); }
      finally { busy=false; if (!msg.quiet) send({type:'busy',value:false}); }
    });
    const resource = file => view.webview.asWebviewUri(Uri.joinPath(media,file)).toString();
    view.webview.html = html.replaceAll('{{nonce}}',crypto.randomBytes(18).toString('base64'))
      .replaceAll('{{source}}',view.webview.cspSource).replace('{{css}}',resource('app.css')).replace('{{js}}',resource('app.js'));
  }
  async function setEnabled(value) {
    if (enabled !== value) await context.globalState.update('judgeEnabled',value);
    enabled=value;
  }
  async function configure(msg) {
    if (msg.type === 'forget') {
      if (!await confirm('清除已保存的网关密钥？','正在进行的请求不会被取消。','清除密钥')) return;
      await context.secrets.delete(core.secretName);
      await setEnabled(false); await publishGateway();
      notify('密钥已清除，完成判断已关闭。'); return;
    }
    if (msg.type === 'judgeOff') {
      await setEnabled(false); await publishGateway(); notify('已关闭后续监控的网关判断。'); return;
    }
    const g = core.settings(msg.gateway);
    const changed = JSON.stringify(gateway)!==JSON.stringify(g);
    let key = await credential(g);
    if (msg.type==='enterKey' || (msg.type==='test' && !key)) {
      const entry = await window.showInputBox({title:'Session Watch · 网关专用密钥',
        prompt:'仅向 '+core.endpoint(g)+' 发送。请勿使用 Claude 或 Codex 登录令牌。',
        password:true,ignoreFocusOut:true,validateInput:v=>/^[!-~]{1,2048}$/.test(v)?null:'请输入不含空格的网关专用密钥。'});
      if (!entry) return;
      await setEnabled(false);
      await context.secrets.store(core.secretName,JSON.stringify({scope:core.scope(g),key:entry}));
      key=entry;
    }
    if (changed) await setEnabled(false);
    gateway=g;
    await context.globalState.update('gateway',g);
    await publishGateway();
    if (msg.type!=='test') {
      notify(key?'配置已保存。可测试连接。':'参数已保存，尚未绑定此端点的密钥。'); return;
    }
    await setEnabled(false);
    await publishGateway();
    const result = await core.run(false,['judge-check',...core.judgeArgs(g)],key);
    if (result.label!=='COMPLETE') throw new Error('已连接，但样例返回 '+result.label+'，完成判断保持关闭。');
    if (msg.enable) await setEnabled(true);
    await publishGateway();
    notify('测试通过 · COMPLETE。'+(enabled?'新启动的监控将使用此网关。':'网关判断仍处于关闭状态。'));
  }
  function stop(key) {
    const t=tasks.get(key);
    if (t) { clearTimeout(t.timer); tasks.delete(key); }
  }
  async function start(r) {
    const source = demo;
    const k=source+'|'+r.session;
    if (tasks.has(k)) throw new Error('此窗口正在监控该会话。');
    const g=enabled ? gateway : null;
    if (g && !await credential(g)) throw new Error('请先为此网关录入并测试密钥。');
    const detail=[r.workspace, r.session, '终审方式 · '+r.review,
      r.mode==='managed'?'托管模式可能恢复一次已关闭的 Claude 会话。':'观察模式不会恢复 Claude。',
      g?'目标、验收描述和最后回复将发往 '+core.endpoint(g):'未启用网关判断。',
      '每 30 秒检查一次。关闭本 VS Code 窗口后停止。'].join('\n');
    if (!await confirm('启动实时监控？',detail,'启动监控')) return;
    const task={};
    tasks.set(k,task);
    const loop=async()=>{
      if (disposed || tasks.get(k)!==task) return;
      try {
        if ((enabled?gateway:null)!==g) throw new Error('判断设置已变更，请确认后重新启动监控。');
        const secret=g && await credential(g);
        if (g && !secret) throw new Error('未找到网关密钥，监控已暂停。');
        if (tasks.get(k)!==task) return;
        const result=await core.run(source,['tick',r.session,'--live',...(g?core.judgeArgs(g):[])],secret);
        if (disposed || tasks.get(k)!==task) return;
        const [fresh]=await core.run(source,['status',r.session]);
        if (tasks.get(k)!==task) return;
        const done = !fresh?.enabled || Date.parse(fresh.deadline)<=Date.now() ||
          fresh.actions.some(a=>a.action==='review' || ['uncertain','hold','invalidated'].includes(a.status));
        if (done) {
          stop(k);
          const last=fresh?.actions.at(-1);
          notify('监控结束 · '+(last?.status||result.review),['uncertain','hold','invalidated'].includes(last?.status));
        } else task.timer=setTimeout(loop,30000);
        await refresh();
      } catch (e) {
        if (tasks.get(k)===task) { stop(k); notify(e.message,true); await refresh().catch(()=>{}); }
      }
    };
    void loop();
    notify('已开始监控 '+r.session.slice(0,8)+'。');
  }
  async function chooseProject(kind) {
    let root;
    if (kind==='sample') root=core.sample;
    else if (kind==='workspace') root=localFolder();
    else root=(await window.showOpenDialog({canSelectFiles:false,canSelectFolders:true,canSelectMany:false,
      openLabel:'选择本地项目'}))?.[0]?.fsPath;
    if (!root) return;
    const resolved=await fs.realpath(root);
    if (!(await fs.stat(resolved)).isDirectory()) throw new Error('请选择文件夹。');
    project=resolved;
    demo=project===core.sample;
    currentPick=pickWorkspace=undefined;
    send({type:'project',project, demo});
    await refresh();
  }
  async function setup(msg) {
    if (!project) throw new Error('请先选择本地项目。');
    const plan=await core.hookPlan(project,demo);
    if (msg.type==='hooks') {
      if (!plan.changed) { notify('此项目的 Hook 已就绪。'); return; }
      if (!await confirm('安装项目 Hook？',plan.file+'\n合并 9 类事件，保留原有项目配置。请在受信任的项目中操作。','合并安装')) return;
      await core.installHooks(project,demo,plan);
      notify('安装完成，请新开 Claude 会话以加载 Hook。'); return;
    }
    if (plan.changed) throw new Error('请先安装项目 Hook。');
    if (msg.type==='pick') {
      currentPick=crypto.randomUUID(); pickWorkspace=project;
      await vscode.env.clipboard.writeText('WATCH_PICK '+currentPick);
      send({type:'pick',code:currentPick});
      notify('选择消息已复制。请在目标 Claude 会话中单独发送，然后点击「查找会话」。'); return;
    }
    if (msg.type==='find') {
      if (!currentPick || pickWorkspace!==project) throw new Error('请先复制选择消息。');
      const hits=await core.run(demo,['picked',currentPick]);
      if (hits.length!==1 || hits[0].cwd!==project) throw new Error('没有找到唯一匹配。确认在同一项目发送消息，选择码有效期为 30 分钟。');
      send({type:'picked',id:hits[0].sid}); notify('已找到唯一匹配的会话。'); return;
    }
    const m=msg.form;
    if (!['observe','managed'].includes(m.mode) || !['cli','gui','dot'].includes(m.review)) throw new Error('登记模式无效。');
    const id=m.mode==='managed'?crypto.randomUUID():m.session.trim();
    if (!core.validId(id)) throw new Error('请输入小写会话 UUID 或使用选择消息。');
    const goal=path.resolve(project,m.goal);
    if (path.isAbsolute(m.goal) || !goal.startsWith(project+path.sep) || /[\r\n]/.test(m.goal))
      throw new Error('目标文件必须是项目内的相对路径且不能经过链接。');
    const resolved=await fs.realpath(goal).catch(()=>undefined);
    if (!resolved) throw new Error('未找到目标文件，请先在项目中准备 goal.json 或填写已有文件的相对路径。');
    if (resolved!==goal) throw new Error('目标文件路径不能经过链接。');
    if (!Number.isInteger(m.idle) || m.idle<60 || !Number.isInteger(m.hours) || m.hours<1 || m.hours>168)
      throw new Error('静默时间至少 60 秒，时限为 1 到 168 小时。');
    const args=['enroll',id,'--workspace',project,'--goal',goal,'--mode',m.mode,'--review',m.review,
      '--idle-seconds',String(m.idle),'--max-hours',String(m.hours)];
    if (m.external===true) args.push('--all-external-jobs-tracked');
    if (m.close===true) args.push('--require-close');
    if (m.mode==='managed') args.push('--claude-model','haiku');
    await core.run(demo,args);
    await refresh(); send({type:'tab',tab:'sessions',id}); notify('已登记。监控默认关闭。');
  }
  async function dispatch(msg) {
    if (['save','enterKey','test','forget','judgeOff'].includes(msg.type)) {
      if (tasks.size) throw new Error('请先停止本窗口的监控，再修改网关设置。');
      await configure(msg); return;
    }
    if (msg.type==='refresh') return refresh();
    if (msg.type==='folder') return chooseProject(msg.kind);
    if (msg.type==='source') {
      demo=msg.demo===true;
      if ((project===core.sample)!==demo) project=demo?core.sample:(localFolder()===core.sample?'':localFolder()||'');
      currentPick=pickWorkspace=undefined;
      send({type:'project',project,demo});
      return refresh();
    }
    if (['hooks','pick','find','enroll'].includes(msg.type)) return setup(msg);
    if (!core.validId(msg.id)) throw new Error('请选择会话。');
    const source=demo;
    const [r]=await core.run(source,['status',msg.id]);
    if (!r) throw new Error('会话未登记。');
    const k=source+'|'+r.session;
    if (msg.type==='events') {
      const events=await core.run(source,['events',r.session]);
      send({type:'events',id:r.session,events:events.slice(-60)}); return;
    }
    if (msg.type==='verdict') {
      const action=r.actions.find(a=>a.status==='reviewed'||a.status==='handoff_ready');
      if (!action || !/^[a-f0-9]{32}$/.test(action.id)) throw new Error('尚无可打开的审阅结果。');
      const dir=path.join(core.statePath(source),'review-inbox',action.id);
      const file=path.join(dir,action.status==='reviewed'?'verdict.md':'REVIEW.md');
      if (await fs.realpath(file)!==file) throw new Error('审阅包路径无效。');
      await window.showTextDocument(await workspace.openTextDocument(file),{preview:true,viewColumn:vscode.ViewColumn.Beside}); return;
    }
    if (msg.type==='stop') { stop(k); notify('已停止后续检查。已发出的请求会继续完成。'); }
    else if (msg.type==='dry') {
      const result=await core.run(source,['tick',r.session]);
      send({type:'dry',id:r.session,result});
    } else if (msg.type==='disable') {
      if (!await confirm('永久停用这个登记？',r.session+'\n不会取消已发出的任务。停用后请用新会话重新登记。','停用登记')) return;
      await core.run(source,['disable',r.session]); stop(k);
      notify('已停用登记。');
    } else if (msg.type==='start') {
      if (!r.enabled || Date.parse(r.deadline)<=Date.now()) throw new Error('会话已停用或过期。');
      if (!r.all_external_jobs_tracked) throw new Error('登记时未确认外部作业状态，不能自动执行。');
      if (r.actions.some(a=>a.action==='review')) throw new Error('终审已认领，此登记不会重试。');
      await start(r);
    } else if (msg.type==='reset') {
      if (!r.enabled || !r.incident || r.mode!=='managed') throw new Error('当前没有待确认的托管限额事件。');
      const kind=await window.showQuickPick([{label:'五小时窗口',value:'5h'},{label:'每周窗口',value:'weekly'}],
        {title:'选择 Claude 官方提示的限额窗口'});
      if (!kind) return;
      const when=await window.showInputBox({title:'输入官方显示的重置时间（含时区）',
        placeHolder:'YYYY-MM-DDTHH:mm:ss+08:00',
        validateInput:v=>/T.*(?:Z|[+-]\d\d:\d\d)$/.test(v) && Date.parse(v)>Date.now()?null:'请填写含时区的未来时间。'});
      if (!when || !await confirm('确认时间来自 Claude 官方显示？',kind.label+' · '+when+'\n请勿自行推算。托管会话满足条件后可能自动续跑一次。','确认并登记')) return;
      await core.run(source,['arm-reset',r.session,'--kind',kind.value,'--time',when,'--from-official-display']);
      notify('重置时间已登记。');
    } else if (msg.type==='job') {
      const name=await window.showInputBox({title:msg.done?'登记作业结束':'登记作业开始',
        prompt:msg.done?'正在运行的作业 · '+r.jobs.join(', '):'作业名称以字母或数字开头，可包含 - 和 _',
        validateInput:v=>/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(v)?null:'无效的作业名称'});
      if (name) await core.run(source,[msg.done?'job-done':'job-start',r.session,name]);
    } else if (msg.type==='launch') {
      if (r.mode!=='managed' || r.phase!=='enrolled' || r.claude_model!=='haiku' || !r.enabled)
        throw new Error('只能启动新登记的 Haiku 托管会话。');
      if (!await confirm('启动一次只读 Haiku 会话？',r.workspace+'\n请确认这是受信任的项目，Claude 将读取目标和对应的证据。','启动 Haiku')) return;
      const marker=JSON.stringify({goal:r.goal,checks:r.checks});
      const goal=await window.showInputBox({title:'只读核查指令',prompt:'请勿填写密钥或敏感信息。指令会作为本机 Claude 命令行参数。',
        value:'请只读核查 '+JSON.stringify(r.goal_file||'goal.json')+' 及其证据。不要启动作业。给出简短证据，仅在整项目标完成时，最后单独一行原样输出 WATCH_COMPLETE '+marker});
      if (!goal) return;
      notify('Haiku 核查已启动。');
      void core.run(source,['run-owned',r.session,'--new','--headless','--prompt',goal])
        .then(()=>notify('Haiku 进程已结束，请核对完成状态。'),e=>notify(e.message,true))
        .finally(()=>refresh().catch(()=>{}));
    }
    await refresh();
  }
  const register = (name, fn) => context.subscriptions.push(commands.registerCommand('sessionWatch.'+name,async arg=>{
    try { await fn(arg); } catch (e) { window.showErrorMessage(e.message); }
  }));
  register('open',id=>open('sessions',core.validId(id)?id:undefined));
  register('gateway',()=>open('gateway'));
  register('setup',()=>open('setup'));
  register('refresh',refresh);
  context.subscriptions.push(changes,window.registerTreeDataProvider('sessionWatch.sessions',tree),
    {dispose(){disposed=true; for(const k of tasks.keys()) stop(k); panel?.dispose();}});
  await refresh().catch(()=>{});
}
module.exports={activate};
